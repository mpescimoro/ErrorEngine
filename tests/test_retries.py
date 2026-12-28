"""
Notifications retried until delivered: every recipient and every channel, with growing
waits, given up after NOTIFY_ATTEMPTS attempts; a channel that refuses for good is not retried,
and a service or channel that does not answer is waited for, one attempt an hour.
"""
import logging
import re
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta, timezone
from functools import partial
from unittest.mock import MagicMock, patch

import pytest

from errorengine.models import db, MonitoredQuery, ErrorRecord, EmailLog, NotificationChannel
from errorengine.monitor_service import listed
from errorengine.notifications.channels.base import ChannelType, Sent
from errorengine.utils import get_utc_now
from tests import helpers
from tests import edges
from tests.helpers import make_channel


make_query = partial(helpers.make_query, name='Critical')

ROWS = (['ID', 'TEAM'], [{'ID': 1, 'TEAM': 'PED'}, {'ID': 2, 'TEAM': 'IT'}])
OK = {'success': True}
DOWN = {'success': False, 'message': 'Connection refused', 'email_unavailable': True}


def run(query, rows=ROWS, email=None):
    """Runs a check with a simulated source and email delivery."""
    from errorengine.monitor_service import monitor_service
    with edges.source(return_value=helpers.read(*rows)), \
         edges.emails(**({'side_effect': email} if callable(email) else {'return_value': email or OK})) as send:
        result = monitor_service.check_query(query, force=True)
    return result, send


def records(query):
    return {e.get_error_data()['ID']: e for e in ErrorRecord.query.filter_by(query_id=query.id)}


def wait_for_retry(query):
    """As if the wait before the next attempt were over."""
    for error in ErrorRecord.query.filter_by(query_id=query.id):
        if error.notify_retry_at:
            error.notify_retry_at = error.notify_retry_at - timedelta(hours=2)
    db.session.commit()


class TestRetriedNotifications:

    def test_smtp_down_then_up_the_error_is_notified(self, app):
        query = make_query(email_recipients='ops@x.it', reminder_enabled=True)
        _, send = run(query, email=DOWN)
        assert send.call_count == 1
        error = records(query)[1]
        assert error.notify_pending is True and error.email_sent is False
        assert error.notify_attempts == 1 and 'Connection refused' in error.last_notify_error

        # Not before the wait is over
        _, send = run(query, email=OK)
        assert send.call_count == 0

        wait_for_retry(query)
        _, send = run(query, email=OK)
        assert send.call_count == 1
        assert [e['ID'] for e in send.call_args.kwargs['errors']] == [1, 2]
        error = records(query)[1]
        assert error.notify_pending is False and error.email_sent is True
        assert error.get_notified_to() == ['ops@x.it']
        assert error.last_notify_error is None

        # Delivered: it does not go out again at the next round
        _, send = run(query, email=OK)
        assert send.call_count == 0

    def test_smtp_down_no_other_attempt_in_the_same_round(self, app):
        query = make_query(routing_enabled=True, routing_default_recipients='it@x.it',
                           rules=[('a@x.it', [('TEAM', 'PED')]), ('b@x.it', [('TEAM', 'IT')])])
        _, send = run(query, email=DOWN)
        assert send.call_count == 1
        assert all(e.notify_pending for e in records(query).values())

    def test_partial_delivery_retries_only_the_missing_ones(self, app):
        query = make_query(routing_enabled=True, routing_default_recipients='it@x.it',
                           rules=[('user1@x.it, user2@x.it, it@x.it', [('TEAM', 'IT')])])
        rows = (['ID', 'TEAM'], [{'ID': 2, 'TEAM': 'IT'}])

        def user2_rejected(**kwargs):
            if kwargs['recipients'] == ['user2@x.it']:
                return {'success': False, 'message': '450 mailbox busy'}
            return OK
        run(query, rows=rows, email=user2_rejected)
        error = records(query)[2]
        assert error.get_notified_to() == ['user1@x.it', 'it@x.it']
        assert error.notify_pending is True and error.email_sent is True

        wait_for_retry(query)
        _, send = run(query, rows=rows, email=OK)
        assert [c.kwargs['recipients'] for c in send.call_args_list] == [['user2@x.it']]
        error = records(query)[2]
        assert error.notify_pending is False
        assert error.get_notified_to() == ['user1@x.it', 'user2@x.it', 'it@x.it']

    def test_failed_channel_retried_alone(self, app):
        telegram, webhook = make_channel('Telegram', 'telegram'), make_channel('Webhook')
        query = make_query(email_recipients='ops@x.it', channels=[telegram, webhook])

        def outcome(channel, *args, **kwargs):
            return Sent(channel.name == 'Telegram', 'HTTP 500')
        with edges.channel_send(side_effect=outcome) as ch:
            _, send = run(query)
        assert sorted(c.args[0].name for c in ch.call_args_list) == ['Telegram', 'Webhook']
        error = records(query)[1]
        assert error.get_notified_channels() == [telegram.id] and error.notify_pending is True

        wait_for_retry(query)
        with edges.channel_send(return_value=Sent(True, 'OK')) as ch:
            _, send = run(query)
        assert [c.args[0].name for c in ch.call_args_list] == ['Webhook']
        assert send.call_count == 0  # the email had already arrived
        assert all(not e.notify_pending for e in records(query).values())

    def test_error_gone_is_no_longer_retried(self, app):
        query = make_query(email_recipients='ops@x.it')
        run(query, email=DOWN)
        _, send = run(query, rows=(['ID'], []), email=OK)
        assert send.call_count == 0
        assert all(e.resolved_at and not e.notify_pending for e in records(query).values())

    def test_errors_from_before_the_update_are_not_resent(self, app):
        """Rows from older versions (notify_pending false): no mass delivery."""
        query = make_query(email_recipients='ops@x.it')
        for row in ROWS[1]:
            error = ErrorRecord(query_id=query.id, email_sent=False,
                                error_hash=ErrorRecord.calculate_hash(row, ['ID']))
            error.set_error_data(row)
            db.session.add(error)
        db.session.commit()
        _, send = run(query)
        assert send.call_count == 0

    def test_results_saved_before_sending(self, file_app):
        """While sending, the errors found are already in the DB: another connection sees them."""
        query = make_query(email_recipients='ops@x.it')
        seen = {}

        def count_from_outside(**kwargs):
            # The with of sqlite3 commits but does not close: closing() does
            with closing(sqlite3.connect(db.engine.url.database, timeout=1)) as other, other:
                seen['rows'] = other.execute('SELECT COUNT(*) FROM error_records').fetchone()[0]
                # and the DB accepts writes from others while sending
                other.execute('UPDATE monitored_queries SET description = ? WHERE id = ?', ('x', query.id))
            return OK
        run(query, email=count_from_outside)
        assert seen['rows'] == 2
        with db.engine.connect() as c:
            assert c.exec_driver_sql('PRAGMA journal_mode').scalar() == 'wal'


