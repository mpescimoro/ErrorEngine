"""
Timeouts of database sources, SMTP and HTTP; a stuck query does not hold up the others.
"""
import logging
import sqlite3
import threading
import time
from contextlib import closing
from functools import partial
from unittest.mock import MagicMock, call, patch

import pytest

from errorengine.models import db, MonitoredQuery, DatabaseConnection
from errorengine.utils import get_utc_now
from tests import helpers
from tests import edges


make_query = partial(helpers.make_query, name='Critical')

OK = {'success': True}


class TestTimeouts:

    def test_postgres(self):
        pytest.importorskip('psycopg')
        from errorengine.sources.db_drivers.postgres import PostgresDriver
        driver = PostgresDriver(connect_timeout=15, query_timeout=300)
        with patch('psycopg.connect') as connect:
            driver.connect('h', 5432, 'db', 'u', 'p')
        assert connect.call_args.kwargs['connect_timeout'] == 15
        # A server that disappears is noticed in 30 + 3 * 10 seconds, not in the two hours of the system
        assert [connect.call_args.kwargs[f'keepalives_{name}'] for name in ('idle', 'interval', 'count')] == [30, 10, 3]
        # The limit of the query goes with its transaction, in the pipeline: PgBouncer refuses it as an option
        assert 'options' not in connect.call_args.kwargs
        steps = MagicMock()
        driver.send(steps.connection, steps.cursor, 'SELECT 1')
        assert steps.mock_calls == [call.connection.pipeline(), call.connection.pipeline().__enter__(),
                                    call.connection.execute('SET LOCAL statement_timeout = 300000'),
                                    call.cursor.execute('SELECT 1'),
                                    call.connection.pipeline().__exit__(None, None, None)]

    def test_mysql_also_bounds_the_server_greeting(self):
        pytest.importorskip('pymysql')
        from errorengine.sources.db_drivers.mysql import MySQLDriver
        with patch('pymysql.connect') as connect:
            MySQLDriver(connect_timeout=15, query_timeout=300).connect('h', 3306, 'db', 'u', 'p')
        assert connect.call_args.kwargs['connect_timeout'] == 15
        assert connect.call_args.kwargs['read_timeout'] == 300

    def test_sqlserver(self):
        pytest.importorskip('pymssql')
        from errorengine.sources.db_drivers.sqlserver import SQLServerDriver
        with patch('pymssql.connect') as connect:
            SQLServerDriver(connect_timeout=15, query_timeout=300).connect('h', 1433, 'db', 'u', 'p')
        assert connect.call_args.kwargs['login_timeout'] == 15
        assert connect.call_args.kwargs['timeout'] == 300

    def test_oracle(self):
        pytest.importorskip('oracledb')
        from errorengine.sources.db_drivers.oracle import OracleDriver
        with patch('oracledb.connect') as connect:
            connection = OracleDriver(connect_timeout=15, query_timeout=300).connect('h', 1521, 'SVC', 'u', 'p')
        assert connect.call_args.kwargs['tcp_connect_timeout'] == 15.0
        assert connection.call_timeout == 300000

    def test_sqlite_stops_the_long_query(self):
        from errorengine.sources.db_drivers.sqlite import SQLiteDriver
        driver = SQLiteDriver(connect_timeout=5, query_timeout=1)
        endless = ('WITH RECURSIVE n(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM n) '
                   'SELECT COUNT(*) FROM n')
        with closing(driver.open(None, None, ':memory:', None, None)) as connection:
            start = time.monotonic()
            with pytest.raises(TimeoutError):
                driver.execute_query(connection, endless)
            assert time.monotonic() - start < 10
            # The connection stays usable
            assert driver.execute_query(connection, 'SELECT 1 AS X') == (['X'], [{'X': 1}])

    def test_real_sqlite_query_with_timeout(self, app, tmp_path):
        source = tmp_path / 'erp.db'
        # The with of sqlite3 commits but does not close: closing() does
        with closing(sqlite3.connect(source)) as con, con:
            con.execute('CREATE TABLE errs (ID INTEGER, MSG TEXT)')
            con.execute("INSERT INTO errs VALUES (1, 'stuck')")
        connection = DatabaseConnection(name='ERP', db_type='sqlite', database=str(source))
        db.session.add(connection)
        db.session.flush()
        query = make_query(email_recipients='ops@x.it', db_connection_id=connection.id,
                           sql_query='SELECT ID, MSG FROM errs')
        from errorengine.monitor_service import monitor_service
        with edges.emails(return_value=OK):
            result = monitor_service.check_query(query, force=True)
        assert result['status'] == 'success' and result['new_errors'] == 1

    def test_connection_without_answer_abandoned(self):
        from errorengine.sources.db_drivers import base
        closed = []

        class SlowDriver(base.DatabaseDriver):
            def connect(self, *args):
                time.sleep(1.5)
                return 'late connection'

            def execute_query(self, connection, sql):
                return [], []

            def close(self, connection):
                closed.append(connection)

        with patch.object(base, 'CONNECT_GRACE_SECONDS', 0):
            start = time.monotonic()
            with pytest.raises(TimeoutError):
                SlowDriver(connect_timeout=0.3).open('h', 1, 'db', 'u', 'p')
            assert time.monotonic() - start < 1.2
        time.sleep(1.6)
        assert closed == ['late connection']

    def test_drivers_get_the_configured_timeouts(self, app):
        app.config.update(DB_CONNECT_TIMEOUT_SECONDS=7, DB_QUERY_TIMEOUT_SECONDS=42)
        driver = DatabaseConnection(name='c', db_type='sqlite', database=':memory:').get_driver()
        assert (driver.connect_timeout, driver.query_timeout) == (7, 42)

    def test_smtp_with_timeout(self, app):
        from errorengine.notifications.email_service import email_service
        app.config['MAIL_TIMEOUT_SECONDS'] = 12
        with edges.smtp_ssl() as smtp_ssl, edges.smtp() as smtp:
            email_service.test_email('ops@x.it')
        constructor = smtp_ssl if smtp_ssl.called else smtp
        assert constructor.call_args.kwargs['timeout'] == 12
        assert constructor.return_value.quit.called

    def test_http_uses_the_configured_timeout(self, app):
        from errorengine.sources.data_sources import HttpSource
        app.config['HTTP_TIMEOUT_SECONDS'] = 9
        with edges.http_request(return_value=edges.answer([])) as request:
            HttpSource().execute({'url': 'https://example.invalid/errors'})
        assert request.call_args.kwargs['timeout'] == 9


