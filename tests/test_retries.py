"""
Notifications are tried again until they are delivered, only for those still missing, with waits that grow. After
NOTIFY_ATTEMPTS a destination that refused is given up, and an alert says so. One that does not answer keeps one attempt
an hour.
"""
import logging
import re
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta, timezone

import pytest

from errorengine import scheduler
from errorengine.models import db, ErrorRecord, NotificationChannel
from errorengine.monitor_service import listed, monitor_service
from errorengine.notifications.channels.base import Sent
from errorengine.notifications.email_service import SentEmail
from errorengine.utils import get_utc_now
from tests import edges
from tests.helpers import MovingClock, active_errors, check, make_channel, make_query, read

PED, IT = {'ID': 1, 'TEAM': 'PED'}, {'ID': 2, 'TEAM': 'IT'}
OK, DOWN = SentEmail(True), SentEmail(False, 'Connection refused', unavailable=True)
REFUSED = SentEmail(False, 'x', refused={'ops@x.it': '550 5.1.1 User unknown'})
HOOK_OK, HOOK_DOWN = Sent(True, 'OK'), Sent(False, 'HTTP 503')
GONE = Sent(False, 'HTTP 410 Gone', permanent=True)


def attempts(query, number=1, email=OK, channel=HOOK_OK, rows=(PED,)):
    """Its errors after this many checks with these answers, each when the wait is over; and what was sent last."""
    for _ in range(number):
        ErrorRecord.query.update({'notify_retry_at': None})
        db.session.commit()
        with edges.channel_send(return_value=channel) as sent:
            _, emails = check(query, *rows, sent=email)
    return active_errors(query), emails, sent