# The mail server refused the address: a refusal of this notification, not a service that does not answer
REFUSED_RESULT = {'success': False, 'message': 'Refused by the mail server: ops@x.it: 550 5.1.1 User unknown',
                  'refused': {'ops@x.it': '550 5.1.1 User unknown'}}


def run_check(query, email_result=None, channel_result=None):
    """A check that finds one error; email and channels answer as given."""
    from errorengine.monitor_service import monitor_service
    with edges.source(return_value=helpers.read(['ID'], [{'ID': 1}])), \
         edges.emails(return_value=email_result or {'success': True}), \
         edges.channel_send(return_value=channel_result or Sent(True, 'OK')):
        return monitor_service.check_query(query, force=True)


class TestDeliveries:

    def test_http_answers(self):
        for status in (400, 401, 403, 404, 410):
            assert ChannelType.http_failure(status).permanent is True
        for status in (408, 429, 500, 502, 503):
            assert ChannelType.http_failure(status).permanent is False

    def test_channel_that_refuses_is_not_retried(self, app, client, caplog):
        teams = NotificationChannel(name='Old Teams', channel_type='teams', config='{}', is_active=True)
        db.session.add(teams)
        query = make_query(email_recipients='ops@x.it')
        query.notification_channels.append(teams)
        db.session.commit()
        run_check(query, channel_result=Sent(False, 'HTTP 410 Gone', permanent=True))
        error = ErrorRecord.query.filter_by(query_id=query.id).one()
        assert error.notify_pending is False
        assert error.get_undeliverable()['channels'] == [teams.id]
        assert 'HTTP 410' in error.get_undeliverable()['why'] and error.last_notify_error is None
        assert any(record.levelno == logging.ERROR and 'refused for good by Old Teams' in record.getMessage()
                   for record in caplog.records)
        html = client.get('/errors').get_data(as_text=True)
        assert 'Not delivered</span>' in html and not re.search(r'badge-warning[^>]*>\s*Delivery pending', html)

    def test_a_service_that_does_not_answer_does_not_use_up_the_attempts(self, app):
        """Mail server down for longer than the 5 attempts: the notification waits for it, then goes out."""
        query = make_query(email_recipients='ops@x.it')
        run_check(query, email_result=DOWN)
        error = ErrorRecord.query.filter_by(query_id=query.id).one()
        waits = []
        for _ in range(8):
            assert error.notify_pending, f'given up after {error.notify_attempts} attempts'
            waits.append(round((error.notify_retry_at - get_utc_now()).total_seconds() / 60))
            error.notify_retry_at = None   # the wait is over
            db.session.commit()
            run_check(query, email_result=DOWN)
        assert waits == [1, 5, 15, 60, 60, 60, 60, 60]
        assert error.notify_pending and error.notify_attempts == 9 and not error.undeliverable
        error.notify_retry_at = None
        db.session.commit()
        run_check(query)   # the mail server answers again
        assert not error.notify_pending and error.email_sent and error.get_notified_to() == ['ops@x.it']

    def test_a_channel_that_does_not_answer_keeps_it_waiting_too(self, app):
        hook = make_channel('Hook')
        query = make_query(email_recipients='', channels=[hook])
        unavailable = Sent(False, 'HTTP 503 Service Unavailable')
        run_check(query, channel_result=unavailable)
        error = ErrorRecord.query.filter_by(query_id=query.id).one()
        for _ in range(6):
            assert error.notify_pending, f'given up after {error.notify_attempts} attempts'
            error.notify_retry_at = None
            db.session.commit()
            run_check(query, channel_result=unavailable)
        assert error.notify_pending and error.notify_attempts == 7 and not error.undeliverable
        error.notify_retry_at = None
        db.session.commit()
        run_check(query)   # the channel answers again
        assert not error.notify_pending and error.get_notified_channels() == [hook.id]

    def attempts(self, query, number, **results):
        """The error of the query after so many attempts with the same answers, the waits between them over."""
        for _ in range(number):
            ErrorRecord.query.filter_by(query_id=query.id).update({'notify_retry_at': None})
            db.session.commit()
            result = run_check(query, **results)
        return ErrorRecord.query.filter_by(query_id=query.id).one(), result

    @pytest.mark.parametrize('later', [
        {'success': False, 'message': 'x', 'refused': {'ops@x.it': '451 4.7.1 Greylisted, try again later'}},
        {'success': False, 'message': '421 4.3.2 Too many messages', 'refused': {}, 'try_later': True}])
    def test_a_server_that_says_to_try_later_does_not_use_up_the_attempts(self, app, later):
        """As many do with a server that writes to them for the first time."""
        query = make_query(email_recipients='ops@x.it')
        error, _ = self.attempts(query, 8, email_result=later)
        assert error.notify_pending and error.notify_attempts == 8 and not error.undeliverable
        assert self.attempts(query, 1)[0].get_notified_to() == ['ops@x.it']

    def test_only_who_refuses_is_given_up(self, app):
        hook = make_channel('Hook')
        query = make_query(email_recipients='ops@x.it', channels=[hook])
        down = Sent(False, 'HTTP 503 Service Unavailable')
        error, result = self.attempts(query, 5, email_result=REFUSED_RESULT, channel_result=down)
        given_up = {'recipients': ['ops@x.it'], 'channels': [],
                    'why': 'Not delivered after 5 attempts: ops@x.it: 550 5.1.1 User unknown'}
        assert error.get_undeliverable() == given_up
        assert error.notify_pending and error.last_notify_error == 'Hook: HTTP 503 Service Unavailable'
        assert result['error_message'].startswith('1 error still to be delivered to Hook; 1 error not delivered to '
                                                  'ops@x.it (')
        error, _ = self.attempts(query, 3, email_result=REFUSED_RESULT, channel_result=down)
        assert error.notify_pending and error.notify_attempts == 8   # still waited for
        error, _ = self.attempts(query, 1)
        assert not error.notify_pending and error.get_notified_channels() == [hook.id]
        assert error.get_undeliverable() == given_up and error.last_notify_error is None   # still to be seen

    def test_a_channel_that_takes_it_and_does_not_answer_is_given_up(self, app):
        """Each attempt may be one more message there."""
        hook = make_channel('Hook')
        query = make_query(email_recipients='', channels=[hook])
        slow = Sent(False, 'Read timed out.', no_answer=True)
        assert self.attempts(query, 4, channel_result=slow)[0].notify_pending
        error, _ = self.attempts(query, 1, channel_result=slow)
        assert not error.notify_pending and error.get_undeliverable()['channels'] == [hook.id]

    def test_an_unexpected_failure_of_the_channels_uses_up_their_attempts(self, app):
        """A mistake of ErrorEngine, not a channel to wait for; the emails go on."""
        ped, it = make_channel('PED room'), make_channel('IT room')
        query = make_query(channels=[ped, it], routing_enabled=True,
                           rules=[('ops@x.it', [('ID', '1')], {'channel_ids': f'{it.id}'})])
        with edges.channels_send(side_effect=RuntimeError('no such column')):
            error, _ = self.attempts(query, 1)
            assert error.get_notified_to() == ['ops@x.it'] and error.notify_pending
            assert error.last_notify_error == 'IT room: no such column'
            error, _ = self.attempts(query, 4)
        assert not error.notify_pending and error.get_undeliverable()['channels'] == [it.id]

    def test_with_routing_only_the_channels_of_its_rules_wait(self, app):
        """The PED error is for the PED room: the IT room, in no rule, is not missing and is not retried."""
        ped, it = make_channel('PED room'), make_channel('IT room')
        query = helpers.make_query(email_recipients='', channels=[ped, it], routing_enabled=True,
                                   routing_no_match_action='skip',
                                   rules=[('', [('TEAM', 'PED')], {'channel_ids': str(ped.id)})])
        sent = []

        def answer(channel, *args, **kwargs):
            sent.append(channel.name)
            return Sent(False, 'HTTP 503 Service Unavailable')
        with edges.channel_send(side_effect=answer):
            run(query)
        assert sent == ['PED room']
        ped_error, it_error = records(query)[1], records(query)[2]
        assert ped_error.notify_pending and 'PED room' in ped_error.last_notify_error
        assert not it_error.notify_pending and it_error.get_notified_channels() == []
        ped_error.notify_retry_at = None
        db.session.commit()
        with edges.channel_send(return_value=Sent(True, 'OK')):
            run(query)
        assert not ped_error.notify_pending and ped_error.get_notified_channels() == [ped.id]

    def test_one_attempt_means_no_retries_even_with_the_service_down(self, app):
        hook, down = make_channel('Hook'), Sent(False, 'HTTP 503')
        for attempts, given_up in ((1, (['ops@x.it'], [hook.id])), (2, ([], []))):
            app.config['NOTIFY_ATTEMPTS'] = attempts
            query = make_query(name=f'{attempts} attempts', email_recipients='ops@x.it', channels=[hook])
            error, _ = self.attempts(query, attempts, email_result=DOWN, channel_result=down)
            lost = error.get_undeliverable()
            assert (lost['recipients'], lost['channels']) == given_up and error.notify_pending is not bool(given_up[0])

    def test_attempts_and_waits(self, app, client):
        def until_given_up(name):
            """The waits before each new attempt, minutes; then the error given up."""
            query = make_query(name=name, email_recipients='ops@x.it')
            run_check(query, email_result=REFUSED_RESULT)
            error = ErrorRecord.query.filter_by(query_id=query.id).one()
            waits = []
            for _ in range(10):
                if not error.notify_pending:
                    break
                waits.append(round((error.notify_retry_at - get_utc_now()).total_seconds() / 60))
                error.notify_retry_at = None   # the wait is over
                db.session.commit()
                run_check(query, email_result=REFUSED_RESULT)
            return waits, error

        waits, error = until_given_up('Default')
        assert waits == [1, 5, 15, 60] and error.notify_attempts == 5
        assert error.get_undeliverable()['recipients'] == ['ops@x.it']
        assert error.get_undeliverable()['why'].startswith('Not delivered after 5 attempts')
        assert 'Not delivered' in client.get('/errors').get_data(as_text=True)
        app.config['NOTIFY_ATTEMPTS'] = 7   # beyond the fifth, one an hour
        assert until_given_up('Seven')[0] == [1, 5, 15, 60, 60, 60]
        app.config['NOTIFY_ATTEMPTS'] = 1   # no retries
        waits, error = until_given_up('One')
        assert waits == [] and error.get_undeliverable()['recipients'] == ['ops@x.it']


