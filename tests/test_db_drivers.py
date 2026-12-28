"""
Database drivers: connections closed through the driver, the default port for a connection
saved without one, what a statement changes kept only where writes are allowed, big DECIMAL
values kept exact. Java for IBM i is in test_jvm.py.
"""
import contextlib
import re
import sys
import threading
import time
import types
from unittest.mock import MagicMock, patch

import pytest

from errorengine.models import db, DatabaseConnection
from errorengine.sources.db_drivers.base import DatabaseDriver
from tests import edges
from tests.helpers import job_result


class WithoutClose:
    """Like ibm_db.IBM_DBConnection: no close() method."""


class FakeDriver(DatabaseDriver):

    def __init__(self):
        super().__init__(query_timeout=30)
        self.closed = []

    def connect(self, *args):
        return WithoutClose()

    def run(self, connection, sql):
        return ['X'], [{'X': '1'}]

    def close(self, connection):
        self.closed.append(connection)


class TestConnectionClosing:

    def test_query_run(self, app):
        driver = FakeDriver()
        connection = DatabaseConnection(name='as400', db_type='as400')
        with patch.object(DatabaseConnection, 'get_driver', return_value=driver):
            assert connection.execute_query('SELECT 1') == (['X'], [{'X': '1'}])
        assert len(driver.closed) == 1

    def test_test_query_from_the_page(self, app, client):
        connection = DatabaseConnection(name='as400', db_type='as400', host='h')
        db.session.add(connection)
        db.session.commit()
        driver = FakeDriver()
        with patch.object(DatabaseConnection, 'get_driver', return_value=driver):
            data = job_result(client, client.post(f'/api/connections/{connection.id}/test-query',
                                                  json={'sql': 'SELECT 1'}))
        assert data['valid'] is True and len(driver.closed) == 1


class TestADatabaseThatStopsAnswering:
    """It cannot stop its own query at the time limit: the check goes on without it."""

    def test_past_the_limit_and_a_grace(self):
        from errorengine.sources.db_drivers import base
        driver, answers = FakeDriver(), threading.Event()
        driver.query_timeout = 0.2
        driver.run = lambda connection, sql: (answers.wait(10), ([], []))[1]
        started = time.monotonic()
        with patch.object(base, 'QUERY_GRACE_SECONDS', 0.1), \
                pytest.raises(TimeoutError, match='Query on .*: no response within 0.3 seconds'):
            driver.read('h', 1, 'db', 'u', 'p', 'SELECT 1')
        assert time.monotonic() - started < 5 and driver.closed == []
        answers.set()   # the library lets go of the connection
        for _ in range(100):
            if driver.closed:
                break
            time.sleep(0.02)
        assert len(driver.closed) == 1

    def test_its_own_error_comes_first(self):
        """It says more, as which statement took too long."""
        driver = FakeDriver()
        driver.run = MagicMock(side_effect=RuntimeError('canceling statement due to statement timeout'))
        with pytest.raises(RuntimeError, match='canceling statement'):
            driver.read('h', 1, 'db', 'u', 'p', 'SELECT 1')
        assert len(driver.closed) == 1


class TestPortLeftEmpty:
    """A connection saved without a port uses the driver's default, as the test in the form does."""

    def connection(self, db_type, port=None):
        return DatabaseConnection(name='ERP', db_type=db_type, host='db', port=port, database='X3',
                                  username='u', password='p')

    def test_oracle(self, app):
        pytest.importorskip('oracledb')
        with patch('oracledb.connect') as connect:
            assert self.connection('oracle').test_connection()['status'] == 'ok'
            assert connect.call_args.kwargs['dsn'] == 'db:1521/X3'
            self.connection('oracle', port=1600).test_connection()   # a port given is kept
            assert connect.call_args.kwargs['dsn'] == 'db:1600/X3'

    def test_as400(self, app, monkeypatch):
        from errorengine.sources.db_drivers import DRIVERS, as400
        monkeypatch.setitem(DRIVERS, 'as400', as400.AS400Driver)
        with edges.ibm_db() as ibm_db:
            assert self.connection('as400').test_connection()['status'] == 'ok'
        # 446: the DRDA port of IBM i, what this driver connects to through DB2 Connect
        assert 'PORT=446;' in ibm_db.connect.call_args.args[0]


class TestDeclarations:
    """The connection form shows the fields each driver declares, with their names."""

    def test_the_form(self, app, client):
        from errorengine.sources.db_drivers import DRIVERS
        html = client.get('/connections/new').get_data(as_text=True)
        for db_type, driver in DRIVERS.items():
            option = re.search(rf'<option value="{db_type}"[^>]*>', html).group()
            for name, value in (('port', driver.default_port or ''), ('network', int(driver.network)),
                                ('port-field', int(driver.port_field)), ('credentials', int(driver.credentials)),
                                ('database-label', driver.database_label), ('database-help', driver.database_help)):
                assert f'data-{name}="{value}"' in option, (db_type, name)


