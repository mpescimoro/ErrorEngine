"""
Query and connection forms: what they refuse and what they keep. A form that cannot be saved comes
back as it was sent, passwords and tokens excepted, and says what to fix; nothing of it is saved.
"""
import re

import pytest

from models import db, MonitoredQuery, DatabaseConnection, NotificationChannel


@pytest.fixture
def source(app):
    connection = DatabaseConnection(name='ERP', db_type='sqlite', database=':memory:')
    db.session.add(connection)
    db.session.commit()
    return connection


def query_form(connection, **changes):
    """What the browser sends for a new query that can be saved, with these changes."""
    form = {'name': 'Orders', 'source_type': 'database', 'db_connection_id': str(connection.id),
            'sql_query': 'SELECT id AS ID FROM orders', 'key_fields': 'ID', 'is_active': 'on',
            'description': 'Typed description', 'check_interval_value': '15', 'check_interval_unit': 'minutes',
            'schedule_days': '1,2,3,4,5', 'reminder_interval_minutes': '60', 'reminder_max_count': '5',
            'email_recipients': 'ops@example.com'}
    form.update(changes)
    return form


class TestQueryForm:

    def test_a_form_without_problems_is_saved(self, client, source):
        assert client.post('/queries/new', data=query_form(source)).status_code == 302
        query = MonitoredQuery.query.one()
        assert (query.name, query.check_interval_minutes, query.schedule_days) == ('Orders', 15, '1,2,3,4,5')

    def test_what_the_page_accepts_the_server_accepts(self, client, source):
        # An apostrophe, a long domain, times with the seconds of some browsers
        form = query_form(source, email_recipients="o'brien@example.com, ops@mail.example.company",
                          schedule_start_time='08:30', schedule_end_time='17:00:00')
        assert client.post('/queries/new', data=form).status_code == 302
        query = MonitoredQuery.query.one()
        assert query.get_recipients_list() == ["o'brien@example.com", 'ops@mail.example.company']
        assert (str(query.schedule_start_time), str(query.schedule_end_time)) == ('08:30:00', '17:00:00')

    @pytest.mark.parametrize('changes, says', [
        ({'name': '  '}, 'Name: required'),
        ({'key_fields': ' , ,'}, 'Key fields: at least one column name'),
        ({'check_interval_value': '0'}, 'Interval: one that divides the day, as 5, 10, 15, 20, 30 or 45 minutes'),
        ({'check_interval_value': '25', 'check_interval_unit': 'hours'}, 'Interval: one that divides the day'),
        ({'check_interval_value': 'often'}, 'Interval: one that divides the day'),
        # 7 hours would leave 3 at the end of each day, 25 minutes 15
        ({'check_interval_value': '7', 'check_interval_unit': 'hours'}, 'Interval: one that divides the day'),
        ({'check_interval_value': '25'}, 'Interval: one that divides the day'),
        ({'schedule_days': '1,x'}, 'Days: numbers from 1 (Monday) to 7 (Sunday)'),
        ({'schedule_days': '0,8'}, 'Days: numbers from 1 (Monday) to 7 (Sunday)'),
        ({'reminder_interval_minutes': 'hourly'}, 'Reminders: whole numbers from 1'),
        ({'reminder_max_count': '0'}, 'Reminders: whole numbers from 1'),
        # Checked by the page too: here what a script, or a page that did not check, sends
        ({'email_recipients': 'ops@example.com; anna@example,com'},
         'Recipients: Invalid email format: ops@example.com; anna@example'),
        ({'email_recipients': 'not-an-address'}, 'Recipients: Invalid email format: not-an-address'),
        # smtplib cannot send to it, and the email would go to none of its recipients
        ({'email_recipients': 'ops@example.com, andrea.bianchì@example.com'},
         'Recipients: Invalid email format: andrea.bianchì@example.com'),
        ({'routing_default_recipients': 'nobody'}, 'Default recipients: Invalid email format: nobody'),
        ({'schedule_start_time': '8.30'}, 'From: hours and minutes, such as 08:30'),
        ({'schedule_end_time': '25:00'}, 'To: hours and minutes'),
        ({'schedule_reference_time': 'noon'}, 'First run at: hours and minutes'),
        # Every day would end before its first check
        ({'schedule_start_time': '08:00', 'schedule_end_time': '18:00', 'schedule_reference_time': '19:00'},
         'First run at: within the time window or before it, as after To the query would never run'),
        ({'schedule_end_time': '18:00', 'schedule_reference_time': '18:30'}, 'First run at: within the time window'),
        ({'routing_aggregation': 'whatever'}, 'routing_aggregation: not one of the choices of the form'),
        ({'routing_no_match_action': 'explode'}, 'routing_no_match_action: not one of the choices of the form'),
        ({'source_type': 'ftp'}, 'source_type: not one of the choices of the form'),
        ({'source_method': 'DELETE'}, 'source_method: not one of the choices of the form'),
    ])
    def test_what_cannot_be_saved_comes_back_as_typed(self, client, source, changes, says):
        response = client.post('/queries/new', data=query_form(source, **changes))
        html = response.get_data(as_text=True)
        assert response.status_code == 200 and says in html
        assert 'Typed description' in html and 'SELECT id AS ID FROM orders' in html and 'New query' in html
        assert MonitoredQuery.query.count() == 0

    def test_first_run_at_up_to_the_end_of_the_window(self, client, source):
        """At the end of the window one check a day; in a window past midnight, before it opens, the minutes."""
        for name, start, end, first in (('Once', '08:00', '18:00', '18:00'), ('Night', '22:00', '06:00', '12:00')):
            form = query_form(source, name=name, schedule_start_time=start, schedule_end_time=end,
                              schedule_reference_time=first)
            assert client.post('/queries/new', data=form).status_code == 302
        assert MonitoredQuery.query.count() == 2

    def test_an_edit_that_cannot_be_saved_changes_nothing(self, client, source):
        client.post('/queries/new', data=query_form(source))
        query_id = MonitoredQuery.query.one().id
        html = client.post(f'/queries/{query_id}/edit',
                           data=query_form(source, name='Renamed', key_fields=',')).get_data(as_text=True)
        assert 'Key fields: at least one column name' in html
        assert 'value="Renamed"' in html and 'Edit query' in html
        assert (MonitoredQuery.query.one().name, MonitoredQuery.query.one().key_fields) == ('Orders', 'ID')

    def test_a_name_already_used_is_said_so(self, client, source):
        client.post('/queries/new', data=query_form(source))
        client.post('/queries/new', data=query_form(source, name='Stock'))
        html = client.post('/queries/new', data=query_form(source)).get_data(as_text=True)
        assert 'Name: another query is already called Orders' in html
        stock = MonitoredQuery.query.filter_by(name='Stock').one()
        html = client.post(f'/queries/{stock.id}/edit', data=query_form(source)).get_data(as_text=True)
        assert 'Name: another query is already called Orders' in html
        assert sorted(q.name for q in MonitoredQuery.query.all()) == ['Orders', 'Stock']
        # Its own name is not a problem
        assert client.post(f'/queries/{stock.id}/edit', data=query_form(source, name='Stock')).status_code == 302

    def test_a_channel_ticked_stays_ticked(self, client, source):
        # The new query is not saved: the page is prepared without the channel trying to save it along
        channel = NotificationChannel(name='Teams IT', channel_type='teams', config='{}')
        db.session.add(channel)
        db.session.commit()
        html = client.post('/queries/new', data=query_form(source, key_fields=',',
                                                          notification_channels=str(channel.id))).get_data(as_text=True)
        assert 'Key fields: at least one column name' in html
        assert re.search(rf'value="{channel.id}"\s+checked', html)
        assert MonitoredQuery.query.count() == 0

    def test_http_settings_stay_when_the_headers_are_not_json(self, client):
        form = {'name': 'API', 'source_type': 'http', 'source_url': 'https://api.example.com/typed',
                'source_headers': '{not json', 'key_fields': 'ID', 'check_interval_value': '15',
                'check_interval_unit': 'minutes'}
        html = client.post('/queries/new', data=form).get_data(as_text=True)
        assert 'Headers must be a JSON object' in html
        assert 'https://api.example.com/typed' in html and '{not json</textarea>' in html

    def test_days_that_are_not_numbers_do_not_break_the_pages(self, client, source):
        # Saved before the form checked them
        query = MonitoredQuery(name='Old', sql_query='SELECT 1', key_fields='ID', schedule_days='1,x,9',
                               db_connection_id=source.id)
        db.session.add(query)
        db.session.commit()
        for url in ('/', '/queries', f'/queries/{query.id}/edit'):
            assert client.get(url).status_code == 200, url
        assert query.get_schedule_days_list() == [1]