class TestTheAlertOfWhatDoesNotArrive:
    """The error stays in the pages as Not delivered: who gets the notifications may not look at them."""

    @staticmethod
    def lose(query, emails=None, row=1, channel=Sent(True, 'OK')):
        """A new error whose email is refused, with one attempt allowed; the alerts sent."""
        from errorengine.monitor_service import monitor_service
        with edges.source(return_value=helpers.read(['ID'], [{'ID': row}])), \
                edges.emails(return_value=emails or REFUSED_RESULT), edges.channel_send(return_value=channel), \
                edges.system_emails(return_value={'success': True}) as mail, \
                edges.channel_system_message(return_value={'total': 1, 'success': 1}) as chat:
            monitor_service.check_query(query, force=True)
        return mail, chat

    def test_once_for_each_address_to_the_others(self, app):
        app.config.update(NOTIFY_ATTEMPTS=1, ADMIN_EMAILS='admin@x.it')
        hook = make_channel('Hook')
        query = make_query(email_recipients='ops@x.it', channels=[hook])
        mail, chat = self.lose(query)
        assert mail.call_count == chat.call_count == 1
        recipients, subject, title, lines = mail.call_args.args
        assert (recipients, subject) == (['admin@x.it'], '[ErrorEngine] Not delivered: Critical')
        assert 'ops@x.it' in lines[0] and '550 5.1.1 User unknown' in lines[1]
        assert mail.call_args.kwargs['email_type'] == chat.call_args.args[1] == 'monitor_undelivered'
        assert chat.call_args.kwargs['channels'] == [hook]
        mail, chat = self.lose(query, row=2)   # said already
        assert not mail.called and not chat.called
        self.lose(query, emails={'success': True, 'recipients': ['ops@x.it']}, row=3)   # it works again
        mail, chat = self.lose(query, row=4)
        assert mail.call_count == chat.call_count == 1

    def test_a_channel_that_refuses_and_who_is_left_to_tell(self, app):
        hook = make_channel('Hook')
        query = make_query(email_recipients='ops@x.it', channels=[hook])
        gone = Sent(False, 'HTTP 404 Not Found', permanent=True)
        mail, chat = self.lose(query, emails={'success': True, 'recipients': ['ops@x.it']}, channel=gone)
        assert mail.call_args.args[0] == ['ops@x.it'] and 'Hook' in mail.call_args.args[3][0]
        assert not chat.called

    def test_nobody_left_to_tell(self, app, caplog):
        """Not taken as said: with an admin added, the next one is."""
        app.config['NOTIFY_ATTEMPTS'] = 1
        query = make_query(email_recipients='ops@x.it')
        assert not self.lose(query)[0].called and 'no recipients for' not in caplog.text
        app.config['ADMIN_EMAILS'] = 'admin@x.it'
        assert self.lose(query, row=2)[0].called


