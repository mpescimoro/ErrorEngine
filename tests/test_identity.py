"""
The identity of an error: the hash of the key values as a JSON list. A value containing | does not merge two
errors, NULL is told apart from an empty value, two columns with the same name are refused instead of being
reduced to one, and there is one active error per identity.
"""
import hashlib
import sqlite3
import sys
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from types import ModuleType

import pytest
from sqlalchemy import event
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from errorengine.models import db, DatabaseConnection, ErrorRecord
from errorengine.utils import get_utc_now
from tests import edges
from tests.helpers import make_query, read


def h(data, keys=('ID', 'CODE')):
    return ErrorRecord.calculate_hash(data, list(keys))


class TestTheHash:

    def test_a_value_with_the_separator_stays_apart(self):
        assert h({'ID': 'a|b', 'CODE': 'c'}) != h({'ID': 'a', 'CODE': 'b|c'})

    def test_only_the_key_fields_count(self):
        """Their names in any case, a missing one as NULL, not as empty. Another formula would make every open
        error look new: the hash of a row is fixed here."""
        assert h({'ID': '001', 'CODE': 'ERR001'}) == hashlib.sha256(b'["001","ERR001"]').hexdigest()
        assert h({'id': '001', 'code': 'ERR001', 'MESSAGE': 'B'}) == h({'ID': '001', 'CODE': 'ERR001', 'MESSAGE': 'A'})
        assert h({'ID': '001'}) == h({'ID': '001', 'CODE': None}) != h({'ID': '001', 'CODE': ''})
        assert h({'ID': '002', 'CODE': 'ERR001'}) != h({'ID': '001', 'CODE': 'ERR001'})

    def test_the_same_from_the_row_and_from_the_saved_data(self):
        """Other key fields saved: the hashes come from the saved data, and must be those of the rows."""
        rows = [{'ID': 'ORD-1', 'CODE': None}, {'ID': 7, 'CODE': 2.5}, {'ID': True, 'CODE': 'Pescimoro à 日本'},
                {'ID': {'a': 1, 'b': [1, 2]}, 'CODE': ''}, {'id': '9', 'code': 'x', 'OTHER': 'y'}]
        for row in rows:
            saved = ErrorRecord(error_hash='x')
            saved.set_error_data(row)
            assert h(saved.get_error_data()) == h(row), row


class TestColumnsWithTheSameName:

    def test_refused_instead_of_reduced_to_one(self, app, tmp_path):
        path = tmp_path / 'source.db'
        sqlite3.connect(path).close()
        connection = DatabaseConnection(name='Source', db_type='sqlite', database=str(path), is_active=True)
        db.session.add(connection)
        db.session.commit()
        with pytest.raises(ValueError, match='more than one column named ID: give each its own name'):
            connection.execute_query('SELECT 1 AS ID, 2 AS ID')
        assert connection.execute_query('SELECT 1 AS ID, 2 AS id')[0] == ['ID', 'id']   # names told apart by case

    def test_refused_by_jt400_too(self, monkeypatch):
        """The IBM i drivers save each statement as it runs: the check holds for them too."""
        from errorengine.sources.db_drivers import ibmi
        monkeypatch.setattr(ibmi, '_attach_as_daemon', lambda: None)

        class Columns:
            def getColumnCount(self):
                return 2

            def getColumnName(self, i):
                return 'ID'

        class Rows:
            left = 1

            def getMetaData(self):
                return Columns()

            def next(self):
                self.left -= 1
                return self.left >= 0

            def getObject(self, i):
                return None

            def close(self):
                pass

        class Statement:
            def execute(self, sql):
                return True

            def getResultSet(self):
                return Rows()

            def close(self):
                pass

        class Connection:
            def createStatement(self):
                return Statement()

        with pytest.raises(ValueError, match='more than one column named ID'):
            ibmi.IBMiDriver().run(Connection(), 'SELECT 1 AS ID, 2 AS ID FROM SYSIBM.SYSDUMMY1')

    def test_refused_by_ibm_db_too(self):
        pytest.importorskip('ibm_db')
        from errorengine.sources.db_drivers.as400 import AS400Driver
        with edges.ibm_db() as ibm_db:
            ibm_db.exec_immediate.return_value = 'statement'
            ibm_db.num_fields.return_value = 2
            ibm_db.field_name.side_effect = lambda statement, i: 'ID'
            ibm_db.fetch_assoc.side_effect = [{'ID': 2}, False]
            with pytest.raises(ValueError, match='more than one column named ID'):
                AS400Driver().run('connection', 'SELECT 1 AS ID, 2 AS ID FROM SYSIBM.SYSDUMMY1')

    def test_the_check_says_so(self, app, tmp_path):
        from errorengine.monitor_service import monitor_service
        path = tmp_path / 'source.db'
        with sqlite3.connect(path) as c:
            c.execute('CREATE TABLE a (ID INTEGER)')
            c.execute('CREATE TABLE b (ID INTEGER)')
            c.execute('INSERT INTO a VALUES (1)')
            c.execute('INSERT INTO b VALUES (2)')
        c.close()
        connection = DatabaseConnection(name='Source', db_type='sqlite', database=str(path), is_active=True)
        db.session.add(connection)
        db.session.commit()
        query = make_query(db_connection_id=connection.id, sql_query='SELECT * FROM a, b', email_recipients='')
        result = monitor_service.check_query(query, force=True)
        assert result['status'] == 'error' and 'more than one column named ID' in result['error_message']
        assert ErrorRecord.query.count() == 0


