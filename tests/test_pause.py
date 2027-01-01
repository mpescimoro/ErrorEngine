"""
The pause of the notifications, for planned work. The checks go on but nothing is sent: no errors found, no reminders,
no alerts about the sources. When it ends, what is still open goes out, but not what was sent before it.
"""
from datetime import timedelta

import pytest

from errorengine.models import db, ErrorRecord, NotificationPause
from errorengine.monitor_service import monitor_service
from errorengine.notifications.email_service import SentEmail
from errorengine.notifications.notification_pause import paused_until, pause_notifications
from errorengine.scheduler import queries_with_due_retries
from errorengine.utils import get_utc_now
from tests import edges
from tests.helpers import active_errors, check, make_query

ONE, TWO = {'ID': '1'}, {'ID': '2'}


@pytest.fixture
def query(app):
    return make_query(email_recipients='ops@example.com', reminder_enabled=True, reminder_interval_minutes=60)


def time_passes(minutes):
    """As if minutes had passed: the times of the pause, and of what waits for it, move back by as much."""
    shift = timedelta(minutes=minutes)
    pause = db.session.get(NotificationPause, 1)
    pause.until -= shift
    for error in ErrorRecord.query.filter(ErrorRecord.notify_retry_at.isnot(None)):
        error.notify_retry_at, error.held_until = error.notify_retry_at - shift, error.held_until - shift
    db.session.commit()


def deliver(query):
    with edges.emails(return_value=SentEmail(True)) as emails:
        monitor_service.deliver_pending(query)
    return [error for call in emails.call_args_list for error in call.kwargs['errors']]


def test_the_api(app, client):
    pause = '/api/notifications/pause'
    assert client.get(pause).get_json() == {'paused': False, 'until': None}
    for minutes in (60, 4320, 30):   # again, while already paused: a new end, from now
        answer = client.post(pause, json={'minutes': minutes}).get_json()
        assert answer['paused'] and answer['until'].endswith('Z')
        assert timedelta(0) <= timedelta(minutes=minutes) - (paused_until() - get_utc_now()) < timedelta(minutes=1)
    assert client.get('/api/health').get_json()['notifications_paused_until'] == answer['until']
    assert all('Notifications paused until' in client.get(page).get_data(as_text=True) for page in ('/', '/logs'))
    assert client.delete(pause).get_json() == {'paused': False, 'until': None} and paused_until() is None
    for refused in ({}, {'minutes': 0}, {'minutes': 4321}, {'minutes': '60'}, {'minutes': True}, {'minutes': 1.5}, []):
        answer = client.post(pause, json=refused)
        assert answer.status_code == 400 and 'a whole number from 1 to 4320' in answer.get_json()['message'], refused
    assert paused_until() is None


def test_what_is_found_is_held_and_goes_out_once_if_still_open(query, client):
    check(query, ONE)                           # notified before the pause
    pause_notifications(60)
    result, emails = check(query, ONE, TWO, {'ID': 'gone'})
    assert result['new_errors'] == 2 and result['error_message'] is None and not emails.called
    assert not check(query, ONE, TWO)[1].called and queries_with_due_retries() == []
    assert 'Not sent: notifications paused' in client.get('/errors').get_data(as_text=True)
    pause_notifications(240)                    # the work takes longer
    time_passes(61)
    assert queries_with_due_retries() == []
    pause_notifications(10)                     # or ends sooner
    time_passes(11)
    assert queries_with_due_retries() == [query.id] and deliver(query) == [TWO]
    held = active_errors(query)[1]
    assert (held.notify_pending, held.held_until, held.notify_attempts, held.email_sent) == (False, None, 0, True)


def test_ended_now_it_sends_at_the_next_round(query, client):
    pause_notifications(240)
    check(query, ONE)
    client.delete('/api/notifications/pause')
    assert queries_with_due_retries() == [query.id] and deliver(query) == [ONE]


def test_the_reminders_go_at_the_first_check_after_it(query):
    check(query, ONE)
    active_errors(query)[0].email_sent_at = get_utc_now() - timedelta(hours=2)
    pause_notifications(60)
    assert not check(query, ONE)[1].called
    time_passes(61)
    assert check(query, ONE)[0]['reminders_sent'] == 1


def test_the_alerts_about_a_source(app, query):
    """
    If it still fails after the pause, the alert goes out then. If it recovered during it, the alert that it works goes
    out after it.
    """
    app.config['MONITOR_FAILURE_THRESHOLD'] = 1
    with edges.system_emails(return_value=True) as alert:
        pause_notifications(60)
        check(query, RuntimeError('ORA-12541'))
        assert not alert.called and query.failure_alerted_at is None
        time_passes(61)
        check(query, RuntimeError('ORA-12541'))
        assert alert.call_count == 1 and 'failing' in alert.call_args.args[1]
        pause_notifications(60)
        check(query)
        check(query)
        assert alert.call_count == 1 and query.consecutive_failures == 0   # working, in the pages too
        time_passes(61)
        check(query)
        check(query)
    assert alert.call_count == 2 and 'recovered' in alert.call_args.args[1]
    assert alert.call_args.args[3] == ['The check works again.']