def test_one_email_per_error_is_saved_as_soon_as_it_has_gone(app):
    """A stop halfway does not send again those already sent."""
    query = make_query(email_recipients='ops@x.it', routing_enabled=True, routing_aggregation='per_error',
                       routing_default_recipients='ops@x.it')
    sent = []

    def stops_at_the_second(**kwargs):
        if sent:
            raise SystemExit
        sent.append(kwargs['errors'])
        return {'success': True, 'recipients': kwargs['recipients']}
    with pytest.raises(SystemExit):
        run(query, email=stops_at_the_second)
    db.session.rollback()
    assert {ID: error.get_notified_to() for ID, error in records(query).items()} == {1: ['ops@x.it'], 2: []}
    query.locked_at = None
    db.session.commit()
    send = deliver(query)
    assert [[e['ID'] for e in call.kwargs['errors']] for call in send.call_args_list] == [[2]]


def test_a_reminder_counts_for_the_errors_it_reached(app):
    """The others get theirs at the next check, not an interval later."""
    query = make_query(routing_enabled=True, reminder_enabled=True, reminder_interval_minutes=60,
                       rules=[('ped@x.it', [('TEAM', 'PED')]), ('it@x.it', [('TEAM', 'IT')])])
    run(query)
    ErrorRecord.query.update({'email_sent_at': get_utc_now() - timedelta(hours=2)})
    db.session.commit()
    result, _ = run(query, email=lambda **kwargs: OK if kwargs['recipients'] == ['ped@x.it'] else DOWN)
    assert result['reminders_sent'] == 1
    assert {ID: error.reminder_count for ID, error in records(query).items()} == {1: 1, 2: 0}
    _, send = run(query)
    assert [call.kwargs['recipients'] for call in send.call_args_list] == [['it@x.it']]


