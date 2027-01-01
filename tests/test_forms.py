"""
The forms of queries, connections and channels. Every field comes back as it was sent. A form that cannot be saved comes
back as typed, except for the secrets, says what to correct and changes nothing.
"""
import re

import pytest
from markupsafe import escape

from errorengine.models import db, DatabaseConnection, MonitoredQuery, NotificationChannel, RoutingRule
from errorengine.sources import db_drivers
from tests.helpers import Form, make_channel, make_connection, make_query

MODELS = {'queries': MonitoredQuery, 'connections': DatabaseConnection, 'channels': NotificationChannel}
# What the browser sends for a new one that can be saved
FORMS = {
    'queries': {'name': 'Orders', 'source_type': 'database', 'db_connection_id': '1', 'sql_query': 'SELECT 1 AS ID',
                'key_fields': 'ID', 'is_active': 'on', 'description': 'Typed', 'check_interval_value': '15',
                'check_interval_unit': 'minutes', 'schedule_days': '1,2,3', 'reminder_interval_minutes': '60',
                'reminder_max_count': '5', 'email_recipients': 'ops@example.com'},
    'connections': {'name': 'ERP', 'db_type': 'postgres', 'host': 'typed.example.com', 'port': '5433',
                    'database': 'stock', 'username': 'reader', 'password': 'typed-secret', 'is_active': 'on',
                    'allow_writes': 'on'},
    'channels': {'name': 'Hook', 'channel_type': 'webhook', 'webhook_url': 'https://hooks.example.com/typed-secret',
                 'webhook_method': 'PUT', 'webhook_headers': '{"Accept": "text/plain"}', 'is_active': 'on'},
}


@pytest.fixture(autouse=True)
def source(app):
    """The connection of the queries."""
    return make_connection('Source')


def saved(page) -> list:
    """What is saved of this kind, apart from the connection of the queries."""
    db.session.expire_all()
    return [item for item in MODELS[page].query.order_by(MODELS[page].id) if item.name != 'Source']


def send(client, page, **changes):
    """Sends the form of a new one with these changes; returns the page that follows."""
    return client.post(f'/{page}/new', data={**FORMS[page], **changes}, follow_redirects=True).get_data(as_text=True)


def save_again(client, page, item, **changes):
    """Sends the edit form as the browser shows it, with these changes; returns the page that follows."""
    values = Form(client.get(f'/{page}/{item.id}/edit').get_data(as_text=True)).values
    values.update({name: value if isinstance(value, list) else [value] for name, value in changes.items()})
    return client.post(f'/{page}/{item.id}/edit', data=values, follow_redirects=True).get_data(as_text=True)


