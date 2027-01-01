"""
Queries that cannot read their source: the waits before trying again, the alert after MONITOR_FAILURE_THRESHOLD failures
in a row, the one when they work again, the health check and Settings.
"""
from datetime import datetime, timedelta, timezone

import pytest

from errorengine import scheduler
from errorengine.models import db
from tests import edges
from tests.helpers import MovingClock, check, make_channel, make_connection, make_query

DOWN = ConnectionError('ORA-12541: TNS:no listener')
NOW = datetime(2026, 11, 16, 9, 0, tzinfo=timezone.utc)


@pytest.fixture
def alerts():
    """The alerts sent by email, which arrive. Those to the channels do not."""
    with edges.system_emails(return_value=True) as emails, edges.channel_system_message(return_value=False):
        yield emails


def test_a_failing_source_is_tried_less_and_less(file_app, scheduler_pool):
    """
    With the real scheduler, a round a minute. Never less often than the interval of the query, nor than once an hour.
    """
    clock, tried = MovingClock(NOW), {'Daily': [], 'Often': []}

    def source(query):
        tried[query.name].append(int((clock.time - NOW).total_seconds() // 60))
        clock.time += timedelta(seconds=20)   # lost waiting for an answer: the next round is less than a minute away
        raise DOWN
    with clock.running(), edges.source(side_effect=source):
        make_query('Daily', check_interval_minutes=1440)
        make_query('Often', check_interval_minutes=5)
        for minute in range(190):
            clock.time = NOW + timedelta(minutes=minute)
            scheduler.dispatch_due_queries(file_app)
            scheduler.shutdown()
    assert tried['Daily'] == [0, 1, 2, 4, 8, 16, 32, 64, 124, 184]
    assert tried['Often'][:7] == [0, 1, 2, 4, 8, 13, 18]


def test_the_wait_ends_with_a_check_that_works_or_a_save_of_the_form(app, client):
    query = make_query(db_connection_id=make_connection().id)
    form = {'name': 'Orders', 'source_type': 'database', 'db_connection_id': '1', 'sql_query': 'SELECT 1',
            'key_fields': 'ID', 'check_interval_value': '1', 'check_interval_unit': 'hours', 'is_active': 'on'}
    for fixed in (lambda: check(query), lambda: client.post('/queries/1/edit', data=form)):
        for _ in range(4):
            check(query, DOWN)
        db.session.commit()
        assert query.failure_retry_at is not None
        fixed()   # Run now does not wait
        db.session.expire_all()
        assert query.failure_retry_at is None


class TestTheAlerts:

    def test_once_after_three_failures_and_when_it_works_again(self, app, alerts):
        app.config['TIMEZONE'] = 'Europe/Rome'
        query = make_query(email_recipients='ops@x.it')
        clock = MovingClock(NOW)
        with clock.running():
            for failures in range(1, 6):
                check(query, DOWN)
                assert alerts.call_count == (failures >= 3), failures
                clock.time += timedelta(minutes=1)
            recipients, subject, title, lines, about, kind = alerts.call_args.args
            assert (recipients, kind) == (['ops@x.it'], 'monitor_failed')
            assert subject == '[ErrorEngine] Query failing: Orders'
            assert lines[:2] == ['Failed runs in a row: 3, the first on 16/11/2026 10:00.', f'Last error: {DOWN}']
            check(query)
        assert alerts.call_count == 2 and alerts.call_args.args[1] == '[ErrorEngine] Query recovered: Orders'
        assert alerts.call_args.args[3] == ['The check works again after 5 failed runs (failing since 16/11/2026 '
                                            '10:00).']
        assert (query.consecutive_failures, query.failing_since, query.last_failure_message) == (0, None, None)
        check(query, DOWN)
        check(query)   # neither the alert that it failed, nor the one that it works
        assert alerts.call_count == 2

    @pytest.mark.parametrize('threshold, calls', [(0, 0), (1, 1)])
    def test_the_threshold(self, app, alerts, threshold, calls):
        app.config['MONITOR_FAILURE_THRESHOLD'] = threshold
        query = make_query(email_recipients='ops@x.it')
        for _ in range(4):
            check(query, DOWN)
        assert alerts.call_count == calls

    @pytest.mark.parametrize('admins, routing, told', [
        ('it@x.it, dba@x.it', True, ['it@x.it', 'dba@x.it']), ('', True, ['ops@x.it', 'erp@x.it']),
        ('', False, ['ops@x.it'])])
    def test_who_gets_them(self, app, alerts, admins, routing, told):
        """The administrators or, when there are none, the recipients of the query."""
        app.config.update(MONITOR_FAILURE_THRESHOLD=1, ADMIN_EMAILS=admins)
        query = make_query(email_recipients='ops@x.it', routing_enabled=routing, routing_default_recipients='erp@x.it')
        check(query, DOWN)
        assert alerts.call_args.args[0] == told

    @pytest.mark.parametrize('email, channel', [(False, False), (True, False), (False, True)])
    def test_one_that_reached_nobody_is_sent_again_at_the_next_failure(self, app, email, channel):
        app.config['MONITOR_FAILURE_THRESHOLD'] = 1
        query = make_query(channels=[make_channel('Teams')], email_recipients='ops@x.it')
        with edges.system_emails(return_value=email), edges.channel_system_message(return_value=channel) as message:
            check(query, DOWN)
            check(query, DOWN)
        assert message.call_count == (1 if email or channel else 2)
        assert (query.failure_alerted_at is not None) is (email or channel)


def test_the_health_check_and_settings(app, client):
    assert client.get('/api/health').get_json()['status'] == 'healthy'
    check(make_query('Critical'), DOWN)
    health = client.get('/api/health').get_json()
    assert (health['status'], health['checks']['queries_failing']) == ('degraded', 1)
    page = client.get('/settings').get_data(as_text=True)
    assert 'Not started in this process' in page and 'Critical (1)' in page
    stopped = dict(scheduler.get_scheduler_status(), enabled=True, running=False)
    with edges.scheduler_status(return_value=stopped):
        answer = client.get('/api/health')
    assert (answer.status_code, answer.get_json()['checks']['scheduler']) == (503, 'stopped')