def test_a_wait_saved_with_the_clock_ahead_is_over(app):
    """No wait is that long, but that of a pause."""
    from errorengine import scheduler
    query = make_query(email_recipients='ops@x.it')
    run(query, email=DOWN)
    for ahead, due in ((timedelta(minutes=64), []), (timedelta(days=1), [query.id])):
        ErrorRecord.query.update({'notify_retry_at': get_utc_now() + ahead})
        db.session.commit()
        assert scheduler.queries_with_due_retries() == due
    ErrorRecord.query.update({'held_until': get_utc_now() + ahead})
    db.session.commit()
    assert scheduler.queries_with_due_retries() == []


def deliver(query, email=None):
    """The scheduler's delivery of the pending notifications: the source is not read again."""
    from errorengine.monitor_service import monitor_service
    with edges.source() as source, \
         edges.emails(**({'side_effect': email} if callable(email) else {'return_value': email or OK})) as send:
        monitor_service.deliver_pending(query)
    assert not source.called
    return send


class TestRetriesBetweenChecks:
    """A failed notification does not wait for the query's next check."""

    def test_daily_query_retried_by_the_scheduler(self, app):
        from errorengine import scheduler
        query = make_query(email_recipients='ops@x.it', check_interval_minutes=1440, total_emails_sent=5)
        run(query, email=DOWN)
        assert scheduler.queries_with_due_retries() == []  # the first wait is not over
        wait_for_retry(query)
        assert query.should_run_now()[0] is False
        assert scheduler.queries_with_due_retries() == [query.id]

        send = deliver(query)
        assert send.call_count == 1
        assert [e['ID'] for e in send.call_args.kwargs['errors']] == [1, 2]
        assert send.call_args.kwargs['columns'] == ['ID', 'TEAM']
        assert all(not e.notify_pending and e.email_sent for e in records(query).values())
        assert scheduler.queries_with_due_retries() == []
        assert query.total_emails_sent == 6

    def test_still_failing_waits_longer(self, app):
        query = make_query(email_recipients='ops@x.it', check_interval_minutes=1440)
        run(query, email=DOWN)
        wait_for_retry(query)
        deliver(query, email=DOWN)
        error = records(query)[1]
        assert error.notify_pending and error.notify_attempts == 2
        assert timedelta(minutes=4) < error.notify_retry_at - get_utc_now() <= timedelta(minutes=5)

    def test_outside_the_time_window_too(self, app):
        from errorengine import scheduler
        query = make_query(email_recipients='ops@x.it')
        run(query, email=DOWN)
        tomorrow = (get_utc_now() + timedelta(days=1)).isoweekday()
        query.schedule_days = str(tomorrow)
        db.session.commit()
        wait_for_retry(query)
        assert not query.is_in_schedule()
        assert scheduler.queries_with_due_retries() == [query.id]

    def test_not_for_inactive_queries_or_resolved_errors(self, app):
        from errorengine import scheduler
        paused = make_query(name='Paused', email_recipients='ops@x.it')
        gone = make_query(name='Gone', email_recipients='ops@x.it')
        run(paused, email=DOWN)
        run(gone, email=DOWN)
        paused.is_active = False
        for error in ErrorRecord.query.filter_by(query_id=gone.id):
            error.resolved_at = get_utc_now()
        db.session.commit()
        wait_for_retry(paused)
        wait_for_retry(gone)
        assert scheduler.queries_with_due_retries() == []

    def test_a_lock_that_cannot_be_taken_is_not_a_failure_of_the_source(self, app):
        # ErrorEngine's own database (locked by another writer): the source was not even read
        import sqlalchemy.exc
        from errorengine.monitor_service import monitor_service
        query = make_query(email_recipients='ops@x.it')
        held_since = get_utc_now()
        query.locked_at = held_since
        db.session.commit()
        locked = sqlalchemy.exc.OperationalError('UPDATE monitored_queries', {}, Exception('database is locked'))
        with patch.object(monitor_service, '_acquire_lock', side_effect=locked):
            result = monitor_service.check_query(query, force=True)
        assert (result['status'], result['error_message']) == (
            'skipped', 'Not checked: the internal database does not take changes '
                       '((builtins.Exception) database is locked)')
        db.session.expire_all()
        query = db.session.get(MonitoredQuery, query.id)
        # Not counted as a failure, and the lock, maybe another's, left where it was
        assert query.consecutive_failures == 0 and query.locked_at == held_since

    def test_a_running_check_is_left_alone_and_the_lock_released(self, app):
        query = make_query(email_recipients='ops@x.it')
        run(query, email=DOWN)
        wait_for_retry(query)
        query.locked_at = get_utc_now()
        db.session.commit()
        assert deliver(query).call_count == 0
        assert db.session.get(MonitoredQuery, query.id).locked_at is not None
        query.locked_at = None   # the check is over
        db.session.commit()
        assert deliver(query).call_count == 1
        db.session.expire_all()
        assert db.session.get(MonitoredQuery, query.id).locked_at is None

    def test_dispatch_sends_them_in_the_pool(self, file_app, scheduler_pool):
        query = make_query(email_recipients='ops@x.it', check_interval_minutes=1440)
        run(query, email=DOWN)
        wait_for_retry(query)
        with edges.emails(return_value=OK) as send:
            assert scheduler_pool.dispatch_due_queries(file_app) == []  # no check is due
            scheduler_pool.shutdown(wait=True)
        assert send.call_count == 1
        db.session.expire_all()
        assert all(not e.notify_pending for e in records(query).values())


