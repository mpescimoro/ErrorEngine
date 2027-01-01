"""
The scheduler: a slow source takes one thread, the locks left by a stop are released and, when a query is due and is not
being checked, whatever the reason, the health check, the pages and an alert say so.
"""
import threading
import time
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from errorengine import scheduler
from errorengine.models import db, MonitoredQuery
from errorengine.monitor_service import monitor_service
from errorengine.notifications.notification_pause import pause_notifications
from errorengine.utils import get_local_now, get_utc_now, utc_iso
from tests import edges
from tests.helpers import MovingClock, make_channel, make_query, read


def health(app):
    """What the health check says, as if the scheduler had started: in the tests it does not."""
    status = dict(scheduler.get_scheduler_status(), enabled=True, running=True)
    with edges.scheduler_status(return_value=status):
        answer = app.test_client().get('/api/health')
    return answer.status_code, answer.get_json()['status'], answer.get_json()['checks']


class TestThreads:

    @pytest.fixture
    def slow(self, file_app, scheduler_pool, monkeypatch):
        """A query whose source does not answer until told to, and the names of those that have been checked."""
        monkeypatch.setattr(MonitoredQuery, 'should_run_now', lambda self: (True, 'due'))
        release, checked = threading.Event(), []

        def check(query):
            assert query.name != 'Slow' or release.wait(10)
            checked.append(query.name)
            return {'status': 'success'}
        make_query('Slow')
        with edges.checks(side_effect=check):
            yield release, checked
            release.set()

    @staticmethod
    def wait_for(condition):
        deadline = time.monotonic() + 10
        while not condition():
            assert time.monotonic() < deadline
            time.sleep(0.01)

    def test_a_slow_source_does_not_stop_the_others(self, file_app, slow):
        """And it is not read twice at the same time."""
        release, checked = slow
        fast = make_query('Fast')
        for times in (1, 2):
            started = scheduler.dispatch_due_queries(file_app)
            assert (fast.id in started, len(started)) == (True, 3 - times)
            self.wait_for(lambda: checked == ['Fast'] * times)
            self.wait_for(lambda: len(scheduler._in_flight) == 1)
        release.set()
        scheduler.shutdown()
        assert checked == ['Fast', 'Fast', 'Slow']

    def test_all_the_threads_taken(self, file_app, slow, caplog):
        """
        After a minute of waiting the health check says busy, and the log says, once, which queries hold the threads.
        """
        file_app.config['SCHEDULER_MAX_WORKERS'] = 1
        waiting = make_query('Waiting')
        scheduler.dispatch_due_queries(file_app)
        self.wait_for(lambda: list(scheduler._waiting) == [waiting.id])
        assert health(file_app)[1] == 'healthy'   # many queries due in the same minute
        scheduler._waiting[waiting.id] -= timedelta(minutes=2)
        status, says, checks = health(file_app)
        assert (status, says, checks['queries_running'], checks['queries_waiting']) == (200, 'busy', 1, 1)
        for _ in range(2):
            scheduler.dispatch_due_queries(file_app)
        assert caplog.text.count('all 1 threads busy') == 1 and 'running: Slow.' in caplog.text


def test_locks_left_by_a_stop_are_released_at_startup(app, caplog, monkeypatch):
    """Nothing is running yet: otherwise those queries would wait a quarter of an hour."""
    stuck = make_query('Stuck', locked_at=get_utc_now())
    monkeypatch.setattr(scheduler, 'scheduler', MagicMock())
    scheduler.init_scheduler(app)
    db.session.expire_all()
    assert stuck.locked_at is None and 'unlocked Stuck' in caplog.text


