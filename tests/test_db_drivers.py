"""
The database drivers: what each library gets from a connection, connections closed and abandoned in time, changes kept
only where writes are allowed, and the values. How Java for IBM i starts is in test_jvm.py.
"""
import sqlite3
import sys
import threading
import types
from contextlib import closing
from unittest.mock import MagicMock, patch

import pytest

from errorengine.models import DatabaseConnection
from errorengine.sources import db_drivers
from errorengine.sources.db_drivers import ALL_DRIVERS, as400, base, ibmi
from errorengine.sources.db_drivers.base import DatabaseDriver
from tests import edges

LIMITS = {'connect_timeout': 15, 'query_timeout': 300}   # as by default (config.py)
ERP = {'host': 'erp.local', 'port': None, 'database': 'LIB', 'username': 'u', 'password': 'p'}


@pytest.mark.parametrize('db_type, library, given', [
    ('oracle', 'oracledb', {'user': 'u', 'password': 'p', 'dsn': 'erp.local:1521/LIB', 'tcp_connect_timeout': 15.0}),
    ('mysql', 'pymysql', {'host': 'erp.local', 'port': 3306, 'database': 'LIB', 'user': 'u', 'password': 'p',
                          'connect_timeout': 15, 'read_timeout': 300, 'write_timeout': 300}),
    ('sqlserver', 'pymssql', {'server': 'erp.local', 'port': 1433, 'database': 'LIB', 'user': 'u', 'password': 'p',
                              'login_timeout': 15, 'timeout': 300}),
    ('postgres', 'psycopg', {'host': 'erp.local', 'port': 5432, 'dbname': 'LIB', 'user': 'u', 'password': 'p',
                             'connect_timeout': 15, 'keepalives_idle': 30, 'keepalives_interval': 10,
                             'keepalives_count': 3, 'prepare_threshold': None}),
])
def test_what_each_library_gets(app, db_type, library, given):
    """The fields of a connection saved without a port, and the limits in the settings."""
    pytest.importorskip(library)
    with patch(f'{library}.connect') as connect:
        assert DatabaseConnection(name='ERP', db_type=db_type, **ERP).test_connection()['status'] == 'ok'
    assert connect.call_args.kwargs == given
    if db_type == 'oracle':
        assert connect.return_value.call_timeout == 300000


@pytest.fixture
def jt400(monkeypatch):
    """IBM i without Java: the addresses that JT400 is asked to connect to."""
    urls = []
    java_sql = types.ModuleType('java.sql')
    java_sql.DriverManager = types.SimpleNamespace(getConnection=lambda url, user, password: urls.append(url))
    monkeypatch.setitem(sys.modules, 'java', types.ModuleType('java'))
    monkeypatch.setitem(sys.modules, 'java.sql', java_sql)
    monkeypatch.setattr(ibmi.jvm, 'ensure_started', lambda: None)
    monkeypatch.setattr(ibmi, '_attach_as_daemon', lambda: None)
    return urls


class TestIBM:

    def test_jt400(self, jt400):
        """Read only comes last: when a property comes twice, the last one counts."""
        for writes in (True, False):
            ibmi.IBMiDriver(**LIMITS, writes=writes).connect(**ERP)
        assert jt400[0] == ('jdbc:as400://erp.local;libraries=LIB;naming=sql;errors=full;date format=iso;'
                            'login timeout=15;socket timeout=330000;query timeout mechanism=cancel')
        assert jt400[1] == jt400[0] + ';access=read only'

    def test_ibm_db(self):
        driver = as400.AS400Driver(**LIMITS)
        with edges.ibm_db() as ibm_db:
            # It gives a DECIMAL as text
            ibm_db.configure_mock(**{
                'num_fields.return_value': 2, 'field_name': lambda statement, i: ('QTY', 'CODE')[i],
                'field_type': lambda statement, i: ('decimal', 'string')[i],
                'fetch_assoc.side_effect': [{'QTY': '12.000', 'CODE': '12.000'}, {'QTY': '1,5'}, False]})
            assert driver.read(**ERP, sql='SELECT QTY, CODE FROM T') == (
                ['QTY', 'CODE'], [{'QTY': 12, 'CODE': '12.000'}, {'QTY': '1,5', 'CODE': None}])
            # 446: the DRDA port of IBM i, which this driver uses through DB2 Connect
            assert ibm_db.connect.call_args.args == ('DATABASE=LIB;HOSTNAME=erp.local;PORT=446;PROTOCOL=TCPIP;UID=u;'
                                                     'PWD=p;CONNECTTIMEOUT=15;', '', '')
            assert ibm_db.set_option.call_args.args[1] == {ibm_db.SQL_ATTR_QUERY_TIMEOUT: 300}
            assert ibm_db.close.call_args.args == (ibm_db.connect.return_value,)   # it has no close() of its own
            for step, says in (('execute', 'Error running'), ('prepare', 'Error preparing'),
                               ('connect', 'Cannot connect')):
                getattr(ibm_db, step).return_value = None
                with pytest.raises((RuntimeError, ConnectionError), match=says):
                    driver.read(**ERP, sql='SELECT 1')

    @pytest.mark.parametrize('field, label', [('host', 'Host'), ('database', 'Library'), ('username', 'Username')])
    def test_a_semicolon_in_a_field_is_refused_before_connecting(self, jt400, field, label):
        """Joined into the text of the connection, it would add another setting, such as another host."""
        fields = {**ERP, field: 'x;HOSTNAME=elsewhere', 'password': 'pass;word'}
        says = f'{label}: the character ; is not allowed'
        assert ibmi.IBMiDriver(**LIMITS).test_connection(**fields) == {'status': 'error', 'message': says}
        with edges.ibm_db() as ibm_db:
            refused = as400.AS400Driver(**LIMITS).test_connection(**fields)['message']
            assert refused == says.replace('Library', 'Database')
            ibm_db.connect.assert_not_called()
        assert jt400 == []


