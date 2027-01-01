"""
The identity of an error: the values of its key fields, in one form whatever the driver. When the key fields of a query
change, its open errors stay the same errors.
"""
import hashlib
from datetime import date, datetime, time, timedelta
from decimal import Decimal

import pytest
from sqlalchemy.exc import IntegrityError

from errorengine.models import db, DatabaseConnection, ErrorRecord
from errorengine.sources.db_drivers.base import plain_value
from errorengine.utils import get_utc_now
from tests.helpers import active_errors, check, make_query


def identity(data, *key_fields):
    return ErrorRecord.calculate_hash(data, key_fields or ['ID', 'CODE'])


def test_the_hash():
    """Its value is fixed here: with another formula every open error would look new."""
    assert identity({'ID': '001', 'CODE': 'ERR001'}) == hashlib.sha256(b'["001","ERR001"]').hexdigest()
    # Other fields and the case of the names do not count. A value with a separator in it stays apart, and NULL is not
    # an empty value
    assert identity({'id': '1', 'code': 'A', 'MESSAGE': 'B'}) == identity({'ID': '1', 'CODE': 'A'})
    assert identity({'ID': 'a|b', 'CODE': 'c'}) != identity({'ID': 'a', 'CODE': 'b|c'})
    assert identity({'ID': '1'}) == identity({'ID': '1', 'CODE': None}) != identity({'ID': '1', 'CODE': ''})


@pytest.mark.parametrize('row', [
    {'ID': 'ORD-1', 'CODE': None}, {'ID': 7, 'CODE': 2.5}, {'ID': True, 'CODE': 'à 日本'},
    {'ID': {'a': 1, 'b': [1, 2]}, 'CODE': ''}, {'ID': 'cut \ud83d', 'CODE': 'half an emoji'}])
def test_it_is_the_same_from_the_saved_data(row):
    """The open errors take it from there when the key fields change."""
    saved = ErrorRecord()
    saved.set_error_data(row)
    assert identity(saved.get_error_data()) == identity(row)


@pytest.mark.parametrize('value, plain', [
    (Decimal('12.000'), 12), (Decimal('1.500'), 1.5), (12.0, 12), (0.1, 0.1), (True, True), (None, None),
    ('12.000', '12.000'),
    # What a float or JavaScript would change stays text, every digit of it
    (Decimal('12345678901234567890.1234567890'), '12345678901234567890.123456789'), (2 ** 53, '9007199254740992'),
    (2 ** 53 - 1, 2 ** 53 - 1), (float('nan'), 'nan'), (Decimal('NaN'), 'NaN'),
    (datetime(2026, 11, 27, 10, 0), '2026-11-27T10:00:00'), (date(2026, 11, 27), '2026-11-27'), (time(10), '10:00:00'),
    (b'\x00', '<binary>'), (memoryview(b'x'), '<binary>'), (timedelta(days=1, hours=2), '1 day, 2:00:00')])
def test_the_values_in_one_form_for_every_driver(value, plain):
    assert plain_value(value) == plain and type(plain_value(value)) is type(plain)


class TestKeyFieldsChanged:
    """The open errors stay the same errors, so nothing is notified again."""

    @pytest.mark.parametrize('rows, key_fields, merged', [
        ([(1, 'a'), (2, 'b')], 'ID,NAME', 0), ([(1, 'a'), (2, 'a'), (3, 'a')], 'NAME', 2),
        ([('a', 'b'), ('b', 'a')], 'NAME', 0),   # each takes the identity that the other has
    ])
    def test_their_identity_is_the_one_of_the_next_check(self, app, rows, key_fields, merged):
        query = make_query(email_recipients='ops@x.it')
        rows = [{'ID': ID, 'NAME': name} for ID, name in rows]
        check(query, *rows)
        query.key_fields = key_fields
        assert ErrorRecord.carry_open_errors(query) == merged   # when errors become the same one, the oldest stays
        db.session.commit()
        assert [error.get_error_data() for error in active_errors(query)] == rows[:len(rows) - merged]
        result, emails = check(query, *rows)
        assert (result['new_errors'], result['resolved_errors']) == (0, 0) and not emails.called

    def test_an_error_without_the_new_field_keeps_its_identity(self, app):
        """And no other error takes it."""
        query = make_query()
        check(query, {'ID': '1'}, {'ID': '2', 'CODE': '1'})
        query.key_fields = 'CODE'
        assert ErrorRecord.carry_open_errors(query) == 1
        db.session.commit()
        assert [(error.get_error_data(), error.error_hash) for error in active_errors(query)] == [
            ({'ID': '1'}, identity({'ID': '1'}, 'ID'))]

    def test_saved_in_the_form(self, app, client):
        connection = DatabaseConnection(name='Source', db_type='sqlite', database=':memory:')
        db.session.add(connection)
        query = make_query(db_connection=connection)
        check(query, {'ID': 1, 'NAME': 'a'}, {'ID': 2, 'NAME': 'a'})
        form = {'name': 'Orders', 'source_type': 'database', 'db_connection_id': '1', 'sql_query': 'SELECT 1',
                'check_interval_value': '15', 'check_interval_unit': 'minutes', 'reminder_interval_minutes': '60',
                'reminder_max_count': '5'}
        for key_fields, left in (('ID', 2), ('NAME', 1)):
            page = client.post('/queries/1/edit', data={**form, 'key_fields': key_fields}, follow_redirects=True)
            said = 'With the new key fields 1 open error is the same as an older one' in page.get_data(as_text=True)
            assert (said, len(active_errors(query))) == (left == 1, left)


def test_one_active_error_per_identity(app):
    """The database refuses a second one. A resolved error does not count, nor the same one in another query."""
    for query, resolved in ((make_query(), True), (make_query('Other'), False)):
        for _ in range(2):
            db.session.add(ErrorRecord(query_id=query.id, error_hash='h', error_data='{}',
                                       resolved_at=get_utc_now() if resolved else None))
        if resolved:
            db.session.commit()
    with pytest.raises(IntegrityError):
        db.session.commit()