class NoRowsCursor:
    """The cursor of an INSERT: no description, and psycopg, pymssql and oracledb fail when asked for rows."""
    description = None

    def execute(self, sql):
        pass

    def fetchall(self):
        raise AssertionError('rows asked to a statement without them')

    __iter__ = fetchall

    def fetchone(self):
        """Only the sql_mode MySQL asks before the statement: the default one."""
        return ('',)

    def close(self):
        pass


class Transaction:
    def __init__(self):
        self.ends = []
        # psycopg: a setting of the server, and whether the transaction that follows is BEGIN READ ONLY
        self.info = types.SimpleNamespace(parameter_status={'standard_conforming_strings': 'on'}.get)
        self.read_only = False

    def cursor(self):
        return NoRowsCursor()

    def pipeline(self):
        """psycopg: the statement goes in a pipeline."""
        return contextlib.nullcontext()

    def execute(self, sql):
        """sqlite3: PRAGMA query_only."""

    def setlimit(self, category, limit):
        """sqlite3: no database attached."""

    def commit(self):
        self.ends.append('commit')

    def rollback(self):
        self.ends.append('rollback')


class TestWrites:
    """What a statement changes is committed where the connection allows writes, rolled back elsewhere."""

    @pytest.mark.parametrize('db_type', ['sqlite', 'postgres', 'mysql', 'sqlserver', 'oracle'])
    def test_committed_only_where_allowed_and_a_statement_without_rows_is_not_an_error(self, db_type):
        from errorengine.sources.db_drivers import DRIVERS
        if db_type not in DRIVERS:
            pytest.skip(f'{db_type} driver not installed')
        connection = Transaction()
        assert DRIVERS[db_type](writes=True).run(connection, 'INSERT INTO t VALUES (1)') == ([], [])
        # Elsewhere no columns is no query for a monitor: read as no rows, it would resolve every open error
        with pytest.raises(ValueError, match='gives no columns'):
            DRIVERS[db_type]().run(connection, 'SELECT writes_something()')
        assert connection.ends == ['commit', 'rollback']

    def test_postgres_asks_the_database_to_refuse_changes(self):
        """Where writes are not allowed, BEGIN READ ONLY before the statement: refused also what the text hides."""
        from errorengine.sources.db_drivers import DRIVERS
        if 'postgres' not in DRIVERS:
            pytest.skip('postgres driver not installed')
        events, reader, writer = [], Transaction(), Transaction()
        for connection in (reader, writer):
            connection.cursor = lambda connection=connection: types.SimpleNamespace(
                execute=lambda sql: events.append((sql, connection.read_only)), description=None, close=lambda: None)
        with pytest.raises(ValueError, match='gives no columns'):
            DRIVERS['postgres']().run(reader, 'SELECT 1')
        DRIVERS['postgres'](writes=True).run(writer, 'INSERT INTO t VALUES (1)')
        assert events == [('SELECT 1', True), ('INSERT INTO t VALUES (1)', False)]
        assert reader.ends + writer.ends == ['rollback', 'commit']

    def test_postgres_values_as_psycopg2_gave_them(self):
        """So the key fields of the open errors keep their identity, and a query that ran does not fail."""
        psycopg = pytest.importorskip('psycopg')
        from datetime import date, datetime, time, timezone
        from psycopg.adapt import AdaptersMap, Transformer
        from errorengine.sources.db_drivers.postgres import _values_as_psycopg2
        adapters = AdaptersMap(psycopg.adapters)
        _values_as_psycopg2(adapters)

        def load(name, text, array=False):
            oid = adapters.types[name].array_oid if array else adapters.types[name].oid
            return Transformer(adapters).get_loader(oid, psycopg.pq.Format.TEXT).load(text)

        assert [load('date', b'infinity'), load('date', b'-infinity')] == [date.max, date.min]
        assert [load('timestamp', b'infinity'), load('timestamp', b'-infinity')] == [datetime.max, datetime.min]
        assert load('timestamptz', b'infinity') == datetime.max.replace(tzinfo=timezone.utc)
        assert [load('time', b'24:00:00'), load('timetz', b'24:00:00+01').isoformat()] == [time(0), '00:00:00+01:00']
        assert [load('record', b'(1,a)'), load('record', b'{"(1,a)"}', array=True)] == ['(1,a)', '{"(1,a)"}']
        assert load('int4multirange', b'{[1,3)}') == '{[1,3)}'
        assert load('date', b'2026-01-01') == date(2026, 1, 1)

    def test_sqlite_file(self, tmp_path):
        """
        Where writes are not allowed the check of the text refuses them, and SQLite itself refuses them too,
        temporary tables and other files as well: what a check of the text cannot see.
        """
        import sqlite3
        from contextlib import closing
        from errorengine.sources.db_drivers.sqlite import SQLiteDriver
        path = tmp_path / 'source.db'
        with closing(sqlite3.connect(path)) as c, c:
            c.execute('CREATE TABLE t (id INTEGER)')
        writer, reader = SQLiteDriver(writes=True), SQLiteDriver()
        with closing(writer.open(None, None, str(path), None, None)) as connection:
            assert writer.run(connection, 'INSERT INTO t VALUES (2) RETURNING id') == (['id'], [{'id': 2}])
        for sql in ('INSERT INTO t VALUES (1) RETURNING id', 'DELETE FROM t', 'DROP TABLE t', 'CREATE TEMP TABLE x (a)',
                    f"ATTACH DATABASE '{tmp_path / 'other.db'}' AS other"):
            with closing(reader.open(None, None, str(path), None, None)) as connection:
                with pytest.raises(ValueError, match='which can change data'):
                    reader.run(connection, sql)
                reader.read_only(connection)
                with pytest.raises(sqlite3.OperationalError, match='readonly|too many attached databases'):
                    reader.execute_query(connection, sql)
                assert reader.run(connection, 'SELECT id FROM t') == (['id'], [{'id': 2}])
        assert not (tmp_path / 'other.db').exists()

    def test_a_sqlite_text_that_is_not_utf_8_shows_its_odd_characters(self, tmp_path):
        """SQLite keeps any bytes in a text: with an error for one row, the query would find no others."""
        import sqlite3
        from contextlib import closing
        from errorengine.sources.db_drivers.sqlite import SQLiteDriver
        path = tmp_path / 'source.db'
        with closing(sqlite3.connect(path)) as c, c:
            c.execute('CREATE TABLE t (id INTEGER, note TEXT)')
            c.execute("INSERT INTO t VALUES (1, CAST(X'506572F2' AS TEXT)), (2, 'però')")
        driver = SQLiteDriver(query_timeout=5)
        rows = driver.read(None, None, str(path), None, None, 'SELECT note FROM t ORDER BY id')[1]
        assert [row['note'] for row in rows] == ['Per\ufffd', 'però']

    def test_ibm_i_jt400_keeps_autocommit_and_reads_nothing_after_an_insert(self, monkeypatch):
        from errorengine.sources.db_drivers import ibmi
        monkeypatch.setattr(ibmi, '_attach_as_daemon', lambda: None)

        class Statement:
            def execute(self, sql):
                return False     # an update count, no rows

            def getResultSet(self):
                raise AssertionError('rows asked to a statement without them')

            def close(self):
                pass

        class Connection:
            """Without setAutoCommit, commit and rollback: calling them fails the test."""
            def createStatement(self):
                return Statement()

        assert ibmi.IBMiDriver(writes=True).run(Connection(), 'INSERT INTO t VALUES (1)') == ([], [])
        with pytest.raises(ValueError, match='gives no columns'):
            ibmi.IBMiDriver().run(Connection(), 'SELECT writes_something() FROM SYSIBM.SYSDUMMY1')

    def test_ibm_i_ibm_db_keeps_autocommit_and_reads_nothing_after_an_insert(self):
        from errorengine.sources.db_drivers.as400 import AS400Driver
        with edges.ibm_db() as ibm_db:
            ibm_db.exec_immediate.return_value = 'statement'
            ibm_db.num_fields.return_value = 0
            assert AS400Driver(writes=True).run('connection', 'INSERT INTO t VALUES (1)') == ([], [])
            with pytest.raises(ValueError, match='gives no columns'):
                AS400Driver().run('connection', 'SELECT writes_something() FROM SYSIBM.SYSDUMMY1')
            ibm_db.autocommit.assert_not_called()
            ibm_db.commit.assert_not_called()
            ibm_db.rollback.assert_not_called()
            ibm_db.fetch_assoc.assert_not_called()