def test_every_five_minutes_with_the_mail_server_down(file_app, scheduler_pool):
    """
    With the real scheduler, a round a minute. Between the checks an error is tried again when its own wait is over,
    after 1, 5, 15 and 60 minutes and then every hour, and it goes out when the server is back.
    """
    start = datetime(2026, 11, 16, 9, 0, tzinfo=timezone.utc)
    clock, events = MovingClock(start), []

    def minute():
        return int((clock.time - start).total_seconds() // 60)

    def send(**kwargs):
        up = 12 <= minute() < 30 or minute() >= 190
        events.append((minute(), 'sent' if up else 'failed', [error['ID'] for error in kwargs['errors']]))
        return OK if up else DOWN
    appears = {1: 0, 2: 10, 3: 30}
    with clock.running(), edges.emails(side_effect=send), edges.source(side_effect=lambda query: read(
            ['ID'], [{'ID': ID} for ID, since in appears.items() if minute() >= since])):
        query = make_query(email_recipients='ops@x.it', check_interval_minutes=5)
        for _ in range(240):
            scheduler.dispatch_due_queries(file_app)
            scheduler.shutdown()   # the next round finds this one finished
            clock.time += timedelta(minutes=1)
    db.session.expire_all()
    assert events == [(0, 'failed', [1]), (1, 'failed', [1]), (6, 'failed', [1]), (10, 'failed', [2]),
                      (11, 'failed', [2]), (16, 'sent', [2]), (21, 'sent', [1]),
                      *((at, 'failed', [3]) for at in (30, 31, 36, 51, 111, 171)), (231, 'sent', [3])]
    assert query.total_emails_sent == 3 and not any(error.notify_pending for error in active_errors(query))


class TestWhoIsTriedAgain:

    def test_the_addresses_still_missing(self, app):
        query = make_query(routing_enabled=True, rules=[('one@x.it, two@x.it, it@x.it', [('TEAM', 'IT')])])

        def answer(**email):
            return SentEmail(email['recipients'] != ['two@x.it'], '450 mailbox busy')
        with edges.source(return_value=read(['ID', 'TEAM'], [IT])), edges.emails(side_effect=answer):
            result = monitor_service.check_query(query)
        assert result['error_message'] == '1 error still to be delivered to two@x.it (two@x.it: 450 mailbox busy)'
        error, = active_errors(query)
        first_sent_at = error.email_sent_at
        assert error.notify_pending and error.get_notified_to() == ['one@x.it', 'it@x.it']
        assert error.last_notify_error == 'two@x.it: 450 mailbox busy'
        assert not check(query, IT)[1].called   # its wait is not over
        _, emails, _ = attempts(query, rows=[IT])
        assert [call.kwargs['recipients'] for call in emails.call_args_list] == [['two@x.it']]
        assert not error.notify_pending and error.last_notify_error is None
        assert error.email_sent_at == first_sent_at   # the reminders count from the first delivery

    def test_the_channels_of_its_rules(self, app):
        """Not the email, which has gone out, nor the channel that no rule names."""
        ped, other = make_channel('PED room'), make_channel('Other room')
        query = make_query(channels=[ped, other], routing_enabled=True, routing_no_match_action='skip',
                           rules=[('ops@x.it', [('TEAM', 'PED')], {'channel_ids': str(ped.id)})])
        errors, emails, sent = attempts(query, channel=HOOK_DOWN, rows=[PED, IT])
        assert [call.args[0].name for call in sent.call_args_list] == ['PED room'] and emails.called
        assert [(error.notify_pending, error.last_notify_error) for error in errors] == [
            (True, 'PED room: HTTP 503'), (False, None)]
        errors, emails, sent = attempts(query, rows=[PED, IT])
        assert sent.call_count == 1 and not emails.called and not errors[0].notify_pending

    def test_the_email_service_is_tried_once_in_a_round(self, app):
        query = make_query(routing_enabled=True, rules=[('a@x.it', [('TEAM', 'PED')]), ('b@x.it', [('TEAM', 'IT')])])
        errors, emails, _ = attempts(query, email=DOWN, rows=[PED, IT])
        assert emails.call_count == 1 and [error.last_notify_error for error in errors] == [
            'a@x.it: Connection refused', 'b@x.it: email service unreachable']

    def test_nobody_for_an_error_resolved_or_that_waits_for_nothing(self, app):
        query = make_query(email_recipients='ops@x.it')
        attempts(query, email=DOWN)
        _, emails, _ = attempts(query, rows=[])
        assert not emails.called and not ErrorRecord.query.one().notify_pending
        ErrorRecord.query.update({'resolved_at': None})   # never notified nor to be: an older database can have one
        assert not attempts(query)[1].called


class TestGivenUp:

    @pytest.mark.parametrize('answers, after', [
        ({'email': REFUSED}, 5), ({'email': SentEmail(False, '552 5.3.4 Message too big')}, 5),
        ({'channel': Sent(False, 'Read timed out.', no_answer=True)}, 5),   # each may deliver one more message there
        ({'channel': GONE}, 1),
        # A service that is down, or that asks to try later, as many do with a sender they do not know yet
        ({'email': DOWN}, None), ({'email': SentEmail(False, '421 Too many messages', try_later=True)}, None),
        ({'email': SentEmail(False, 'x', refused={'ops@x.it': '451 4.7.1 Greylisted'})}, None),
        ({'channel': HOOK_DOWN}, None),
    ])
    def test_only_who_has_said_no(self, app, answers, after):
        hook = make_channel('Hook')
        query = make_query(email_recipients='ops@x.it', channels=[hook])
        if after != 1:
            (error,), _, _ = attempts(query, (after or 9) - 1, **answers)
            assert error.notify_pending and not error.undeliverable
        (error,), _, _ = attempts(query, **answers)
        assert error.notify_pending is (after is None)
        lost = error.get_undeliverable()
        assert lost['recipients'] + lost['channels'] == (
            [] if after is None else ['ops@x.it'] if 'email' in answers else [hook.id])
        attempts(query)   # it answers again, but those given up are not tried
        assert not error.notify_pending and bool(error.undeliverable) is (after is not None)

    def test_one_attempt_means_no_retries(self, app):
        app.config['NOTIFY_ATTEMPTS'] = 1
        query = make_query(email_recipients='ops@x.it', channels=[make_channel('Hook')])
        (error,), _, _ = attempts(query, email=DOWN, channel=HOOK_DOWN)
        assert not error.notify_pending
        assert error.get_undeliverable() == {
            'recipients': ['ops@x.it'], 'channels': [1],
            'why': 'Not delivered after 1 attempt: ops@x.it: Connection refused; Hook: HTTP 503'}

    def test_it_stays_active_and_the_pages_say_to_whom_and_why(self, app, client):
        query = make_query(email_recipients='ops@x.it', channels=[make_channel('Teams IT')])
        attempts(query, 5, email=REFUSED, channel=GONE)
        attempts(make_query('Other', email_recipients='ops@x.it'))
        for page in ('/errors', '/errors?delivery=failed', f'/queries/{query.id}'):
            html = ' '.join(client.get(page).get_data(as_text=True).split())
            assert 'Not delivered</span>' in html and 'to ops@x.it, Teams IT' in html, page
            assert ('Other </a>' in html) is (page == '/errors')
        names = dict(db.session.query(NotificationChannel.id, NotificationChannel.name))
        assert active_errors(query)[0].undelivered_to(names) == ['ops@x.it', 'Teams IT']
        assert active_errors(query)[0].get_undeliverable()['why'] == (
            'Not delivered: Teams IT: HTTP 410 Gone. Not delivered after 5 attempts: ops@x.it: 550 5.1.1 User unknown')
        dashboard = client.get('/').get_data(as_text=True)
        assert re.search(r'href="/errors\?delivery=failed"[^>]*>\s*1 not delivered', dashboard)


class TestTheAlertOfWhatDoesNotArrive:
    """The people who get the notifications may not look at the pages."""

    @pytest.fixture
    def lose(self, app):
        """
        A new error with these answers, when one attempt is allowed; the alerts sent: to whom, and to which channels.
        """
        app.config['NOTIFY_ATTEMPTS'] = 1

        def new_error(query, **answers):
            with edges.system_emails(return_value=True) as mail, \
                    edges.channel_system_message(return_value=False) as chat:
                attempts(query, rows=[{'ID': get_utc_now().isoformat()}], **answers)
            self.said = mail.call_args and mail.call_args.args[3]
            return [(call.args[0], [channel.name for channel in to.args[4]])
                    for call, to in zip(mail.call_args_list, chat.call_args_list)] if mail.called else []
        return new_error

    def test_once_for_each_destination_to_the_others(self, app, lose):
        query = make_query(email_recipients='ops@x.it, boss@x.it', channels=[make_channel('Hook')])
        not_to_ops = SentEmail(True, refused=REFUSED.refused)
        for answers, alerts, why in (({'email': not_to_ops}, [(['boss@x.it'], ['Hook'])], 'ops@x.it: 550 5.1.1 User'),
                                     ({'channel': GONE}, [(['ops@x.it', 'boss@x.it'], [])], 'Hook: HTTP 410 Gone')):
            assert lose(query, **answers) == alerts and f'Why: {why}' in self.said[1]
            assert lose(query, **answers) == []   # already said
            lose(query)                           # it works again
            assert lose(query, **answers) == alerts

    def test_nobody_left_to_tell(self, app, lose):
        """This does not count as said: once there is an administrator, the next alert goes out."""
        query = make_query(email_recipients='ops@x.it')
        assert lose(query, email=REFUSED) == []
        app.config['ADMIN_EMAILS'] = 'admin@x.it'
        assert lose(query, email=REFUSED) == [(['admin@x.it'], [])]


class TestBetweenTheChecks:

    def test_what_the_scheduler_delivers(self, app):
        """The notifications of a daily query do not wait for the next day, nor for its time window."""
        query = make_query(email_recipients='ops@x.it', check_interval_minutes=1440, total_emails_sent=5)
        check(query, PED, IT, sent=DOWN)
        query.schedule_days = str((get_utc_now() + timedelta(days=2)).isoweekday())
        assert scheduler.queries_with_due_retries() == []   # the first wait is not over
        ErrorRecord.query.update({'notify_retry_at': get_utc_now()})
        assert scheduler.queries_with_due_retries() == [query.id]
        query.locked_at = get_utc_now()                     # a check is running: the scheduler leaves it alone
        db.session.commit()
        with edges.emails(return_value=OK) as emails:
            monitor_service.deliver_pending(query)
            assert not emails.called and query.locked_at is not None
            query.locked_at = None
            db.session.commit()
            monitor_service.deliver_pending(query)
        assert emails.call_args.kwargs['errors'] == [PED, IT] and emails.call_args.kwargs['columns'] == ['ID', 'TEAM']
        db.session.expire_all()
        assert query.total_emails_sent == 6 and query.locked_at is None and scheduler.queries_with_due_retries() == []

    def test_nothing_for_a_query_turned_off(self, app):
        query = make_query(email_recipients='ops@x.it')
        check(query, PED, sent=DOWN)
        ErrorRecord.query.update({'notify_retry_at': None})
        query.is_active = False
        assert scheduler.queries_with_due_retries() == []

    def test_a_wait_saved_with_the_clock_ahead_is_over(self, app):
        """No wait is that long, except for a pause."""
        query = make_query(email_recipients='ops@x.it')
        check(query, PED, sent=DOWN)
        for ahead, held, due in ((64, None, []), (66, None, [query.id]), (66, get_utc_now(), [])):
            ErrorRecord.query.update({'notify_retry_at': get_utc_now() + timedelta(minutes=ahead), 'held_until': held})
            assert scheduler.queries_with_due_retries() == due


def test_the_internal_database_is_free_while_the_emails_go_out(file_app):
    """What was found is saved before, and others can write."""
    query = make_query(email_recipients='ops@x.it')

    def from_outside(**kwargs):
        with closing(sqlite3.connect(db.engine.url.database, timeout=1)) as other, other:
            other.execute('UPDATE monitored_queries SET description = ?', ('x',))
            assert other.execute('SELECT COUNT(*) FROM error_records').fetchone() == (1,)
        return OK
    with edges.source(return_value=read(['ID'], [PED])), edges.emails(side_effect=from_outside):
        assert monitor_service.check_query(query)['error_message'] is None


def test_one_email_per_error_is_saved_as_soon_as_it_has_gone(app):
    """After a stop halfway, those already sent are not sent again."""
    query = make_query(routing_enabled=True, routing_aggregation='per_error', routing_default_recipients='ops@x.it')
    with edges.source(return_value=read(['ID'], [PED, IT])), edges.emails(side_effect=[OK, SystemExit]), \
            pytest.raises(SystemExit):
        monitor_service.check_query(query)
    db.session.rollback()
    assert [error.get_notified_to() for error in active_errors(query)] == [['ops@x.it'], []]


class TestReminders:

    @pytest.fixture
    def remind(self, app):
        """A check when the reminders are due, with these answers: its result, and what was sent."""
        def later(query, **answers):
            ErrorRecord.query.update({'email_sent_at': get_utc_now() - timedelta(hours=2)})
            return attempts(query, rows=[PED, IT], **answers)
        return later

    def test_to_the_destinations_of_the_rules(self, app, remind):
        warehouse, everyone = make_channel('Warehouse'), make_channel('Everyone')
        query = make_query(channels=[warehouse, everyone], routing_enabled=True, reminder_enabled=True,
                           reminder_interval_minutes=60,
                           rules=[('ped@x.it', [('TEAM', 'PED')], {'channel_ids': str(warehouse.id)}),
                                  ('', [('TEAM', 'IT')], {'channel_ids': f'{warehouse.id},{everyone.id}'})])
        attempts(query, rows=[PED, IT])
        _, emails, sent = remind(query)
        assert emails.call_args.kwargs['recipients'] == ['ped@x.it'] and emails.call_args.kwargs['errors'] == [PED]
        assert [(call.args[0].name, call.args[2]) for call in sent.call_args_list] == [
            ('Warehouse', [PED, IT]), ('Everyone', [IT])]

    def test_it_counts_for_the_errors_it_reached(self, app, remind):
        """The others get theirs at the next check, not an interval later."""
        query = make_query(routing_enabled=True, reminder_enabled=True, reminder_interval_minutes=60,
                           rules=[('ped@x.it', [('TEAM', 'PED')]), ('it@x.it', [('TEAM', 'IT')])])
        attempts(query, rows=[PED, IT])
        ErrorRecord.query.update({'email_sent_at': get_utc_now() - timedelta(hours=2)})
        with edges.source(return_value=read(['ID', 'TEAM'], [PED, IT])), edges.emails(side_effect=[OK, DOWN]):
            assert monitor_service.check_query(query)['reminders_sent'] == 1
        assert [error.reminder_count for error in active_errors(query)] == [1, 0]
        _, emails, _ = attempts(query, rows=[PED, IT])
        assert [call.kwargs['recipients'] for call in emails.call_args_list] == [['it@x.it']]

    def test_not_with_a_notification_tried_again(self, app, remind):
        query = make_query(email_recipients='ops@x.it', channels=[make_channel('Hook')], reminder_enabled=True,
                           reminder_interval_minutes=60)
        attempts(query, channel=HOOK_DOWN, rows=[PED, IT])
        _, emails, sent = remind(query)
        assert sent.call_count == 1 and not emails.called


def test_a_round_is_one_line_of_the_log(app, caplog):
    """However many errors it has: who got them, who did not, and why."""
    caplog.set_level(logging.INFO)
    query = make_query(email_recipients='ops@x.it', channels=[make_channel('Hook')])
    for email, channel, line in (
            (OK, HOOK_DOWN, 'delivered to ops@x.it, 50 errors still to be delivered to Hook (Hook: HTTP 503)'),
            (OK, GONE, '50 errors not delivered to Hook (Hook: HTTP 410 Gone)'), (OK, HOOK_OK, None)):
        caplog.clear()
        attempts(query, email=email, channel=channel, rows=[{'ID': ID} for ID in range(50)])
        lines = [record.getMessage() for record in caplog.records if 'notifications of' in record.getMessage()]
        assert lines == ([f'Query Orders: notifications of 50 errors, {line}'] if line else [])
    assert listed(['a', 'b', 'a', 'c', 'd'], 3) == 'a, b, c and 1 more'