@pytest.mark.parametrize('page, changes, says', [
    ('queries', {'name': ' '}, 'Name: required'),
    ('queries', {'name': 'Taken'}, 'another query is already called Taken'),
    ('queries', {'key_fields': ' , '}, 'Key fields: at least one column name'),
    ('queries', {'db_connection_id': ''}, 'Database connection: choose one'),
    ('queries', {'sql_query': ' \n'}, 'SQL query: required'),
    ('queries', {'sql_query': 'DELETE FROM t'}, 'DELETE, and the connection Source only allows queries that read'),
    # 7 hours would leave 3 at the end of each day
    ('queries', {'check_interval_value': '7', 'check_interval_unit': 'hours'}, 'Interval: it must divide the day'),
    ('queries', {'check_interval_value': 'often'}, 'Interval: it must divide the day'),
    ('queries', {'check_interval_value': '0'}, 'Interval: it must divide the day'),
    ('queries', {'schedule_days': '0,x'}, 'Days: numbers from 1 (Monday) to 7 (Sunday)'),
    ('queries', {'schedule_start_time': '8.30'}, 'From: hours and minutes, such as 08:30'),
    # Every day would end before its first check
    ('queries', {'schedule_end_time': '18:00', 'schedule_reference_time': '18:30'}, 'First run at: before the end of'),
    ('queries', {'resolve_after_checks': '101'}, 'Resolved after: a whole number of checks, from 1 to 100'),
    ('queries', {'reminder_interval_minutes': 'hourly'}, 'Reminders: the interval and the maximum are whole numbers'),
    ('queries', {'reminder_max_count': '0'}, 'Reminders: the interval and the maximum are whole numbers'),
    # smtplib cannot send to it, and the email would go to none of its recipients
    ('queries', {'email_recipients': 'ops@example.com, andrea.bianchì@example.com'}, 'email format: andrea.bianchì'),
    ('queries', {'routing_section': 'on', 'routing_default_recipients': 'nobody'}, 'Default recipients: Invalid email'),
    ('queries', {'source_type': 'http', 'source_url': 'api.example.com/typed'}, 'URL: an address that starts with'),
    ('queries', {'source_type': 'http', 'source_url': 'https://ops:pw@api.example.com/'}, 'URL: leave out user name'),
    ('queries', {'source_type': 'http', 'source_url': 'https://x.it', 'source_headers': '{not json'}, 'must be a JSON'),
    ('connections', {'name': ' '}, 'Name: required'),
    ('connections', {'port': '70000'}, 'Port: a number from 1 to 65535'),
    ('connections', {'db_type': 'nosuchdb'}, 'Type: one of those in the list'),
    ('channels', {'name': ' '}, 'Name: required'),
    ('channels', {'channel_type': 'pigeon'}, 'Type: one of those in the list'),
    ('channels', {'webhook_url': 'hooks.example.com/typed-secret'}, 'URL: an address that starts with http://'),
    ('channels', {'webhook_headers': '{"X-Version": 2}'}, 'Header X-Version: put its value between quotes'),
    ('channels', {'channel_type': 'telegram', 'telegram_chat_id': '-1001'}, 'Telegram: bot token and chat ID are both'),
    ('channels', {'channel_type': 'teams', 'teams_webhook_url': 'nope'}, 'Teams: the webhook URL, which starts with'),
])
def test_what_cannot_be_saved_comes_back_as_typed(client, page, changes, says):
    send(client, page, name='Taken')
    send(client, page)
    before = [(item.name, item.is_active) for item in saved(page)]
    for url in (f'/{page}/new', f'/{page}/{saved(page)[1].id}/edit'):
        answer = client.post(url, data={**FORMS[page], 'name': 'Typed name', **changes, 'is_active': ''})
        html = answer.get_data(as_text=True)
        assert answer.status_code == 200 and says in html and 'typed-secret' not in html
        assert f'value="{changes.get("name", "Typed name").strip()}"' in html
        assert {'queries': 'Typed</textarea>', 'connections': 'typed.example.com', 'channels': escape(
            {**FORMS[page], **changes}.get('webhook_headers'))}[page] in html
        assert f'<title>{"Edit" if url.endswith("edit") else "New"} ' in html
        assert [(item.name, item.is_active) for item in saved(page)] == before


def test_a_query_comes_back_as_it_was_sent(client):
    """Every field, when the query is created and when its form is saved again as the browser shows it."""
    teams, slack = make_channel('Teams IT', 'teams'), make_channel('Slack ops', 'slack')
    send(client, 'queries', name='Stock', resolve_after_checks='100', email_subject='[Stock] {query_name} {custmer}',
         email_recipients="o'brien@example.com, ops@mail.example.company", email_template='<p>{rows}</p>',
         check_interval_value='2', check_interval_unit='hours', schedule_start_time='08:00',
         schedule_end_time='18:00:00', schedule_reference_time='18:00', reminder_enabled='on',
         reminder_interval_minutes='1', reminder_max_count='1',
         routing_section='on', routing_enabled='on', routing_default_recipients='c@example.com',
         routing_aggregation='per_error', routing_no_match_action='skip', tags='stock,daily',
         notification_channels=[teams.id, slack.id], routing_default_channels=[slack.id, '99'])
    query, = saved('queries')

    def fields():
        db.session.expire_all()
        return {column.name: getattr(query, column.name) for column in MonitoredQuery.__table__.columns}
    sent = fields()
    assert {name: str(sent[name]) for name in (
        'name', 'description', 'source_type', 'sql_query', 'key_fields', 'resolve_after_checks', 'email_subject',
        'email_recipients', 'email_template', 'check_interval_minutes', 'schedule_start_time', 'schedule_end_time',
        'schedule_reference_time', 'schedule_days', 'reminder_enabled', 'reminder_interval_minutes',
        'reminder_max_count', 'routing_enabled', 'routing_default_recipients', 'routing_default_channel_ids',
        'routing_aggregation', 'routing_no_match_action', 'tags', 'is_active', 'db_connection_id')} == {
            'name': 'Stock', 'description': 'Typed', 'source_type': 'database', 'sql_query': 'SELECT 1 AS ID',
            'key_fields': 'ID', 'resolve_after_checks': '100', 'email_subject': '[Stock] {query_name} {custmer}',
            'email_recipients': "o'brien@example.com, ops@mail.example.company", 'email_template': '<p>{rows}</p>',
            'check_interval_minutes': '120', 'schedule_start_time': '08:00:00', 'schedule_end_time': '18:00:00',
            'schedule_reference_time': '18:00:00', 'schedule_days': '1,2,3', 'reminder_enabled': 'True',
            'reminder_interval_minutes': '1', 'reminder_max_count': '1', 'routing_enabled': 'True',
            'routing_default_recipients': 'c@example.com', 'routing_default_channel_ids': f'{slack.id}',
            'routing_aggregation': 'per_error', 'routing_no_match_action': 'skip', 'tags': 'stock,daily',
            'is_active': 'True', 'db_connection_id': '1'}
    page = save_again(client, 'queries', query)
    assert 'Query updated!' in page and '{custmer}: only' in page and fields() == sent
    assert {channel.name for channel in query.notification_channels} == {'Teams IT', 'Slack ops'}
    # A channel removed from the query is no longer a default one. A browser sends nothing for an empty box
    save_again(client, 'queries', query, notification_channels=[teams.id], is_active=[], reminder_enabled=[],
               routing_enabled=[])
    db.session.expire_all()
    assert (query.is_active, query.reminder_enabled, query.routing_enabled, query.get_default_channel_ids()) == (
        False, False, False, [])