class TestNotChecked:

    @pytest.fixture
    def rounds(self, file_app, scheduler_pool):
        """The scheduler, a round a minute (or every so many), with a clock that only these rounds move."""
        clock = MovingClock(datetime(2026, 11, 16, 9, 0, tzinfo=timezone.utc))

        def go(minutes, every=1):
            for _ in range(0, minutes, every):
                clock.time += timedelta(minutes=every)
                scheduler.dispatch_due_queries(file_app)
                scheduler.shutdown()   # the next round finds the checks of this one ended
                for thread in threading.enumerate():
                    if thread.name == 'late-alert':
                        thread.join(10)
        with clock.running(), edges.source(return_value=read(['ID'], [])):
            yield go

    @pytest.fixture
    def alerts(self, rounds):
        """The alerts sent: by email, to the channels."""
        with edges.system_emails(return_value=True) as emails, \
                edges.channel_system_message(return_value=False) as channels:
            yield SimpleNamespace(emails=emails, channels=channels,
                                  to=lambda: [call.args[0] for call in emails.call_args_list])

    def test_a_disk_that_fills_up_and_has_room_again(self, file_app, rounds, alerts):
        query = make_query('Orders', email_recipients='ops@x.it', channels=[make_channel('Hook')],
                           check_interval_minutes=5)
        page = file_app.test_client()
        rounds(1)
        before = page.get('/api/errors/summary').get_json()['signature']
        for times in (1, 3):
            with edges.full_disk('INSERT'):
                rounds(9)    # due since 9:05, and at 9:10 not checked for five minutes, which is not yet late
                assert alerts.emails.call_count == times - 1 and health(file_app)[:2] == (200, 'healthy')
                rounds(3)
                status, says, checks = health(file_app)
                assert (status, says, checks['scheduler'], checks['queries_late']) == (503, 'unhealthy', 'late', 1)
                assert '<strong>Orders</strong>' in page.get('/').get_data(as_text=True)
                # What the pages watch to update themselves
                assert page.get('/api/errors/summary').get_json()['signature'] == f'{before}-late'
                recipients, _, title, lines, *_ = alerts.emails.call_args.args
                assert (recipients, title) == (['ops@x.it'], 'ErrorEngine is not checking 1 query')
                assert 'Orders' in lines[0] and lines[1] == 'Why: (sqlite3.OperationalError) database or disk is full'
            rounds(8)
            assert alerts.emails.call_count == alerts.channels.call_count == times + 1
            assert alerts.emails.call_args.args[0] == ['ops@x.it']
            assert alerts.emails.call_args.args[2] == 'ErrorEngine checks every query again'
            assert [channel.id for channel in alerts.channels.call_args.args[4]] == [query.notification_channels[0].id]
            _, says, checks = health(file_app)
            assert (says, checks['last_scheduler_run']) == ('healthy', utc_iso(get_utc_now()))

    def test_the_alert_goes_out_when_it_can(self, rounds, alerts):
        """Not during a pause, and again at every round until it has reached someone."""
        make_query('Orders', email_recipients='ops@x.it', check_interval_minutes=5)
        pause_notifications(20)
        with edges.full_disk('INSERT'):
            rounds(19)
            assert not alerts.emails.called
            alerts.emails.return_value = False
            rounds(3)
            alerts.emails.return_value = True
            rounds(5)
        assert alerts.emails.call_count == 4

    def test_those_that_become_late_after_an_alert_get_one_more(self, rounds, alerts):
        """One for all of them, an hour after the one before. The last one goes to those who got either."""
        make_query('First', email_recipients='one@x.it', check_interval_minutes=5)
        make_query('Hourly', email_recipients='two@x.it', check_interval_minutes=60)
        make_query('Hourly too', email_recipients='two@x.it', check_interval_minutes=60,
                   schedule_reference_time=datetime(2026, 1, 1, 0, 20).time())
        rounds(1)
        with edges.full_disk('INSERT'):
            rounds(60, every=5)
            assert alerts.to() == [['one@x.it']]
            rounds(90, every=5)   # and no other while they stay the same
        rounds(2)
        assert alerts.to() == [['one@x.it'], ['one@x.it', 'two@x.it'], ['one@x.it', 'two@x.it']]

    def test_a_check_that_runs_is_late_only_past_the_longest_one(self, app):
        """Running here, or in another process."""
        query = make_query()
        for running, note in ((scheduler._in_flight, {query.id}),
                              (scheduler._not_checked, {query.id: scheduler.ALREADY_RUNNING})):
            running.update(note)
            for more, late in ((-1, []), (1, [query.id])):
                longest = monitor_service.longest_check() + timedelta(minutes=more)
                scheduler._due_since[query.id] = get_utc_now() - longest
                assert scheduler.late_queries() == late
            running.clear()

    def test_a_query_of_every_minute_is_not_late(self, rounds):
        """It is due at every round, and each check starts the count again."""
        make_query('Orders', check_interval_minutes=1)
        rounds(10)
        assert scheduler.late_queries() == []

    def test_a_check_that_is_skipped_says_why(self, rounds, alerts):
        make_query('Orders', email_recipients='ops@x.it')
        with edges.checks(return_value={'status': 'skipped', 'error_message': 'the reason'}):
            rounds(7)
        assert alerts.emails.call_args.args[3][1] == 'Why: the reason'

    def test_a_schedule_that_cannot_be_worked_out(self, rounds, alerts, monkeypatch):
        query = make_query('Orders', email_recipients='ops@x.it')
        monkeypatch.setattr(MonitoredQuery, 'should_run_now', lambda self: 1 / 0)
        rounds(7)
        assert scheduler.late_queries() == [query.id] and alerts.emails.call_count == 1

    def test_a_query_that_waited_for_a_thread_past_its_window_is_checked(self, rounds, monkeypatch):
        """It was in its window when it became due."""
        query = make_query('Orders', schedule_days=str((get_local_now() + timedelta(days=1)).isoweekday()))
        monkeypatch.setattr(MonitoredQuery, 'should_run_now', lambda self: (True, 'due'))
        rounds(1)
        db.session.expire_all()
        assert query.last_check_at is not None and scheduler.late_queries() == []