def delivery_log(caplog):
    """What the delivery wrote in the log: everything but the start and end lines of the check."""
    return [r for r in caplog.records
            if r.name in ('errorengine.monitor_service', 'errorengine.notifications.email_service',
                          'errorengine.notifications.notification_service')
            and r.levelno >= logging.INFO
            and not r.getMessage().startswith('Running query') and ' done: ' not in r.getMessage()]


FIFTY = helpers.read(['ID'], [{'ID': i} for i in range(1, 51)])


class TestOneLogLinePerAttempt:
    """A delivery attempt writes one line: the errors, what went out, what is still pending and why."""

    def check(self, query, caplog, smtp=None):
        from errorengine.monitor_service import monitor_service
        caplog.clear()
        with caplog.at_level(logging.INFO), \
             edges.source(return_value=FIFTY), \
             edges.smtp_ssl(**(smtp or {})):
            monitor_service.check_query(query, force=True)
        return delivery_log(caplog)

    def test_email_down_then_delivered_at_the_next_attempt(self, app, caplog):
        from errorengine.monitor_service import monitor_service
        query = make_query(email_recipients='ops@x.it, it@x.it')
        lines = self.check(query, caplog, smtp={'side_effect': OSError('Connection refused')})
        assert len(lines) == 1 and lines[0].levelno == logging.WARNING
        message = lines[0].getMessage()
        assert 'Critical' in message and '50 errors' in message and 'attempt 1' in message
        assert '50 pending for ops@x.it, it@x.it' in message and 'next attempt in 1 min' in message
        assert 'Connection refused' in message
        wait_for_retry(query)
        caplog.clear()
        with caplog.at_level(logging.INFO), edges.smtp_ssl():
            monitor_service.deliver_pending(query)
        lines = delivery_log(caplog)
        assert len(lines) == 1 and lines[0].levelno == logging.INFO
        message = lines[0].getMessage()
        assert '50 errors' in message and 'attempt 2' in message and 'delivered to ops@x.it, it@x.it' in message
        assert 'pending' not in message

    def test_given_up(self, app, caplog):
        import smtplib
        app.config['NOTIFY_ATTEMPTS'] = 2
        query = make_query(email_recipients='ops@x.it')
        server = MagicMock()
        server.sendmail.side_effect = smtplib.SMTPRecipientsRefused({'ops@x.it': (550, b'5.1.1 User unknown')})
        self.check(query, caplog, smtp={'return_value': server})
        wait_for_retry(query)
        lines = self.check(query, caplog, smtp={'return_value': server})
        assert len(lines) == 1 and lines[0].levelno == logging.ERROR
        message = lines[0].getMessage()
        assert '50 given up for ops@x.it after 2 attempts' in message and 'User unknown' in message

    def test_mail_server_down_keeps_waiting(self, app, caplog):
        app.config['NOTIFY_ATTEMPTS'] = 2
        query = make_query(email_recipients='ops@x.it')
        self.check(query, caplog, smtp={'side_effect': OSError('Connection refused')})
        wait_for_retry(query)
        lines = self.check(query, caplog, smtp={'side_effect': OSError('Connection refused')})
        assert len(lines) == 1 and lines[0].levelno == logging.WARNING
        message = lines[0].getMessage()
        assert '50 pending for ops@x.it, next attempt in 5 min' in message and 'given up' not in message

    def test_email_delivered_channel_pending(self, app, caplog):
        hook = make_channel('Hook')
        query = make_query(email_recipients='ops@x.it', channels=[hook])
        with edges.channel_send(return_value=Sent(False, 'HTTP 503')):
            lines = self.check(query, caplog)
        assert len(lines) == 1 and lines[0].levelno == logging.WARNING
        message = lines[0].getMessage()
        assert 'delivered to ops@x.it' in message and '50 pending for Hook' in message
        assert 'Hook: HTTP 503' in message

    def test_nobody_to_notify(self, app, caplog):
        """A choice, not a problem: who uses only the pages. A problem with recipients, and the email off."""
        query = make_query(email_recipients='')
        lines = self.check(query, caplog)
        assert len(lines) == 1 and lines[0].levelno == logging.INFO
        assert 'no recipients, only the pages show them' in lines[0].getMessage()
        app.config['MAIL_SERVER'] = ''
        lines = self.check(make_query(name='Critical too', email_recipients='ops@x.it'), caplog)
        assert len(lines) == 1 and lines[0].levelno == logging.WARNING
        assert 'no recipients (email is off)' in lines[0].getMessage()
        with edges.channel_send(return_value=Sent(True, 'OK')):
            lines = self.check(make_query(name='In a channel', email_recipients='', channels=[make_channel('Hook')]),
                               caplog)
        assert 'delivered to Hook' in lines[0].getMessage() and 'no recipients' not in lines[0].getMessage()