class SlowDriver(DatabaseDriver):
    """A database that answers only when told to."""

    def __init__(self, **limits):
        super().__init__(**{'connect_timeout': 15, 'query_timeout': 30, **limits})
        self.answers, self.closed = threading.Event(), threading.Event()

    def connect(self, *args):
        return self.connects() if hasattr(self, 'connects') else object()

    def close(self, connection):
        self.closed.set()


class TestADatabaseThatStopsAnswering:
    """
    It cannot stop itself at the time limit: the check goes on, and the connection is closed when the library returns.
    """

    def test_while_connecting(self, monkeypatch):
        monkeypatch.setattr(base, 'CONNECT_GRACE_SECONDS', 0)
        driver = SlowDriver(connect_timeout=0.1)
        driver.connects = lambda: driver.answers.wait(10)
        with pytest.raises(TimeoutError, match='no response within 0.1 seconds'):
            driver.open(None, None, None, None, None)
        assert not driver.closed.is_set()
        driver.answers.set()
        assert driver.closed.wait(5)

    def test_during_a_query(self, monkeypatch):
        monkeypatch.setattr(base, 'QUERY_GRACE_SECONDS', 0.1)
        driver = SlowDriver(query_timeout=0.1)
        driver.run = lambda connection, sql: driver.answers.wait(10)
        with pytest.raises(TimeoutError, match='no response within 0.2 seconds'):
            driver.read(**ERP, sql='SELECT 1')
        driver.answers.set()
        assert driver.closed.wait(5)

    def test_the_error_of_the_database_comes_first(self):
        """It says more, for example which statement took too long."""
        driver = SlowDriver()
        driver.run = MagicMock(side_effect=RuntimeError('canceling statement due to statement timeout'))
        with pytest.raises(RuntimeError, match='canceling statement'):
            driver.read(**ERP, sql='SELECT 1')
        assert driver.closed.is_set()

    def test_sqlite_stops_by_itself(self):
        numbers = 'WITH RECURSIVE n(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM n{}) SELECT COUNT(*) AS HOW_MANY FROM n'
        driver, memory = ALL_DRIVERS['sqlite'](connect_timeout=5, query_timeout=0.2), {**ERP, 'database': ':memory:'}
        assert driver.read(**memory, sql=numbers.format(' WHERE x < 5000')) == (['HOW_MANY'], [{'HOW_MANY': 5000}])
        with pytest.raises(TimeoutError, match='Query stopped after 0.2 seconds'):
            driver.read(**memory, sql=numbers.format(''))


class TestTheLimitOfRows:
    """Beyond it the query fails, and the rest is not read."""

    @pytest.mark.parametrize('db_type', ['sqlite', 'postgres', 'mysql', 'sqlserver', 'oracle', 'as400', 'ibmi'])
    def test_it(self, db_type, jt400):
        if db_type == 'oracle':
            pytest.importorskip('oracledb')
        rows, connection = [], MagicMock()
        cursor = connection.cursor()
        cursor.description = [('ID',)]
        cursor.fetchmany = lambda size: [(i,) for i in rows[:size]]
        cursor.__iter__.side_effect = lambda: iter([(i,) for i in rows])
        result = connection.createStatement().getResultSet()
        result.next.side_effect = lambda: bool(rows) and rows.pop() is not None
        result.getMetaData().getColumnCount.return_value = 1
        result.getObject.return_value = JavaValue('java.lang.Integer', 1)
        driver = ALL_DRIVERS[db_type](**LIMITS, max_rows=3)
        with edges.ibm_db() as ibm_db:
            ibm_db.num_fields.return_value = 1
            ibm_db.fetch_assoc.side_effect = lambda statement: bool(rows) and {'ID': rows.pop()}
            rows[:] = range(3)
            assert len(driver.execute_query(connection, 'SELECT ID FROM T')[1]) == 3
            rows[:] = range(1000)
            with pytest.raises(base.TooManyRows, match='more than 3 rows'):
                driver.execute_query(connection, 'SELECT ID FROM T')
        assert len(rows) == (996 if db_type in ('as400', 'ibmi') else 1000)