class TestStatementsThatChangeData:
    """A query that can change data runs only on a connection that allows it, confirmed at each save."""

    def test_a_connection_that_does_not_allow_them_refuses_the_save(self, client, source):
        html = client.post('/queries/new', data=query_form(source, sql_query='DELETE FROM orders')).get_data(
            as_text=True)
        assert 'The query contains DELETE, which can change data, and the connection ERP does not allow it' in html
        assert 'name="confirm_write"' not in html and MonitoredQuery.query.count() == 0

    def test_where_allowed_each_save_needs_the_confirmation(self, client, source):
        source.allow_writes = True
        db.session.commit()
        sql = 'WITH gone AS (DELETE FROM orders RETURNING *) SELECT * FROM gone'
        html = client.post('/queries/new', data=query_form(source, sql_query=sql)).get_data(as_text=True)
        assert 'The query contains DELETE, which can change data: confirm it' in html
        assert 'name="confirm_write"' in html and MonitoredQuery.query.count() == 0
        assert client.post('/queries/new', data=query_form(source, sql_query=sql, confirm_write='on')).status_code == 302
        # Opened again, the confirmation is there from the start: unticked, the save is refused again
        query_id = MonitoredQuery.query.one().id
        assert 'name="confirm_write"' in client.get(f'/queries/{query_id}/edit').get_data(as_text=True)
        assert client.post(f'/queries/{query_id}/edit', data=query_form(source, sql_query=sql)).status_code == 200
        assert client.post(f'/queries/{query_id}/edit',
                           data=query_form(source, sql_query=sql, confirm_write='on')).status_code == 302

    def test_a_read_query_needs_nothing(self, client, source):
        page = client.post('/queries/new', data=query_form(source, sql_query="SELECT 'DELETE' AS ID FROM orders"))
        assert page.status_code == 302