def test_a_list_says_how_many_more():
    assert listed(['a', 'b', 'a', 'c'], 3) == 'a, b, c' and listed('abcd', 3) == 'a, b, c and 1 more'
    assert listed(range(12)) == '0, 1, 2, 3, 4, 5, 6, 7, 8, 9 and 2 more' and listed([], 3) == ''


class TestNotDelivered:
    """After its last attempt an error that could not be notified stays active, and it shows."""

    def given_up(self):
        teams = make_channel('Teams IT', channel_type='teams')
        query = make_query(email_recipients='ops@x.it', channels=[teams])
        failing = Sent(False, 'HTTP 404 Not Found', permanent=True)
        run_check(query, email_result=REFUSED_RESULT, channel_result=failing)
        error = ErrorRecord.query.filter_by(query_id=query.id).one()
        error.notify_attempts = 4   # as if the first four had failed
        error.notify_retry_at = None
        db.session.commit()
        run_check(query, email_result=REFUSED_RESULT, channel_result=failing)
        return query, error

    def test_stays_active_and_is_not_retried(self, app):
        query, error = self.given_up()
        assert error.resolved_at is None and error.undeliverable and not error.notify_pending
        names = dict(db.session.query(NotificationChannel.id, NotificationChannel.name))
        assert error.undelivered_to(names) == ['ops@x.it', 'Teams IT']
        run_check(query)   # the row is still there: still active, not sent again
        assert error.resolved_at is None and error.undeliverable and not error.email_sent

    def test_the_cleanup_keeps_it(self, app):
        from errorengine.cleanup_service import cleanup_service
        _, error = self.given_up()
        cleanup_service.run_full_cleanup()
        assert db.session.get(ErrorRecord, error.id) is not None

    def test_errors_page_says_to_whom_and_why_and_filters_them(self, app, client):
        self.given_up()
        other = make_query(name='Other', email_recipients='ops@x.it')
        run_check(other)   # delivered
        html = client.get('/errors').get_data(as_text=True)
        # Visible text, not only a tooltip
        assert 'Not delivered</span>' in html
        assert re.search(r'>\s*to ops@x\.it, Teams IT\s*<', html)
        assert re.search(r'>\s*Not delivered: Teams IT: HTTP 404 Not Found\. Not delivered after 5 attempts: '
                         r'ops@x\.it: 550 5\.1\.1 User unknown\s*<', html)
        listed = re.compile(r'class="query-name">\s*Other\s*</a>')
        failed = client.get('/errors?delivery=failed').get_data(as_text=True)
        assert re.search(r'class="query-name">\s*Critical\s*</a>', failed) and not listed.search(failed)
        assert listed.search(html) and 'Not delivered (1)' in failed

    def test_query_page_and_dashboard(self, app, client):
        query, _ = self.given_up()
        detail = client.get(f'/queries/{query.id}').get_data(as_text=True)
        assert 'Not delivered</span>' in detail and 'to ops@x.it, Teams IT' in detail
        assert f'href="/errors?query_id={query.id}&amp;delivery=failed"' in detail
        dashboard = client.get('/').get_data(as_text=True)
        assert re.search(r'href="/errors\?delivery=failed"[^>]*>\s*1 not delivered', dashboard)


START = datetime(2026, 11, 16, 9, 0, tzinfo=timezone.utc)