def test_empty_fields_stay_empty(client, source):
    """They do not become the text None."""
    query = make_query(db_connection_id=source.id)
    save_again(client, 'queries', query)
    db.session.expire_all()
    assert not any((query.description, query.email_template, query.tags, query.routing_default_recipients))
    assert query.schedule_days == '1,2,3,4,5,6,7'   # no day saved means every day: the form shows them all
    for typed, port in (('5433', 5433), ('', None)):   # another server: no password is saved, and none is asked for
        assert 'Connection updated!' in save_again(client, 'connections', source, port=typed)
        db.session.expire_all()
        assert (source.host, source.username, source.port) == ('', '', port)
        assert 'saved: leave empty' not in client.get(f'/connections/{source.id}/edit').get_data(as_text=True)


def test_what_is_disabled_stays_with_its_query(client):
    """The other queries are not offered it."""
    connection, channel = make_connection('AS400 prod'), make_channel('Teams IT', 'teams')
    connection.is_active = channel.is_active = False
    query = make_query(db_connection_id=connection.id, channels=[channel])
    html = client.get(f'/queries/{query.id}/edit').get_data(as_text=True)
    assert 'AS400 prod (SQLite, disabled)' in html and 'Teams IT (disabled)' in html
    new = client.get('/queries/new').get_data(as_text=True)
    assert 'AS400 prod' not in new and 'Teams IT' not in new
    save_again(client, 'queries', query)
    db.session.expire_all()
    assert query.db_connection_id == connection.id and query.notification_channels == [channel]


def test_an_http_source(client, source):
    """The password is encrypted and never shown; the user name and the names of the headers are."""
    query = make_query('API', db_connection_id=source.id)
    save_again(client, 'queries', query, source_type='http', source_url='HTTPS://api.example.com/?to=ops@example.com',
               source_auth_type='basic', source_auth_username=' ops ', source_auth_token=' pass word ',
               source_headers='{"X-Site": " Roma "}', source_response_path='data.items')
    for again in ({}, {'name': 'API 2'}):   # saved again as shown, it stays
        db.session.expire_all()
        assert query.db_connection_id is None and 'pass word' not in query.source_config
        assert query.get_source_config() == {
            'url': 'HTTPS://api.example.com/?to=ops@example.com', 'method': 'GET', 'auth_type': 'basic',
            'auth_username': 'ops', 'auth_token': 'pass word', 'api_key_name': '', 'api_key_in': '',
            'headers': {'X-Site': 'Roma'}, 'response_path': 'data.items'}
        html = client.get(f'/queries/{query.id}/edit').get_data(as_text=True)
        assert 'value="ops"' in html and 'X-Site' in html and 'pass word' not in html and 'Roma' not in html
        save_again(client, 'queries', query, **again)
    save_again(client, 'queries', query, source_auth_type='')
    db.session.expire_all()
    assert query.get_source_config()['auth_token'] == ''