class TestIsolatedScheduler:

    def test_a_stuck_query_does_not_stop_the_others(self, file_app, scheduler_pool):
        slow = make_query(name='Slow')
        fast = make_query(name='Fast')
        release = threading.Event()
        finished = []

        def check(query, force=False):
            if query.name == 'Slow':
                release.wait(10)
            finished.append(query.name)
            return {'status': 'success'}

        with patch.object(MonitoredQuery, 'should_run_now', return_value=(True, 'test')), \
             edges.checks(side_effect=check):
            started = scheduler_pool.dispatch_due_queries(file_app)
            assert sorted(started) == sorted([slow.id, fast.id])
            for _ in range(50):
                if 'Fast' in finished:
                    break
                time.sleep(0.05)
            assert finished == ['Fast']

            # Next round: the slow one is still running and is not started twice
            assert scheduler_pool.dispatch_due_queries(file_app) == [fast.id]
            assert scheduler_pool.get_scheduler_status()['in_flight'] >= 1
            release.set()
            scheduler_pool.shutdown(wait=True)
        assert finished.count('Slow') == 1 and finished.count('Fast') == 2
        assert scheduler_pool.get_scheduler_status()['last_tick_at'] is not None

    def test_a_query_waiting_for_a_thread_for_over_a_minute_makes_the_health_busy(self, file_app, scheduler_pool,
                                                                                caplog):
        from datetime import timedelta
        file_app.config['SCHEDULER_MAX_WORKERS'] = 1
        make_query(name='Slow')
        waiting = make_query(name='Waiting')
        release = threading.Event()

        def check(query, force=False):
            if query.name == 'Slow':
                release.wait(10)
            return {'status': 'success'}

        with patch.object(MonitoredQuery, 'should_run_now', return_value=(True, 'test')), \
             edges.checks(side_effect=check):
            scheduler_pool.dispatch_due_queries(file_app)
            for _ in range(100):
                if list(scheduler_pool._waiting) == [waiting.id]:
                    break
                time.sleep(0.02)
            status = scheduler_pool.get_scheduler_status()
            # Just handed over: a burst of queries due in the same minute is not busy
            assert (status['in_flight'], status['waiting'], status['busy']) == (2, 1, False)
            scheduler_pool._waiting[waiting.id] -= timedelta(minutes=2)
            assert scheduler_pool.get_scheduler_status()['busy'] is True
            # The scheduler is not started in the tests: the status of one that is
            status = dict(scheduler_pool.get_scheduler_status(), enabled=True, running=True)
            with edges.scheduler_status(return_value=status):
                health = file_app.test_client().get('/api/health')
            assert health.status_code == 200 and health.get_json()['status'] == 'busy'
            checks = health.get_json()['checks']
            assert (checks['scheduler'], checks['queries_running'], checks['queries_waiting']) == ('busy', 1, 1)
            with caplog.at_level(logging.WARNING, logger='errorengine.scheduler'):
                scheduler_pool.dispatch_due_queries(file_app)
                scheduler_pool.dispatch_due_queries(file_app)
            busy_lines = [r.getMessage() for r in caplog.records if 'threads busy' in r.getMessage()]
            # Said once, with the query that holds the thread
            assert len(busy_lines) == 1 and 'all 1 threads busy' in busy_lines[0] and 'running: Slow' in busy_lines[0]
            release.set()
            scheduler_pool.shutdown(wait=True)
        assert scheduler_pool.get_scheduler_status()['busy'] is False


class TestLocksAtStartup:
    """A lock still there when ErrorEngine starts was left by a check cut short: nothing runs yet."""

    def test_released(self, app, caplog):
        from errorengine import scheduler
        stuck = make_query(name='Stuck', locked_at=get_utc_now())
        make_query(name='Free')
        with caplog.at_level(logging.WARNING, logger='errorengine.scheduler'):
            assert scheduler.release_locks(app) == 1
        db.session.expire_all()
        assert db.session.get(MonitoredQuery, stuck.id).locked_at is None
        assert 'Stuck' in caplog.text and 'Free' not in caplog.text

    def test_released_when_the_scheduler_starts(self, app, scheduler_pool):
        with patch.object(scheduler_pool, 'scheduler') as aps, \
             patch.object(scheduler_pool, 'release_locks') as release:
            aps.running = False
            scheduler_pool.init_scheduler(app)
        assert release.call_args.args == (app,) and aps.start.called