class TestOneFormForEveryDriver:
    """Numbers in one form and dates in ISO 8601, from every driver: the identity, the emails and the webhooks."""

    @pytest.mark.parametrize('value, plain', [
        (Decimal('12.000'), 12), (Decimal('1.500'), 1.5), (Decimal('-0.25'), -0.25), (12.0, 12), (0.1, 0.1),
        (Decimal('12345678901234567.89'), '12345678901234567.89'), (2 ** 53 - 1, 2 ** 53 - 1),
        # More than the 28 digits of a Decimal context: every one of them
        (Decimal('12345678901234567890.1234567890'), '12345678901234567890.123456789'),
        (Decimal('99999999999999999999999999999.9'), '99999999999999999999999999999.9'),
        (2 ** 53, '9007199254740992'), (True, True), ('12.000', '12.000'), (None, None),
        (datetime(2026, 11, 27, 10, 0), '2026-11-27T10:00:00'), (date(2026, 11, 27), '2026-11-27'),
        (time(10, 0), '10:00:00'), (b'\x00', '<binary>'), (memoryview(b'x'), '<binary>'),
        (float('nan'), 'nan'), (Decimal('NaN'), 'NaN'), (timedelta(days=1, hours=2), '1 day, 2:00:00')])
    def test_plain_values(self, value, plain):
        from errorengine.sources.db_drivers.base import plain_value
        assert plain_value(value) == plain and type(plain_value(value)) is type(plain)

    def test_ibm_db_decimals_read_as_numbers(self):
        """ibm_db gives DECIMAL, NUMERIC and DECFLOAT as text; a CHAR that reads as a number stays text."""
        pytest.importorskip('ibm_db')
        from errorengine.sources.db_drivers.as400 import AS400Driver
        types = {'AMOUNT': 'decimal', 'RATE': 'real', 'CODE': 'string', 'COMMA': 'decimal'}
        with edges.ibm_db() as ibm_db:
            ibm_db.exec_immediate.return_value = 'statement'
            ibm_db.num_fields.return_value = len(types)
            ibm_db.field_name.side_effect = lambda statement, i: list(types)[i]
            ibm_db.field_type.side_effect = lambda statement, i: list(types.values())[i]
            ibm_db.fetch_assoc.side_effect = [{'AMOUNT': '12.000', 'RATE': '1.50', 'CODE': '12.000',
                                               'COMMA': '12,5'}, False]
            columns, rows = AS400Driver().run('connection', 'SELECT * FROM T')
        assert rows == [{'AMOUNT': 12, 'RATE': 1.5, 'CODE': '12.000', 'COMMA': '12,5'}]

    def test_jt400_timestamps_read_as_dates(self, monkeypatch):
        from errorengine.sources.db_drivers import ibmi
        monkeypatch.setattr(ibmi, '_attach_as_daemon', lambda: None)

        class JavaClass:
            def __init__(self, name, parent=None):
                self.name, self.parent = name, parent

            def getName(self):
                return self.name

            def getSuperclass(self):
                return self.parent

        class Timestamp:
            """JT400's own timestamp, picoseconds included, built on java.sql.Timestamp."""
            def getClass(self):
                return JavaClass('com.ibm.as400.access.AS400JDBCTimestamp', JavaClass('java.sql.Timestamp'))

            def __str__(self):
                return '2026-11-27 10:00:00.123456789012'

        class Rows:
            left = 1

            def getMetaData(self):
                return type('Columns', (), {'getColumnCount': lambda self: 1, 'getColumnName': lambda self, i: 'AT'})()

            def next(self):
                self.left -= 1
                return self.left >= 0

            def getObject(self, i):
                return Timestamp()

            def close(self):
                pass

        statement = type('Statement', (), {'execute': lambda self, sql: True, 'getResultSet': lambda self: Rows(),
                                           'close': lambda self: None})()
        connection = type('Connection', (), {'createStatement': lambda self: statement})()
        columns, rows = ibmi.IBMiDriver().run(connection, 'SELECT AT FROM T')
        assert rows == [{'AT': '2026-11-27T10:00:00.123456'}]

    def test_jt400_large_objects_read_as_text_and_binary_data_as_binary(self, monkeypatch):
        """
        JT400 gives a CLOB or an XML as an object, whose name and address were the value: a key field changed at
        every check. Their text is read; a BLOB and a CHAR FOR BIT DATA are binary data, as with the other drivers.
        """
        from errorengine.sources.db_drivers import ibmi
        monkeypatch.setattr(ibmi, '_attach_as_daemon', lambda: None)
        java_sql = ModuleType('java.sql')
        java_sql.Blob, java_sql.Clob, java_sql.SQLXML = (type(name, (), {}) for name in ('Blob', 'Clob', 'SQLXML'))
        monkeypatch.setitem(sys.modules, 'java', ModuleType('java'))
        monkeypatch.setitem(sys.modules, 'java.sql', java_sql)

        class JavaClass:
            def __init__(self, name):
                self.name = name

            def getName(self):
                return self.name

            def getSuperclass(self):
                return None

        class Clob(java_sql.Clob):
            """A locator, as JT400 gives a long CLOB: the text is read through it."""
            def __init__(self, text):
                self.text = text

            def getClass(self):
                return JavaClass('com.ibm.as400.access.AS400JDBCClobLocator')

            def length(self):
                return len(self.text)

            def getSubString(self, position, length):
                return self.text[position - 1:position - 1 + length]

            def __str__(self):
                return 'com.ibm.as400.access.AS400JDBCClobLocator@5dfcfece'

        class Xml(java_sql.SQLXML):
            def getClass(self):
                return JavaClass('com.ibm.as400.access.AS400JDBCSQLXML')

            def getString(self):
                return '<a>1</a>'

        class Blob(java_sql.Blob):
            def getClass(self):
                return JavaClass('com.ibm.as400.access.AS400JDBCBlobLocator')

        class Bits(bytes):
            """A byte[], as JPype gives a column of binary data: here 'C1 ' in EBCDIC, CCSID 65535."""
            def getClass(self):
                return JavaClass('[B')

        values = {'NOTE': Clob('Order 12 failed'), 'EMPTY': Clob(''), 'DOC': Xml(), 'PIC': Blob(),
                  'CODE': Bits(b'\xc3\xf1@')}

        class Rows:
            left = 1

            def getMetaData(self):
                return type('Columns', (), {'getColumnCount': lambda self: len(values),
                                            'getColumnName': lambda self, i: list(values)[i - 1]})()

            def next(self):
                self.left -= 1
                return self.left >= 0

            def getObject(self, i):
                return list(values.values())[i - 1]

            def close(self):
                pass

        statement = type('Statement', (), {'execute': lambda self, sql: True, 'getResultSet': lambda self: Rows(),
                                           'close': lambda self: None})()
        connection = type('Connection', (), {'createStatement': lambda self: statement})()
        columns, rows = ibmi.IBMiDriver().run(connection, 'SELECT * FROM T')
        assert rows == [{'NOTE': 'Order 12 failed', 'EMPTY': '', 'DOC': '<a>1</a>', 'PIC': '<binary>',
                         'CODE': '<binary>'}]
        assert rows[0].binary == ('PIC', 'CODE')


