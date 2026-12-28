"""
Models: the data of an error, reminders, key fields.
"""
from datetime import timedelta

import pytest

from errorengine.models import MonitoredQuery, ErrorRecord
from errorengine.utils import get_utc_now


def test_the_data_of_an_error_come_back_as_saved():
    error = ErrorRecord(error_hash='h')
    assert error.get_error_data() == {}
    data = {'ID': '001', 'NUM': 42, 'NAME': 'Pescimoro à è ì ò ù', 'DESC': '日本語'}
    error.set_error_data(data)
    assert error.get_error_data() == data


@pytest.mark.parametrize('changes, due', [
    ({}, True),
    ({'sent_minutes_ago': 10}, False),        # the interval is not over
    # Checked every hour, a reminder an hour: the wait between two checks comes out a few seconds shorter
    ({'sent_minutes_ago': 55.1, 'check_interval': 60}, True),
    ({'sent_minutes_ago': 54.9, 'check_interval': 60}, False),
    ({'sent_minutes_ago': 59.4, 'check_interval': 1}, False),   # half an interval at most: the next one comes in time
    ({'sent_minutes_ago': 59.6, 'check_interval': 1}, True),
    ({'reminder_enabled': False}, False),
    ({'email_sent': False}, False),           # the first notification has not gone out
    ({'resolved': True}, False),
    ({'reminder_count': 5}, False),           # the limit is reached
])
def test_a_reminder_is_due(changes, due):
    query = MonitoredQuery(reminder_enabled=changes.get('reminder_enabled', True), reminder_interval_minutes=60,
                           reminder_max_count=5, check_interval_minutes=changes.get('check_interval', 15))
    error = ErrorRecord(email_sent=changes.get('email_sent', True),
                        email_sent_at=get_utc_now() - timedelta(minutes=changes.get('sent_minutes_ago', 120)),
                        reminder_count=changes.get('reminder_count', 0),
                        resolved_at=get_utc_now() if changes.get('resolved') else None)
    assert error.needs_reminder(query) is due


def test_key_fields_without_spaces_and_empty_names():
    assert MonitoredQuery(key_fields='  ID  , CODE,STATUS ,').get_key_fields_list() == ['ID', 'CODE', 'STATUS']