@pytest.fixture
def jt400(monkeypatch):
    """IBM i without Java: the URLs JT400 is asked to connect to."""
    from errorengine.sources.db_drivers import ibmi
    urls = []
    java_sql = types.ModuleType('java.sql')
    java_sql.DriverManager = types.SimpleNamespace(getConnection=lambda url, user, password: urls.append(url))
    monkeypatch.setitem(sys.modules, 'java', types.ModuleType('java'))
    monkeypatch.setitem(sys.modules, 'java.sql', java_sql)
    monkeypatch.setattr(ibmi.jvm, 'ensure_started', lambda: None)
    monkeypatch.setattr(ibmi, '_attach_as_daemon', lambda: None)
    return urls


class TestFieldsOfAS400AndIBMi:
    """Joined into the text of the connection: a ; would add a setting of its own, as another host."""

    @pytest.mark.parametrize('field', ['host', 'database', 'username'])
    def test_a_semicolon_is_refused_before_connecting(self, jt400, field):
        from errorengine.sources.db_drivers.ibmi import IBMiDriver
        fields = {'host': 'erp.local', 'port': 446, 'database': 'LIB', 'username': 'USER', 'password': 'pass;word'}
        fields[field] += ';HOSTNAME=elsewhere'
        label = {'host': 'Host', 'database': 'Library', 'username': 'Username'}[field]
        says = f'{label}: the character ; is not allowed'
        assert IBMiDriver().test_connection(**fields) == {'status': 'error', 'message': says}
        assert jt400 == []
        from errorengine.sources.db_drivers.as400 import AS400Driver
        with edges.ibm_db() as ibm_db:
            assert AS400Driver().test_connection(**fields)['message'] == says.replace('Library', 'Database')
            ibm_db.connect.assert_not_called()

    def test_a_saved_connection_too(self, app, jt400):
        # A saved connection reaches the driver only where JPype is installed: who chooses the drivers may leave it out
        pytest.importorskip('jpype', reason='the IBM i driver needs JPype, not installed here')
        connection = DatabaseConnection(name='IBM i', db_type='ibmi', host='erp.local', database='LIB;proxy server=x')
        db.session.add(connection)
        db.session.commit()
        with pytest.raises(ValueError, match='Library: the character ; is not allowed'):
            connection.execute_query('SELECT 1 FROM SYSIBM.SYSDUMMY1')
        assert jt400 == []

    def test_jt400_reads_only_where_writes_are_not_allowed(self, jt400):
        """Its properties after the fields, read only last: where a property comes twice, the last one counts."""
        from errorengine.sources.db_drivers.ibmi import IBMiDriver
        for writes in (False, True):
            IBMiDriver(connect_timeout=15, query_timeout=30, writes=writes).connect('erp.local', None, 'LIB', 'USER',
                                                                                   'pw')
        assert jt400[0].startswith('jdbc:as400://erp.local;libraries=LIB;naming=sql;')
        assert jt400[0].endswith(';query timeout mechanism=cancel;access=read only')
        assert jt400[1] == jt400[0][:-len(';access=read only')]


