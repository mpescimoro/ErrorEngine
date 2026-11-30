"""
The identity of an error, version 2: the hash of the key values as a JSON list. A value containing | no longer
merges two errors, NULL is told apart from an empty value, two columns with the same name are refused instead
of being reduced to one. Migration 2 recomputes the hashes of the open errors, so that an upgrade notifies
nothing again.
"""
import hashlib
import sqlite3
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from unittest.mock import patch

import pytest

import migrations
from models import db, DatabaseConnection, ErrorRecord, SchemaMigration
from tests.helpers import make_query
from utils import get_utc_now


def h(data, keys=('ID', 'CODE')):
    return ErrorRecord.calculate_hash(data, list(keys))


def v1(data, keys):
    """The formula of 2.5.1, as the hashes of a database of before were computed."""
    values = []
    for field in keys:
        value = next((v for k, v in data.items() if k.upper() == field.upper()), None)
        values.append(str(value) if value is not None else '')
    return hashlib.sha256('|'.join(values).encode()).hexdigest()


class TestTheHash:

    def test_a_value_with_the_separator_stays_apart(self):
        assert h({'ID': 'a|b', 'CODE': 'c'}) != h({'ID': 'a', 'CODE': 'b|c'})
        assert v1({'ID': 'a|b', 'CODE': 'c'}, ['ID', 'CODE']) == v1({'ID': 'a', 'CODE': 'b|c'}, ['ID', 'CODE'])

    def test_null_is_not_an_empty_value(self):
        assert h({'ID': '1', 'CODE': None}) != h({'ID': '1', 'CODE': ''})
        assert h({'ID': '1', 'CODE': None}) == h({'ID': '1'})       # missing: as NULL

    def test_the_same_from_the_row_and_from_the_saved_data(self):
        """Migration 2 computes the hashes from the saved data: they must be those of the rows."""
        rows = [{'ID': 'ORD-1', 'CODE': None}, {'ID': 7, 'CODE': 2.5}, {'ID': True, 'CODE': 'Pescimoro à 日本'},
                {'ID': {'a': 1, 'b': [1, 2]}, 'CODE': ''}, {'id': '9', 'code': 'x', 'OTHER': 'y'}]
        for row in rows:
            saved = ErrorRecord(error_hash='x')
            saved.set_error_data(row)
            assert h(saved.get_error_data()) == h(row), row

    def test_the_migration_computes_it_as_the_model(self):
        for row in ({'ID': '1', 'CODE': None}, {'ID': 'a|b', 'CODE': ''}, {'ID': 3}):
            assert migrations._identity_v2(row, ['ID', 'CODE']) == h(row)