class TestConnectionForm:

    @pytest.mark.parametrize('changes, says', [
        ({'name': ' '}, 'Name: required'),
        ({'port': 'abc'}, 'Port: a number from 1 to 65535, or empty for the usual one'),
        ({'port': '70000'}, 'Port: a number from 1 to 65535'),
        ({'db_type': 'nosuchdb'}, 'Type: one of those in the list'),
    ])
    def test_what_cannot_be_saved_comes_back_as_typed(self, client, changes, says):
        form = {'name': 'ERP', 'db_type': 'sqlite', 'database': '/data/typed.db', 'username': 'reader',
                'password': 'typed-password', **changes}
        response = client.post('/connections/new', data=form)
        html = response.get_data(as_text=True)
        assert response.status_code == 200 and says in html
        assert '/data/typed.db' in html and 'value="reader"' in html and 'New connection' in html
        assert 'typed-password' not in html and DatabaseConnection.query.count() == 0

    def test_an_edit_that_cannot_be_saved_changes_nothing(self, client, source):
        html = client.post(f'/connections/{source.id}/edit',
                           data={'name': 'Renamed', 'db_type': 'sqlite', 'database': ':memory:',
                                 'port': 'x'}).get_data(as_text=True)
        assert 'Port: a number' in html and 'value="Renamed"' in html and 'Edit connection' in html
        assert DatabaseConnection.query.one().name == 'ERP'

    def test_statements_that_change_data_are_off_unless_allowed(self, client):
        client.post('/connections/new', data={'name': 'Reads', 'db_type': 'sqlite', 'database': ':memory:'})
        client.post('/connections/new', data={'name': 'Writes', 'db_type': 'sqlite', 'database': ':memory:',
                                              'allow_writes': 'on'})
        saved = DatabaseConnection.query.order_by(DatabaseConnection.name).all()
        assert [(c.name, c.allow_writes) for c in saved] == [('Reads', False), ('Writes', True)]
        writes = saved[1]
        assert 'name="allow_writes"' in client.get(f'/connections/{writes.id}/edit').get_data(as_text=True)
        client.post(f'/connections/{writes.id}/edit', data={'name': 'Writes', 'db_type': 'sqlite',
                                                           'database': ':memory:'})
        assert db.session.get(DatabaseConnection, writes.id).allow_writes is False