def test_a_statement_that_changes_data_is_confirmed_at_each_save(client, source):
    source.allow_writes = True
    db.session.commit()
    sql = 'WITH gone AS (DELETE FROM orders RETURNING *) SELECT * FROM gone'
    html = send(client, 'queries', sql_query=sql)
    assert 'contains DELETE, which can change data: confirm it' in html and 'name="confirm_write"' in html
    assert saved('queries') == []
    send(client, 'queries', sql_query=sql, confirm_write='on')
    query, = saved('queries')
    assert 'name="confirm_write"' in client.get(f'/queries/{query.id}/edit').get_data(as_text=True)
    assert 'confirm it' in save_again(client, 'queries', query)
    assert 'Query updated!' in save_again(client, 'queries', query, confirm_write='on')


@pytest.mark.parametrize('page', ['connections', 'channels'])
def test_a_connection_and_a_channel_come_back_as_sent(client, page):
    """Except for the spaces around what was pasted."""
    assert 'created!' in send(client, page, host=' typed.example.com ')
    item, = saved(page)
    for active in (True, False):
        if page == 'connections':
            assert (item.name, item.db_type, item.host, item.port, item.database, item.username, item.password) == (
                'ERP', 'postgres', 'typed.example.com', 5433, 'stock', 'reader', 'typed-secret')
        else:
            assert (item.name, item.channel_type) == ('Hook', 'webhook') and item.get_config() == {
                'url': 'https://hooks.example.com/typed-secret', 'method': 'PUT', 'headers': {'Accept': 'text/plain'}}
        assert (item.is_active, getattr(item, 'allow_writes', active)) == (active, active)
        assert 'typed-secret' not in client.get(f'/{page}/{item.id}/edit').get_data(as_text=True)
        assert 'updated!' in save_again(client, page, item, is_active=[], allow_writes=[])
        db.session.expire_all()


def test_a_connection_keeps_its_type_without_its_driver(client, monkeypatch):
    """If its type were not offered, the first one in the list would take its place at the next save."""
    monkeypatch.setattr(db_drivers.ALL_DRIVERS['postgres'], 'library', 'not_installed_here')
    monkeypatch.delitem(db_drivers.DRIVERS, 'postgres', raising=False)
    send(client, 'connections')
    connection, = saved('connections')
    save_again(client, 'connections', connection, name='Renamed')
    assert [(item.name, item.db_type) for item in saved('connections')] == [('Renamed', 'postgres')]


def test_deleting(client, source):
    """
    What is in use stays. A deleted channel leaves the rules too: a later channel with the same id would be in them.
    """
    def delete(url):
        return client.post(f'/{url}/delete', follow_redirects=True).get_data(as_text=True)
    teams, hook = make_channel('Teams IT', 'teams'), make_channel('Hook')
    query = make_query(db_connection_id=source.id, channels=[teams, hook],
                       routing_default_channel_ids=f'{hook.id},{teams.id}',
                       rules=[('a@x.it', [('ID', '1')], {'channel_ids': f'{teams.id},{hook.id}'})])
    assert 'Cannot delete: the connection is used by 1 query.' in delete(f'connections/{source.id}')
    assert 'Cannot delete: the channel is used by 1 query.' in delete(f'channels/{hook.id}')
    query.notification_channels = [teams]
    db.session.commit()
    delete(f'channels/{hook.id}')
    db.session.expire_all()
    assert RoutingRule.query.one().get_channel_ids() == query.get_default_channel_ids() == [teams.id]
    assert 'Query &#34;Orders&#34; deleted.' in delete(f'queries/{query.id}')
    assert 'deleted.' in delete(f'connections/{source.id}') and 'deleted.' in delete(f'channels/{teams.id}')
    assert saved('queries') == saved('channels') == [] and DatabaseConnection.query.count() == 0


def test_a_new_query_keeps_what_was_ticked(client):
    """It is not saved but shown again, and its channels must not save it along with them."""
    channel = make_channel('Teams IT', 'teams')
    html = send(client, 'queries', key_fields=',', notification_channels=channel.id)
    assert re.search(rf'value="{channel.id}"\s+checked', html) and saved('queries') == []