class TestTheMigration:

    def database_of_before(self, query, rows):
        """Active errors with the hashes of 2.5.1, and migration 2 not yet run."""
        for row in rows:
            error = ErrorRecord(query_id=query.id, error_hash=v1(row, query.get_key_fields_list()))
            error.set_error_data(row)
            db.session.add(error)
        db.session.query(SchemaMigration).filter(SchemaMigration.number >= 2).delete()
        db.session.commit()

    def check(self, query, rows):
        from monitor_service import monitor_service
        with patch('monitor_service.execute_query_source', return_value=(['ID', 'CODE'], rows)), \
                patch('monitor_service.email_service.send_error_notification',
                      return_value={'success': True, 'recipients': ['ops@example.com']}) as send:
            return monitor_service.check_query(query, force=True), send

    def test_an_upgrade_notifies_nothing_again(self, app):
        query = make_query(email_recipients='ops@example.com', key_fields='ID,CODE')
        rows = [{'ID': '1', 'CODE': 'E1'}, {'ID': '2', 'CODE': None}, {'ID': '3', 'CODE': ''}]
        self.database_of_before(query, rows)
        resolved = ErrorRecord(query_id=query.id, error_hash='old', resolved_at=get_utc_now())
        resolved.set_error_data({'ID': '0', 'CODE': 'E0'})
        db.session.add(resolved)
        db.session.commit()
        assert migrations.run_migrations() == ['002 error identity v2']
        db.session.expire_all()
        assert sorted(e.error_hash for e in ErrorRecord.query.filter_by(resolved_at=None)) == sorted(map(h, rows))
        assert db.session.get(ErrorRecord, resolved.id).error_hash == 'old'    # history as it was
        result, send = self.check(query, rows)
        assert (result['new_errors'], result['resolved_errors']) == (0, 0) and not send.called

    def test_key_fields_changed_before_the_upgrade(self, app):
        """Open errors saved with other key fields can share the new identity: the oldest stays, the others
        are resolved, and ErrorEngine still starts."""
        query = make_query(email_recipients='ops@example.com', key_fields='ID,CODE')
        self.database_of_before(query, [{'ID': '1', 'CODE': 'a'}, {'ID': '1', 'CODE': 'b'}])
        query.key_fields = 'ID'
        db.session.commit()
        assert migrations.run_migrations() == ['002 error identity v2']
        active = ErrorRecord.query.filter_by(resolved_at=None).all()
        assert [error.get_error_data() for error in active] == [{'ID': '1', 'CODE': 'a'}]
        result, _ = self.check(query, [{'ID': '1', 'CODE': 'c'}])
        assert (result['new_errors'], result['resolved_errors']) == (0, 0)

    def test_an_error_hidden_by_the_old_hash_shows_up(self, app):
        """('a|b', 'c') and ('a', 'b|c') were one error: after the upgrade the second is an error of its own."""
        query = make_query(email_recipients='ops@example.com', key_fields='ID,CODE')
        self.database_of_before(query, [{'ID': 'a|b', 'CODE': 'c'}])
        migrations.run_migrations()
        result, _ = self.check(query, [{'ID': 'a|b', 'CODE': 'c'}, {'ID': 'a', 'CODE': 'b|c'}])
        assert (result['new_errors'], result['resolved_errors']) == (1, 0)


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
        from db_drivers import ibmi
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
            ibmi.IBMiDriver().run(Connection(), 'SELECT 1 AS ID, 2 AS ID FROM SYSIBM.SYSDUMMY1', False)

    def test_refused_by_ibm_db_too(self):
        pytest.importorskip('ibm_db')
        from db_drivers.as400 import AS400Driver
        with patch('db_drivers.as400.ibm_db') as ibm_db:
            ibm_db.exec_immediate.return_value = 'statement'
            ibm_db.num_fields.return_value = 2
            ibm_db.field_name.side_effect = lambda statement, i: 'ID'
            ibm_db.fetch_assoc.side_effect = [{'ID': 2}, False]
            with pytest.raises(ValueError, match='more than one column named ID'):
                AS400Driver().run('connection', 'SELECT 1 AS ID, 2 AS ID FROM SYSIBM.SYSDUMMY1', False)

    def test_the_check_says_so(self, app, tmp_path):
        from monitor_service import monitor_service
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
        from db_drivers.base import plain_value
        assert plain_value(value) == plain and type(plain_value(value)) is type(plain)

    def test_a_row_keeps_the_old_text_of_what_reads_differently(self):
        from db_drivers.sqlite import SQLiteDriver
        row = SQLiteDriver()._row(['A', 'B', 'C', 'D'], (Decimal('12.000'), 'x', 5, datetime(2026, 11, 27, 10)))
        assert row == {'A': 12, 'B': 'x', 'C': 5, 'D': '2026-11-27T10:00:00'}
        assert row.legacy == {'A': '12.000', 'D': '2026-11-27 10:00:00'}
        assert SQLiteDriver()._row(['A'], ('x',)).legacy is None

    def test_ibm_db_decimals_read_as_numbers(self):
        """ibm_db gives DECIMAL, NUMERIC and DECFLOAT as text; a CHAR that reads as a number stays text."""
        pytest.importorskip('ibm_db')
        from db_drivers.as400 import AS400Driver
        types = {'AMOUNT': 'decimal', 'RATE': 'real', 'CODE': 'string', 'COMMA': 'decimal'}
        with patch('db_drivers.as400.ibm_db') as ibm_db:
            ibm_db.exec_immediate.return_value = 'statement'
            ibm_db.num_fields.return_value = len(types)
            ibm_db.field_name.side_effect = lambda statement, i: list(types)[i]
            ibm_db.field_type.side_effect = lambda statement, i: list(types.values())[i]
            ibm_db.fetch_assoc.side_effect = [{'AMOUNT': '12.000', 'RATE': '1.50', 'CODE': '12.000',
                                               'COMMA': '12,5'}, False]
            columns, rows = AS400Driver().run('connection', 'SELECT * FROM T', False)
        assert rows == [{'AMOUNT': 12, 'RATE': 1.5, 'CODE': '12.000', 'COMMA': '12,5'}]
        assert rows[0].legacy == {'AMOUNT': '12.000', 'RATE': '1.50'}

    def test_jt400_timestamps_read_as_dates(self, monkeypatch):
        from db_drivers import ibmi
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
        columns, rows = ibmi.IBMiDriver().run(connection, 'SELECT AT FROM T', False)
        assert rows == [{'AT': '2026-11-27T10:00:00.123456'}]
        assert rows[0].legacy == {'AT': '2026-11-27 10:00:00.123456789012'}


