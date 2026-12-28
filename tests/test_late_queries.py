"""
A query that is due and is not checked, whatever the reason: the health check, the pages and an alert say so.
"""
import re
import sqlite3
import threading
from datetime import datetime, time, timedelta, timezone

import pytest

from errorengine.models import db, MonitoredQuery
from errorengine.notifications.notification_pause import pause_notifications
from errorengine.utils import get_utc_now
from tests import edges
from tests.helpers import MovingClock, make_channel, make_query, read

REACHED = {'total': 1, 'success': 1}


@pytest.fixture
def rounds(file_app, scheduler_pool):
    """The scheduler, a round a minute of a clock that only these rounds move."""
    clock = MovingClock(datetime(2026, 11, 16, 9, 0, tzinfo=timezone.utc))

    def go(minutes):
        for _ in range(minutes):
            clock.time += timedelta(minutes=1)
            scheduler_pool.dispatch_due_queries(file_app)
            scheduler_pool.shutdown(wait=True)   # the next round finds the checks of this one ended
            for thread in threading.enumerate():
                if thread.name == 'late-alert':
                    thread.join(10)
    with clock.running():
        yield go


@pytest.fixture
def alerts():
    with edges.system_emails(return_value={'success': True}) as emails, \
            edges.channel_system_message(return_value=REACHED) as channels:
        yield emails, channels


@pytest.fixture
def source():
    with edges.source(return_value=read(['ID'], [{'ID': 1}])) as source, edges.emails(return_value={'success': True}), \
            edges.channels_send(return_value={'total': 0, 'success': 0, 'results': []}):
        yield source


def health(app, pool):
    """What the health check says, as with the scheduler started: it is not in the tests."""
    status = dict(pool.get_scheduler_status(), enabled=True, running=True)
    with edges.scheduler_status(return_value=status):
        answer = app.test_client().get('/api/health')
    checks = answer.get_json()['checks']
    return answer.status_code, answer.get_json()['status'], checks['scheduler'], checks['queries_late']


def test_a_disk_that_fills_up_and_has_room_again(file_app, scheduler_pool, rounds, alerts, source, caplog):
    emails, channels = alerts
    file_app.config['ADMIN_EMAILS'] = 'admin@x.it'
    hook = make_channel('Hook')
    make_query('Orders', email_recipients='ops@x.it', channels=[hook], check_interval_minutes=5)
    page = file_app.test_client()
    rounds(1)
    before = page.get('/api/errors/summary').get_json()['signature']
    assert health(file_app, scheduler_pool) == (200, 'healthy', 'ok', 0)

    with edges.full_disk('INSERT'):
        rounds(9)   # due at 9:05, and at 9:10 not checked for five minutes: not more
        assert not emails.called and health(file_app, scheduler_pool) == (200, 'healthy', 'ok', 0)
        rounds(3)
        assert health(file_app, scheduler_pool) == (503, 'unhealthy', 'late', 1)
        assert re.search(r'ErrorEngine is not checking\s+<strong>Orders</strong>', page.get('/').get_data(as_text=True))
        # What the pages refresh on
        assert page.get('/api/errors/summary').get_json()['signature'] == f'{before}-late'
    # Once, to the admins and to the channels of the query
    assert emails.call_count == channels.call_count == 1
    recipients, subject, title, lines = emails.call_args.args
    assert recipients == ['admin@x.it'] and subject == '[ErrorEngine] ErrorEngine is not checking 1 query'
    assert 'Orders' in lines[0] and lines[1] == 'Why: (sqlite3.OperationalError) database or disk is full'
    assert emails.call_args.kwargs['email_type'] == channels.call_args.args[1] == 'monitor_late'
    assert [channel.id for channel in channels.call_args.kwargs['channels']] == [hook.id]
    assert 'due and not checked: Orders' in caplog.text

    rounds(1)
    assert health(file_app, scheduler_pool) == (200, 'healthy', 'ok', 0)
    assert 'is not checking' not in page.get('/').get_data(as_text=True)
    rounds(1)
    assert emails.call_count == channels.call_count == 2
    assert emails.call_args.args[0] == ['admin@x.it'] and 'checks every query again' in emails.call_args.args[1]
    assert emails.call_args.kwargs['email_type'] == channels.call_args.args[1] == 'monitor_recovered'
    assert [channel.id for channel in channels.call_args.kwargs['channels']] == [hook.id]
    rounds(10)
    assert emails.call_count == 2