def five_minute_query(minutes, errors_from, server_up_from, app, pool):
    """
    A query checked every 5 minutes, run by the real scheduler one tick per minute for
    `minutes` minutes. errors_from: {error ID: minute it appears}; the mail server answers
    from server_up_from on. Returns the events: (minute, 'check') and (minute, 'sent' or 'failed', IDs).
    """
    clock = helpers.MovingClock(START)

    def minute():
        return int((clock.time - START).total_seconds() // 60)

    events = []

    def source(query):
        events.append((minute(), 'check'))
        return helpers.read(['ID'], [{'ID': i} for i, since in errors_from.items() if minute() >= since])

    def send(**kwargs):
        up = minute() >= server_up_from
        events.append((minute(), 'sent' if up else 'failed', [e['ID'] for e in kwargs['errors']]))
        return OK if up else DOWN

    with clock.running():
        query = make_query(email_recipients='ops@x.it', check_interval_minutes=5)
        with edges.source(side_effect=source), \
             edges.emails(side_effect=send):
            for m in range(minutes):
                clock.time = START + timedelta(minutes=m)
                pool.dispatch_due_queries(app)
                pool.shutdown(wait=True)   # the next tick finds this one finished
    db.session.expire_all()
    return query, events


class TestQueryEveryFiveMinutes:
    """
    The checks every 5 minutes do not add attempts: an error waits for its own retry,
    sent by the scheduler between the checks or by the check that falls on it.
    """

    def test_server_back_while_an_error_waits(self, file_app, scheduler_pool):
        query, events = five_minute_query(22, errors_from={1: 0, 2: 10}, server_up_from=12,
                                          app=file_app, pool=scheduler_pool)
        assert events == [
            (0, 'check'), (0, 'failed', [1]),     # 1 found, mail server down
            (1, 'failed', [1]),                   # tried again between the checks: after 1, 5, 15 minutes...
            (5, 'check'),                         # the wait of 1 is not over: the check does not send it
            (6, 'failed', [1]),
            (10, 'check'), (10, 'failed', [2]),   # 2 found: its own attempts
            (11, 'failed', [2]),
            (15, 'check'),
            (16, 'sent', [2]),                    # server back at 12
            (20, 'check'),
            (21, 'sent', [1]),                    # 1 at the end of its wait of 15 minutes
        ]
        assert all(not e.notify_pending and e.email_sent for e in records(query).values())

    def test_server_down_for_hours_the_error_goes_out_when_it_is_back(self, file_app, scheduler_pool):
        query, events = five_minute_query(205, errors_from={1: 0}, server_up_from=150,
                                          app=file_app, pool=scheduler_pool)
        # 1, 5, 15 and 60 minutes, then one attempt an hour while the server does not answer
        assert [e[0] for e in events if e[1] == 'failed'] == [0, 1, 6, 21, 81, 141]
        assert [e[0] for e in events if e[1] == 'sent'] == [201]
        assert [e[0] for e in events if e[1] == 'check'] == list(range(0, 205, 5))
        error = records(query)[1]
        assert not error.notify_pending and error.email_sent and not error.undeliverable
        assert error.get_notified_to() == ['ops@x.it'] and error.resolved_at is None


REFUSED = {'bad@x.it': (550, b'5.1.1 User unknown')}


class TestRefusedRecipients:
    """A recipient the mail server refuses has not received the email: the server's reason, address by address."""

    def check(self, query, refused):
        from errorengine.monitor_service import monitor_service
        with edges.source(return_value=helpers.read(['ID'], [{'ID': 1}])), \
             edges.smtp_ssl() as smtp:
            smtp.return_value.sendmail.return_value = refused
            monitor_service.check_query(query, force=True)

    def test_tried_again_alone(self, app):
        from errorengine.monitor_service import monitor_service
        query = make_query(email_recipients='ops@x.it, bad@x.it')
        self.check(query, REFUSED)
        error = records(query)[1]
        assert error.get_notified_to() == ['ops@x.it'] and error.notify_pending
        assert 'bad@x.it: 550 5.1.1 User unknown' in error.last_notify_error
        log = EmailLog.query.one()
        assert log.status == 'sent' and 'bad@x.it' in log.error_message
        wait_for_retry(query)
        with edges.smtp_ssl() as smtp:
            smtp.return_value.sendmail.return_value = {}
            monitor_service.deliver_pending(query)
        assert smtp.return_value.sendmail.call_args.args[1] == ['bad@x.it']
        error = records(query)[1]
        assert not error.notify_pending and set(error.get_notified_to()) == {'ops@x.it', 'bad@x.it'}

    def test_refused_every_time_ends_not_delivered(self, app):
        import smtplib
        from errorengine.monitor_service import monitor_service
        app.config['NOTIFY_ATTEMPTS'] = 2
        query = make_query(email_recipients='ops@x.it, bad@x.it')
        self.check(query, REFUSED)
        wait_for_retry(query)
        with edges.smtp_ssl() as smtp:
            # Alone, it is the whole email that is refused: the same words as before
            smtp.return_value.sendmail.side_effect = smtplib.SMTPRecipientsRefused(REFUSED)
            monitor_service.deliver_pending(query)
        error = records(query)[1]
        assert not error.notify_pending and error.get_notified_to() == ['ops@x.it']
        assert error.get_undeliverable()['recipients'] == ['bad@x.it']
        assert error.get_undeliverable()['why'] == ('Not delivered after 2 attempts: bad@x.it: 550 5.1.1 User '
                                                    'unknown')