class TestBinaryKeyFields:
    """Binary data is not read: as a key field it would make every row one error."""

    def test_the_check_says_so(self, app, tmp_path):
        from db_drivers.sqlite import SQLiteDriver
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
    from monitor_service import monitor_service
    with patch('monitor_service.email_service.send_error_notification',
               return_value={'success': True, 'recipients': ['ops@example.com']}) as send:
        return monitor_service.check_query(query, force=True), send


class TestErrorsSavedWhileEveryValueWasText:
    """Their identity is the text of the values: the first check finds them by it, and nothing is notified again."""

    def test_numbers_that_read_differently(self, app, tmp_path):
        connection = sqlite_source(tmp_path, [(12.0, 'a'), (7.5, 'b')])
        query = make_query(db_connection_id=connection.id, sql_query='SELECT ID, NAME FROM T',
                           email_recipients='ops@example.com')
        for row in ({'ID': '12.0', 'NAME': 'a'}, {'ID': '7.5', 'NAME': 'b'}):   # as they were saved
            error = ErrorRecord(query_id=query.id, error_hash=h(row, ['ID']), notify_pending=False, email_sent=True)
            error.set_error_data(row)
            db.session.add(error)
        db.session.commit()
        for _ in range(2):
            result, send = run_check(query)
            assert (result['new_errors'], result['resolved_errors']) == (0, 0) and not send.called
        errors = ErrorRecord.query.filter_by(resolved_at=None).order_by(ErrorRecord.id).all()
        assert [e.get_error_data() for e in errors] == [{'ID': 12, 'NAME': 'a'}, {'ID': 7.5, 'NAME': 'b'}]
        assert [e.error_hash for e in errors] == [h({'ID': 12}, ['ID']), h({'ID': 7.5}, ['ID'])]

    def test_an_old_identity_another_row_has_now_stays_with_it(self, app):
        from db_drivers.base import Row
        query = make_query(email_recipients='ops@example.com')
        error = ErrorRecord(query_id=query.id, error_hash=h({'ID': '12'}, ['ID']), notify_pending=False)
        error.set_error_data({'ID': '12'})
        db.session.add(error)
        db.session.commit()
        moved = Row({'ID': 'A'})
        moved.legacy = {'ID': '12'}
        with patch('monitor_service.execute_query_source', return_value=(['ID'], [moved, {'ID': '12'}])):
            result, _ = run_check(query)
        assert (result['new_errors'], result['resolved_errors']) == (1, 0)
        assert db.session.get(ErrorRecord, error.id).error_hash == h({'ID': '12'}, ['ID'])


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