def test_the_alert_goes_out_when_it_can(file_app, rounds, alerts, source):
    """Not during a pause; and again at the next round, until it has reached somebody."""
    emails, _ = alerts
    make_query('Orders', email_recipients='ops@x.it', check_interval_minutes=5)
    pause_notifications(20)
    with edges.full_disk('INSERT'):
        rounds(19)
        assert not emails.called
        emails.return_value = {'success': False, 'message': 'Connection refused'}
        rounds(3)
        assert emails.call_count == 3
        emails.return_value = {'success': True}
        rounds(5)
    assert emails.call_count == 4


def test_the_queries_that_become_late_after_an_alert_get_one_more(file_app, rounds, alerts, source):
    """One for all of them, an hour after the one before; the end goes to who got either."""
    emails, _ = alerts
    make_query('First', email_recipients='one@x.it', check_interval_minutes=5)
    make_query('Hourly', email_recipients='two@x.it', check_interval_minutes=60)
    make_query('Hourly too', email_recipients='two@x.it', check_interval_minutes=60,
               schedule_reference_time=time(0, 20))
    rounds(1)
    with edges.full_disk('INSERT'):
        rounds(60)
        assert [call.args[0] for call in emails.call_args_list] == [['one@x.it']]
        rounds(30)
    assert [call.args[0] for call in emails.call_args_list][1:] == [['one@x.it', 'two@x.it']]
    assert emails.call_args.args[3][0] == 'Due, and not checked: First, Hourly, Hourly too.'
    rounds(2)
    assert emails.call_count == 3 and emails.call_args.args[0] == ['one@x.it', 'two@x.it']
    assert 'checks every query again' in emails.call_args.args[1]


def test_nobody_to_tell_is_not_tried_again(file_app, rounds, alerts, source, caplog):
    make_query('Orders', email_recipients='', check_interval_minutes=5)
    with edges.full_disk('INSERT'):
        rounds(9)
    assert not alerts[0].called and not alerts[1].called
    assert caplog.text.count('due and not checked: Orders') == 1


def test_a_check_that_runs_is_late_only_past_the_longest_one(app, scheduler_pool):
    """Running, waiting for a thread, or running in another process: as long as a check can last."""
    query = make_query('Orders')
    longest = scheduler_pool.monitor_service.longest_check()
    minute = timedelta(minutes=1)
    for note in (scheduler_pool._in_flight.add,
                 lambda query_id: scheduler_pool._not_checked.update({query_id: scheduler_pool.ALREADY_RUNNING})):
        note(query.id)
        for since, late in ((6 * minute, []), (longest - minute, []), (longest + minute, [query.id])):
            scheduler_pool._due_since[query.id] = get_utc_now() - since
            assert scheduler_pool.late_queries() == late, since
        scheduler_pool._in_flight.clear()


def test_a_schedule_that_cannot_be_worked_out_is_late_too(file_app, scheduler_pool, rounds, alerts, source,
                                                          monkeypatch):
    query = make_query('Orders', email_recipients='ops@x.it', check_interval_minutes=5)
    monkeypatch.setattr(MonitoredQuery, 'should_run_now', lambda self: 1 / 0)
    rounds(7)
    assert scheduler_pool.late_queries() == [query.id] and alerts[0].call_count == 1
    # Turned off, it is not due any more
    db.session.get(MonitoredQuery, query.id).is_active = False
    db.session.commit()
    rounds(1)
    assert scheduler_pool.late_queries() == []


def test_a_query_that_waited_for_a_thread_past_its_window_is_checked(file_app, scheduler_pool):
    """It was in its time window when it came due."""
    make_query('Orders')
    with edges.checks(side_effect=sqlite3.OperationalError('disk I/O error\nUPDATE monitored_queries')) as check:
        scheduler_pool.dispatch_due_queries(file_app)
        scheduler_pool.shutdown(wait=True)
    assert check.call_args.kwargs == {'force': True}
    assert scheduler_pool._not_checked == {1: 'disk I/O error'}
