"""
The states of an error. Ignored: it is out of the errors list and of the counts, in a list of its own, and nothing is
sent for it. Assigned: it has the name of the person working on it. An error that resolves and comes back is a normal
error again.
"""
import re
from datetime import timedelta

import pytest

from errorengine.models import db
from errorengine.notifications.email_service import SentEmail
from errorengine.scheduler import queries_with_due_retries
from errorengine.utils import get_utc_now
from tests.helpers import active_errors, check, make_query

ROWS = [{'ID': 'open-1'}, {'ID': 'mine-2'}, {'ID': 'noise-3'}]


@pytest.fixture
def query(app):
    query = make_query(email_recipients='ops@example.com')
    check(query, *ROWS)
    return query


def set_state(client, error, state, assigned_to=None):
    return client.post(f'/api/errors/{error.id}/state', json={'state': state, 'assigned_to': assigned_to})


def test_ignored_and_assigned_in_the_api_and_in_the_pages(query, client):
    opened, mine, noise = active_errors(query)
    assert set_state(client, noise, 'ignored').get_json()['state'] == 'ignored'
    answer = set_state(client, mine, 'assigned', '  Mario <Rossi> ').get_json()
    assert (answer['state'], answer['assigned_to']) == ('assigned', 'Mario <Rossi>')
    for state, shown in (('', [mine, opened]), ('?state=ignored', [noise]), ('?state=assigned', [mine])):
        assert sorted(e['id'] for e in client.get(f'/api/errors{state}').get_json()) == sorted(e.id for e in shown)
        page = client.get(f'/errors{state}').get_data(as_text=True)
        assert [row['ID'] for row in ROWS if row['ID'] in page] == [e.get_error_data()['ID'] for e in sorted(
            shown, key=lambda error: error.id)], state
        assert 'Active (2)' in page and 'Ignored (1)' in page and 'Assigned (1)' in page
        assert ('Assigned to Mario &lt;Rossi&gt;' in page) is (mine in shown)
    assert client.get('/api/errors/summary').get_json()['active'] == 2
    detail = client.get(f'/queries/{query.id}').get_data(as_text=True)
    assert 'open-1' in detail and 'noise-3' not in detail and 'state=ignored' in detail
    assert re.search(r'id="navErrorCount">\s*2\s*<', detail)
    # An open error again, without a name
    answer = set_state(client, mine, None).get_json()
    assert (answer['state'], answer['assigned_to']) == (None, None)


@pytest.mark.parametrize('state, assigned_to, says', [
    ('closed', None, 'state: ignored, assigned or null'), ('assigned', '   ', 'assigned_to'),
    ('assigned', 'x' * 101, 'assigned_to'), ('assigned', 5, 'assigned_to')])
def test_refused(query, client, state, assigned_to, says):
    answer = set_state(client, active_errors(query)[0], state, assigned_to)
    assert answer.status_code == 400 and says in answer.get_json()['message']


def test_a_resolved_error_keeps_its_state_and_back_it_is_a_normal_one(query, client):
    error = active_errors(query)[0]
    set_state(client, error, 'ignored')
    check(query)
    answer = set_state(client, error, None)
    assert answer.status_code == 400 and 'resolved' in answer.get_json()['message']
    _, emails = check(query, ROWS[0])
    assert emails.called and active_errors(query)[0].state is None


def test_an_ignored_error_is_not_delivered(app, client):
    query = make_query(email_recipients='ops@example.com')
    check(query, ROWS[0], sent=SentEmail(False, 'down', unavailable=True))
    error = active_errors(query)[0]
    error.state, error.notify_retry_at = 'ignored', get_utc_now() - timedelta(minutes=1)
    db.session.commit()
    assert queries_with_due_retries() == [] and not check(query, ROWS[0])[1].called
    page = client.get('/errors?state=ignored&delivery=failed').get_data(as_text=True)   # its list has no such filter
    assert 'Not sent: ignored' in page and 'Delivery pending' not in page
    error.state = None
    db.session.commit()
    assert queries_with_due_retries() == [query.id] and check(query, ROWS[0])[1].called


def test_the_filter_on_the_notifications(query, client):
    _, waits, lost = active_errors(query)
    waits.notify_pending, lost.undeliverable = True, '{}'
    db.session.commit()
    for delivery, shown in (('pending', ['mine-2']), ('failed', ['noise-3']), ('x', ['open-1', 'mine-2', 'noise-3'])):
        page = client.get(f'/errors?delivery={delivery}').get_data(as_text=True)
        assert [row['ID'] for row in ROWS if row['ID'] in page] == shown
        assert 'Delivery pending (1)' in page and 'Not delivered (1)' in page