class TestChannelForm:

    @pytest.mark.parametrize('changes, says', [
        ({'name': ' '}, 'Name: required'),
        ({'webhook_headers': '{not json'}, 'Headers must be a JSON object'),
        ({'webhook_headers': '["Accept"]'}, 'Headers must be a JSON object'),
        ({'webhook_url': 'hooks.example.com/typed-secret'}, 'URL: an address that starts with http:// or https://'),
    ])
    def test_what_cannot_be_saved_comes_back_as_typed(self, client, changes, says):
        form = {'name': 'Ops hook', 'channel_type': 'webhook', 'webhook_url': 'https://hooks.example.com/typed-secret',
                'webhook_method': 'PUT', 'webhook_headers': '{"Accept": "text/plain"}', **changes}
        response = client.post('/channels/new', data=form)
        html = response.get_data(as_text=True)
        assert response.status_code == 200 and says in html and 'New channel' in html
        assert 'typed-secret' not in html and NotificationChannel.query.count() == 0
        if changes.get('name') is None:
            assert 'value="Ops hook"' in html
        typed = changes.get('webhook_headers', '{"Accept": "text/plain"}')
        assert typed in html or typed.replace('"', '&#34;') in html

    def test_telegram_and_teams_need_their_addresses(self, client):
        html = client.post('/channels/new', data={'name': 'Bot', 'channel_type': 'telegram',
                                                  'telegram_chat_id': '-1001'}).get_data(as_text=True)
        assert 'Telegram: bot token and chat ID are both required' in html and 'value="-1001"' in html
        html = client.post('/channels/new', data={'name': 'Teams', 'channel_type': 'teams'}).get_data(as_text=True)
        assert 'Teams: the webhook URL, which starts with https://' in html
        html = client.post('/channels/new', data={'name': 'Slack', 'channel_type': 'slack',
                                                  'slack_webhook_url': 'hooks.slack.com/x'}).get_data(as_text=True)
        assert 'Slack: the webhook URL, which starts with https://' in html
        assert NotificationChannel.query.count() == 0

    def test_an_edit_that_cannot_be_saved_changes_nothing(self, client):
        channel = NotificationChannel(name='Teams IT', channel_type='teams')
        channel.set_config({'webhook_url': 'https://teams.example.com/saved'})
        db.session.add(channel)
        db.session.commit()
        for changes in ({'name': 'Renamed', 'channel_type': 'teams', 'teams_webhook_url': 'nope'},
                        {'name': 'Renamed', 'channel_type': 'carrier pigeon'}):
            response = client.post(f'/channels/{channel.id}/edit', data=changes)
            html = response.get_data(as_text=True)
            assert response.status_code == 200 and 'value="Renamed"' in html and 'Edit channel' in html
        assert 'Type: one of those in the list' in html
        saved = db.session.get(NotificationChannel, channel.id)
        assert (saved.name, saved.get_config()) == ('Teams IT', {'webhook_url': 'https://teams.example.com/saved'})