class TestWrites:
    """What a statement changes is committed where the connection allows writes, rolled back elsewhere."""

    @pytest.mark.parametrize('db_type', ['sqlite', 'postgres', 'mysql', 'sqlserver', 'oracle'])
    def test_committed_only_where_allowed(self, db_type):
        connection = MagicMock()
        connection.cursor().description = None   # no rows, as after an INSERT: some libraries fail when asked for them
        assert ALL_DRIVERS[db_type](**LIMITS, writes=True).run(connection, 'INSERT INTO t VALUES (1)') == ([], [])
        assert connection.commit.called and not connection.rollback.called
        connection.reset_mock()
        # Without columns it is not a query to monitor: read as no rows, it would resolve every open error
        with pytest.raises(ValueError, match='gives no columns'):
            ALL_DRIVERS[db_type](**LIMITS).run(connection, 'SELECT writes_something()')
        assert connection.rollback.called and not connection.commit.called

    def test_ibm_i_saves_each_statement_as_it_runs(self, jt400):
        connection = MagicMock()
        connection.createStatement().execute.return_value = False   # an update count, no rows
        assert ibmi.IBMiDriver(**LIMITS, writes=True).run(connection, 'INSERT INTO t VALUES (1)') == ([], [])
        assert not (connection.commit.called or connection.createStatement().getResultSet.called)
        with edges.ibm_db() as ibm_db:
            ibm_db.num_fields.return_value = 0
            assert as400.AS400Driver(**LIMITS, writes=True).run('connection', 'INSERT INTO t VALUES (1)') == ([], [])
        assert not (ibm_db.commit.called or ibm_db.fetch_assoc.called)

    def test_sqlite_refuses_what_changes_data(self, tmp_path):
        """Temporary tables and other files too, which the check of the text does not see."""
        path = tmp_path / 'source.db'
        with closing(sqlite3.connect(path)) as database:
            database.execute('CREATE TABLE t (id INTEGER)')
        driver = ALL_DRIVERS['sqlite'](**LIMITS)
        for sql in ('INSERT INTO t VALUES (1) RETURNING id', 'DROP TABLE t', 'CREATE TEMP TABLE x (a)',
                    f"ATTACH DATABASE '{tmp_path / 'other.db'}' AS other"):
            with pytest.raises(sqlite3.OperationalError, match='readonly|too many attached databases'):
                driver.read(**{**ERP, 'database': str(path)}, sql=sql)
        assert not (tmp_path / 'other.db').exists()


def test_a_sqlite_text_that_is_not_utf_8_shows_its_odd_characters():
    """SQLite keeps any bytes in a text. If one row gave an error, the query would find no others."""
    driver = ALL_DRIVERS['sqlite'](**LIMITS)
    _, rows = driver.read(**{**ERP, 'database': ':memory:'}, sql="SELECT CAST(X'506572F2' AS TEXT) AS note")
    assert rows == [{'note': 'Per\ufffd'}]


def test_two_columns_with_one_name_are_refused():
    """They would be one in the rows, with the value of the last."""
    with pytest.raises(ValueError, match='more than one column named ID: give each its own name, with AS'):
        ALL_DRIVERS['sqlite'](**LIMITS).read(**{**ERP, 'database': ':memory:'}, sql='SELECT 1 AS ID, 2 AS ID')


def test_postgres_through_pgbouncer():
    """
    The limit of the query goes with its transaction, in one pipeline: PgBouncer refuses it as an option of the
    connection.
    """
    steps = MagicMock()
    ALL_DRIVERS['postgres'](**LIMITS).send(steps.connection, steps.cursor, 'SELECT 1')
    assert [str(step) for step in steps.mock_calls] == [
        'call.connection.pipeline()', 'call.connection.pipeline().__enter__()',
        "call.connection.execute('SET LOCAL statement_timeout = 300000')", "call.cursor.execute('SELECT 1')",
        'call.connection.pipeline().__exit__(None, None, None)']