class TestBinaryKeyFields:
    """Binary data is not read: as a key field it would make every row one error."""

    def test_the_check_says_so(self, app, tmp_path):
        from errorengine.sources.db_drivers.sqlite import SQLiteDriver
        assert SQLiteDriver()._row(['A', 'B'], (b'\x01', 'x')).binary == ('A',)
        path = tmp_path / 'source.db'
        with sqlite3.connect(path) as c:
            c.execute('CREATE TABLE T (ID BLOB, NAME TEXT)')
            c.executemany('INSERT INTO T VALUES (?, ?)', [(b'\x01', 'a'), (b'\x02', 'b')])
        c.close()
        connection = DatabaseConnection(name='Source', db_type='sqlite', database=str(path), is_active=True)
        db.session.add(connection)
        db.session.commit()
        query = make_query(db_connection_id=connection.id, sql_query='SELECT ID, NAME FROM T', key_fields='id')
        result, send = run_check(query)
        assert result['status'] == 'error' and 'Key fields with binary data' in result['error_message']
        assert ': id.' in result['error_message'] and ErrorRecord.query.count() == 0
        query.key_fields = 'NAME'
        result, send = run_check(query)
        assert result['status'] == 'success' and ErrorRecord.query.count() == 2


def sqlite_source(tmp_path, rows):
    """A SQLite file with the table T (ID REAL, NAME TEXT) and these rows, and its connection."""
    path = tmp_path / 'source.db'
    with sqlite3.connect(path) as c:
        c.execute('CREATE TABLE T (ID REAL, NAME TEXT)')
        c.executemany('INSERT INTO T VALUES (?, ?)', rows)
    c.close()
    connection = DatabaseConnection(name='Source', db_type='sqlite', database=str(path), is_active=True)
    db.session.add(connection)
    db.session.commit()
    return connection