def test_a_connection_whose_driver_is_not_installed_says_what_it_needs(app, monkeypatch):
    from errorengine.sources import db_drivers
    monkeypatch.setattr(db_drivers.ALL_DRIVERS['oracle'], 'library', 'not_installed_here')
    monkeypatch.delitem(db_drivers.DRIVERS, 'oracle', raising=False)
    with pytest.raises(ValueError, match=r'^The Oracle driver is not installed: it needs oracledb==[\d.]+ \(docs/'):
        db_drivers.get_driver('oracle')
    with pytest.raises(ValueError, match='^Unknown type of database: access. The known ones: sqlite, oracle, '):
        db_drivers.get_driver('access')


@pytest.mark.parametrize('db_type', ['sqlite', 'oracle', 'postgres', 'mysql', 'sqlserver', 'as400', 'ibmi'])
def test_a_connection_that_fails_says_why_without_its_secrets(monkeypatch, db_type):
    """Every driver, AS/400 and IBM i too: the error of the test of a connection goes through the same redaction."""
    from errorengine.sources.db_drivers import ALL_DRIVERS
    driver = ALL_DRIVERS[db_type]()

    def refused(*args):
        raise ConnectionError('Cannot reach https://admin:s3cret@erp.local:446/LIB')
    monkeypatch.setattr(driver, 'open', refused)
    result = driver.test_connection('erp.local', 446, 'LIB', 'admin', 's3cret')
    assert result['status'] == 'error' and 'erp.local' in result['message'] and 's3cret' not in result['message']


def test_big_integer_decimal_stays_exact():
    from errorengine.sources.db_drivers.ibmi import IBMiDriver

    class BigDecimal:
        def __init__(self, text):
            self.text = text

        def getClass(self):
            return MagicMock(getName=lambda: 'java.math.BigDecimal')

        def stripTrailingZeros(self):
            return self

        def scale(self):
            return 0

        def toBigInteger(self):
            return self.text

        def longValue(self):
            return -6101065172474983726      # what a Java long keeps of it

    driver = IBMiDriver.__new__(IBMiDriver)
    assert driver._java_to_python(BigDecimal('12345678901234567890')) == 12345678901234567890