def test_the_values_of_postgres_read_as_text():
    psycopg = pytest.importorskip('psycopg')
    from psycopg.adapt import AdaptersMap, Transformer
    from errorengine.sources.db_drivers.postgres import _some_values_as_text
    adapters = AdaptersMap(psycopg.adapters)
    _some_values_as_text(adapters)

    def load(name, text):
        loader = Transformer(adapters).get_loader(adapters.types[name].oid, psycopg.pq.Format.TEXT)
        return base.plain_value(loader.load(text))
    # Dates and times that Python does not have, and an object of Python in an array
    assert [load('date', b'infinity'), load('timestamp', b'-infinity'), load('timetz', b'24:00:00+01')] == [
        'infinity', '-infinity', '24:00:00+01']
    assert load('uuid', b'a0eebc99-9c0b-4ef8-bb6d-6bb9bd380a11') == 'a0eebc99-9c0b-4ef8-bb6d-6bb9bd380a11'
    assert load('timestamp', b'2026-01-01 10:00:00') == '2026-01-01T10:00:00'


def test_a_driver_that_is_not_installed_says_what_it_needs(monkeypatch):
    monkeypatch.setattr(ALL_DRIVERS['oracle'], 'library', 'not_installed_here')
    monkeypatch.delitem(db_drivers.DRIVERS, 'oracle', raising=False)
    with pytest.raises(ValueError, match=r'^The Oracle driver is not installed: it needs oracledb==[\d.]+ \(docs/'):
        db_drivers.get_driver('oracle', **LIMITS)
    with pytest.raises(ValueError, match='^Unknown type of database: access. The known ones: sqlite, oracle, '):
        db_drivers.get_driver('access', **LIMITS)


def test_a_connection_that_fails_says_why_without_its_secrets(monkeypatch):
    driver = ALL_DRIVERS['postgres'](**LIMITS)
    refused = ConnectionError('Cannot reach https://u:s3cret@erp.local')
    monkeypatch.setattr(driver, 'open', MagicMock(side_effect=refused))
    assert driver.test_connection(**ERP) == {'status': 'error', 'message': 'Cannot reach https://***@erp.local'}


class JavaValue:
    """A value as JT400 gives it: the name of its class, and what Python makes of it."""

    def __init__(self, java_class, value, parent=None):
        self.value = value
        of = types.SimpleNamespace(getName=lambda: java_class, getSuperclass=lambda: parent and types.SimpleNamespace(
            getName=lambda: parent))
        self.getClass = lambda: of

    def __str__(self):
        return str(self.value)

    def __int__(self):
        return int(self.value)

    def __float__(self):
        return float(self.value)

    def __bool__(self):
        return self.value

    def __bytes__(self):
        return self.value


class BigDecimal(JavaValue):
    def __init__(self, text):
        super().__init__('java.math.BigDecimal', text)

    def stripTrailingZeros(self):
        return BigDecimal(self.value.rstrip('0').rstrip('.')) if '.' in self.value else self

    def scale(self):
        return len(self.value.partition('.')[2])

    def toBigInteger(self):
        return self.value


class Clob(JavaValue):
    def length(self):
        return len(self.value)

    def getSubString(self, start, length):
        return self.value[start - 1:start - 1 + length]


class SQLXML(JavaValue):
    def getString(self):
        return self.value


class Blob(JavaValue):
    """Its bytes are not read."""


@pytest.mark.parametrize('value, read', [
    (JavaValue('java.lang.String', 'Città'), 'Città'), (JavaValue('java.lang.Long', 2 ** 40), 2 ** 40),
    (JavaValue('java.lang.Double', 2.25), 2.25), (JavaValue('java.lang.Boolean', False), False), (None, None),
    (BigDecimal('12.50'), 12.5), (BigDecimal('3.00'), 3), (BigDecimal('12345678901234567890'), '12345678901234567890'),
    (JavaValue('java.sql.Date', '2026-11-27'), '2026-11-27'),
    # JT400's own, with more digits than Python has
    (JavaValue('AS400JDBCTimestamp', '2026-11-27 10:00:00.123456789012', 'java.sql.Timestamp'),
     '2026-11-27T10:00:00.123456'),
    # Objects that are not read: otherwise the value would be their name and address in memory, different at each check
    (Clob('AS400JDBCClobLocator', 'Order 12 failed'), 'Order 12 failed'), (Clob('AS400JDBCClobLocator', ''), ''),
    (SQLXML('AS400JDBCSQLXML', '<a/>'), '<a/>'), (Blob('AS400JDBCBlobLocator', None), '<binary>'),
    (JavaValue('[B', b'\xc3'), '<binary>'),
])
def test_the_values_of_java(jt400, value, read):
    for kind in (Clob, SQLXML, Blob):
        setattr(sys.modules['java.sql'], kind.__name__, kind)
    found = base.plain_value(ibmi.IBMiDriver(**LIMITS)._java_to_python(value))
    assert found == read and type(found) is type(read)