def run_check(query):
    from errorengine.monitor_service import monitor_service
    with edges.emails(return_value={'success': True, 'recipients': ['ops@example.com']}) as send:
        return monitor_service.check_query(query, force=True), send


class TestKeyFieldsChanged:
    """Saving other key fields: the open errors keep being the same errors, nothing is notified again."""

    def form(self, query, connection, key_fields):
        return {'name': query.name, 'source_type': 'database', 'db_connection_id': str(connection.id),
                'sql_query': query.sql_query, 'key_fields': key_fields, 'is_active': 'on',
                'check_interval_value': '15', 'check_interval_unit': 'minutes', 'schedule_days': '1,2,3,4,5,6,7',
                'reminder_interval_minutes': '60', 'reminder_max_count': '5', 'email_recipients': 'ops@example.com'}

    def query_with_errors(self, tmp_path, rows):
        connection = sqlite_source(tmp_path, rows)
        query = make_query(db_connection_id=connection.id, sql_query='SELECT ID, NAME FROM T',
                           email_recipients='ops@example.com')
        result, send = run_check(query)
        assert result['new_errors'] == len(rows) and send.called
        return query, connection

    def test_more_key_fields(self, app, client, tmp_path):
        query, connection = self.query_with_errors(tmp_path, [(1, 'a'), (2, 'b')])
        assert client.post(f'/queries/{query.id}/edit', data=self.form(query, connection, 'ID,NAME')).status_code == 302
        result, send = run_check(query)
        assert (result['new_errors'], result['resolved_errors']) == (0, 0) and not send.called

    def test_the_same_key_fields_say_nothing(self, app, client, tmp_path):
        query, connection = self.query_with_errors(tmp_path, [(1, 'a'), (2, 'a')])
        page = client.post(f'/queries/{query.id}/edit', data=self.form(query, connection, 'ID'),
                           follow_redirects=True).get_data(as_text=True)
        assert 'Query updated!' in page and 'With the new key fields' not in page
        assert ErrorRecord.query.filter_by(resolved_at=None).count() == 2

    def test_errors_that_become_one(self, app, client, tmp_path):
        query, connection = self.query_with_errors(tmp_path, [(1, 'a'), (2, 'a')])
        page = client.post(f'/queries/{query.id}/edit', data=self.form(query, connection, 'NAME'),
                           follow_redirects=True).get_data(as_text=True)
        assert 'With the new key fields 1 open error is the same as an older one: resolved' in page
        open_errors = ErrorRecord.query.filter_by(resolved_at=None).all()
        assert [e.get_error_data() for e in open_errors] == [{'ID': 1, 'NAME': 'a'}]
        result, send = run_check(query)
        assert (result['new_errors'], result['resolved_errors']) == (0, 0) and not send.called

    def test_an_identity_that_stays_is_taken(self, app):
        """The row of one error lacks the new key field and keeps its identity, which another one would take."""
        query = make_query(key_fields='ID')
        for data in ({'ID': '1'}, {'ID': '2', 'CODE': '1'}):
            error = ErrorRecord(query_id=query.id, error_hash=h(data, ['ID']))
            error.set_error_data(data)
            db.session.add(error)
        db.session.commit()
        query.key_fields = 'CODE'
        assert ErrorRecord.carry_open_errors(query) == 1
        db.session.commit()
        assert [e.get_error_data() for e in ErrorRecord.query.filter_by(resolved_at=None)] == [{'ID': '1'}]

    def test_a_key_field_the_rows_did_not_have(self, app, client, tmp_path):
        """The SQL changes with it: the next check decides, as for a new query."""
        query, connection = self.query_with_errors(tmp_path, [(1, 'a')])
        form = self.form(query, connection, 'CODE')
        form['sql_query'] = "SELECT ID, NAME, 'X' || ID AS CODE FROM T"
        assert client.post(f'/queries/{query.id}/edit', data=form).status_code == 302
        assert ErrorRecord.query.filter_by(resolved_at=None).one().error_hash == h({'ID': 1}, ['ID'])
        result, send = run_check(query)
        assert (result['new_errors'], result['resolved_errors']) == (1, 1) and send.called


def add_error(query, error_hash, resolved=False, data=None):
    error = ErrorRecord(query_id=query.id, error_hash=error_hash)
    error.set_error_data(data or {'ID': 1})
    if resolved:
        error.resolved_at = get_utc_now()
    db.session.add(error)
    db.session.commit()
    return error


class TestOneActiveErrorPerIdentity:

    def test_refused_by_the_database(self, app):
        query = make_query()
        add_error(query, 'h', resolved=True)
        add_error(query, 'h')                   # resolved before, back now: a new error, allowed
        with pytest.raises(IntegrityError):
            add_error(query, 'h')
        db.session.rollback()
        add_error(make_query('Other'), 'h')     # the same identity in another query

    def test_a_check_that_meets_another_one_stops_and_says_so(self, app):
        """Two checks of the same query at the same time (a lock taken over): the second one to save stops."""
        query = make_query(email_recipients='')
        done = []

        def the_other_check_saved_it_first(session, flush_context, instances):
            new = [item for item in session.new if isinstance(item, ErrorRecord)]
            if new and not done:
                done.append(True)
                session.add(ErrorRecord(query_id=new[0].query_id, error_hash=new[0].error_hash,
                                        error_data=new[0].error_data))
        event.listen(Session, 'before_flush', the_other_check_saved_it_first)
        try:
            with edges.source(return_value=read(['ID'], [{'ID': '1'}])):
                from errorengine.monitor_service import monitor_service
                result = monitor_service.check_query(query, force=True)
        finally:
            event.remove(Session, 'before_flush', the_other_check_saved_it_first)
        assert result['status'] == 'error'
        assert result['error_message'].startswith(
            'Another check of this query saved the same errors at the same time')
        assert 'INSERT' not in result['error_message']
        assert ErrorRecord.query.count() == 0 and query.locked_at is None
