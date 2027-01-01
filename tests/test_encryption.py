"""
The passwords and tokens saved in the database. Every text of the settings is encrypted with ERRORENGINE_ENCRYPTION_KEY,
except the fields that the forms show. When the key changes they are encrypted again, and the file is rebuilt without
the old ones. They are never sent back to the browser, and are kept only for the server they were typed for.
"""
import json
import os
import re
from pathlib import Path
from unittest.mock import patch

import pytest
from cryptography.fernet import Fernet
from sqlalchemy import event, text
from sqlalchemy.engine import Connection
from sqlalchemy.exc import OperationalError

from errorengine import config
from errorengine.app import create_app
from errorengine.encryption import UnreadableSecret, encrypt_saved_secrets, read_keys
from errorengine.models import db, DatabaseConnection, MonitoredQuery, NotificationChannel
from errorengine.notifications.notification_service import notification_service
from errorengine.sources import data_sources

SECRETS = ('db-password-1', 'api-token-2', 'header-secret-3', 'https://hooks.example.com/secret-4', 'hook-header-5',
           '123456:telegram-token-6', 'https://teams.example.com/secret-7', 'https://slack.example.com/secret-8')
HINT = '(saved: leave empty to keep it)'


def save_everything():
    """Saves a secret in every place where there can be one, through the models."""
    connection = DatabaseConnection(name='ERP', db_type='sqlite', database=':memory:', password=SECRETS[0])
    query = MonitoredQuery(name='API', source_type='http', key_fields='ID')
    query.set_source_config({'url': 'https://api.example.com/errors', 'auth_type': 'bearer', 'auth_token': SECRETS[1],
                             'headers': {'X-Key': SECRETS[2], 'Accept': 'text/csv'}})
    channels = []
    for kind, settings in (('webhook', {'url': SECRETS[3], 'method': 'PUT', 'headers': {'Authorization': SECRETS[4]}}),
                           ('telegram', {'bot_token': SECRETS[5], 'chat_id': '-1001'}),
                           ('teams', {'webhook_url': SECRETS[6]}), ('slack', {'webhook_url': SECRETS[7]})):
        channels.append(NotificationChannel(name=kind, channel_type=kind))
        channels[-1].set_config(settings)
    db.session.add_all([connection, query, *channels])
    db.session.commit()
    return connection, query, *channels


def raw_database() -> str:
    """Everything saved in the three tables, as the database holds it."""
    with db.engine.connect() as connection:
        rows = [connection.execute(text(f'SELECT {column} FROM {table}')).scalars().all()
                for table, column in (('database_connections', 'password'), ('monitored_queries', 'source_config'),
                                      ('notification_channels', 'config'))]
    return json.dumps(rows)


def use_keys(app, *keys):
    app.config['ENCRYPTION_KEY'] = ','.join(keys)
    app.extensions['encryption'] = read_keys(app.config['ENCRYPTION_KEY'])
    db.session.expire_all()


def new_key() -> str:
    return Fernet.generate_key().decode()


@pytest.mark.parametrize('key, says', [('', 'is missing'), ('not-a-key', 'is not a valid key')])
def test_without_a_valid_key_errorengine_does_not_start(monkeypatch, caplog, key, says):
    monkeypatch.setattr(config.TestingConfig, 'ENCRYPTION_KEY', key)
    with pytest.raises(SystemExit):
        create_app('testing')
    assert f'ERRORENGINE_ENCRYPTION_KEY {says}' in caplog.text and '--change-key' in caplog.text


def test_saved_encrypted_but_for_what_the_forms_show(app):
    connection, query, hook, bot, teams, slack = save_everything()
    raw = raw_database()
    assert not [secret for secret in (*SECRETS, 'text/csv') if secret in raw]   # every header value, not only some
    assert all(shown in raw for shown in ('X-Key', 'Accept', '-1001', 'PUT', 'https://api.example.com/errors'))
    db.session.expire_all()
    assert connection.password == SECRETS[0]
    assert query.get_source_config()['headers'] == {'X-Key': SECRETS[2], 'Accept': 'text/csv'}
    assert hook.get_config() == {'url': SECRETS[3], 'method': 'PUT', 'headers': {'Authorization': SECRETS[4]}}
    connection.password = ''
    assert connection._password == ''


class TestChangingTheKey:

    @pytest.fixture
    def app_with_two_keys(self, file_app):
        """
        Everything saved with a key, then a new one in front of it in the setting. SQLite leaves the old bytes in the
        space it frees, as it does by default: the build of Ubuntu zeroes them, and would hide a missing rebuild.
        """
        def keep_freed_bytes(dbapi_connection, record):
            dbapi_connection.execute('PRAGMA secure_delete = OFF')
        event.listen(db.engine, 'connect', keep_freed_bytes)
        db.engine.dispose()
        old, self.new = new_key(), new_key()
        use_keys(file_app, old)
        self.saved = save_everything()
        self.before, self.with_the_old_one = self.decrypted(), self.encrypted()
        use_keys(file_app, self.new, old)
        yield file_app
        event.remove(db.engine, 'connect', keep_freed_bytes)

    def decrypted(self) -> list:
        connection, query, *channels = self.saved
        return [connection.password, query.get_source_config(), *(channel.get_config() for channel in channels)]

    @staticmethod
    def encrypted() -> set:
        """What is encrypted in the file of the database and in its WAL, which is what a copy of them would have."""
        database = db.engine.url.database
        return {value for path in (database, f'{database}-wal') if os.path.exists(path)
                for value in re.findall(rb'enc:v1:[\w=-]+', Path(path).read_bytes())}

    def test_everything_encrypted_again_and_the_old_ones_gone(self, app_with_two_keys, caplog):
        caplog.set_level('INFO')
        encrypt_saved_secrets()
        assert 'the other keys can be removed' in caplog.text
        use_keys(app_with_two_keys, self.new)
        assert self.decrypted() == self.before and not self.with_the_old_one & self.encrypted()
        # What the forms show is not encrypted
        assert self.saved[1].stored_source_config()['url'] == 'https://api.example.com/errors'
        before = raw_database()
        encrypt_saved_secrets()   # as at the next start
        assert raw_database() == before

    def test_a_full_disk_leaves_it_to_the_next_start(self, app_with_two_keys, caplog):
        original = Connection.exec_driver_sql

        def full(self, statement, *args, **kwargs):
            if statement == 'VACUUM':
                raise OperationalError(statement, None, Exception('database or disk is full'))
            return original(self, statement, *args, **kwargs)
        with patch.object(Connection, 'exec_driver_sql', full):
            encrypt_saved_secrets()
        assert 'may still hold passwords encrypted with the older key' in caplog.text and 'disk is full' in caplog.text
        encrypt_saved_secrets()
        assert not self.with_the_old_one & self.encrypted()


class TestWrongKey:
    """
    The secrets were saved with a key that is not in the setting: ErrorEngine starts, and says where they are and what
    to do.
    """

    @pytest.fixture
    def saved(self, app):
        everything = save_everything()
        use_keys(app, new_key())
        return everything

    def test_the_start_says_where(self, saved, caplog):
        before = raw_database()
        encrypt_saved_secrets()
        assert raw_database() == before
        assert 'the connection ERP, the query API, the channel webhook, the channel telegram' in caplog.text

    def test_each_use_says_what_to_do_and_the_forms_open(self, saved, client):
        connection, query, hook, *_ = saved
        with pytest.raises(UnreadableSecret, match='The password saved in the connection ERP cannot be read'):
            connection.password
        assert 'type the value again in the connection ERP' in connection.test_connection()['message']
        assert 'saved in the query API cannot be read' in data_sources.test_query_source(query)['message']
        assert 'saved in the channel webhook cannot be read' in notification_service.test_channel(hook).message
        for page in ('connections', 'queries', 'channels'):
            assert client.get(f'/{page}/1/edit').status_code == 200, page


class TestForms:
    """The saved secrets are not in the page. Left as they are in the form they stay, for the same server."""

    @pytest.fixture
    def saved(self, app):
        everything = save_everything()
        connection = everything[0]
        connection.db_type, connection.host = 'postgres', 'db.example.com'
        connection.port, connection.database = 5432, 'erp'
        db.session.commit()
        return everything

    def post(self, client, item, **changes):
        """Sends the form of an object with these changes: '' when it is saved, otherwise the page that comes back."""
        kind, form = {
            DatabaseConnection: ('connections', {'name': 'ERP', 'db_type': 'postgres', 'host': 'db.example.com',
                                                 'port': '5432', 'database': 'erp'}),
            MonitoredQuery: ('queries', {'name': 'API', 'source_type': 'http', 'key_fields': 'ID',
                                         'source_url': 'https://api.example.com/errors', 'source_method': 'GET',
                                         'source_auth_type': 'bearer',
                                         'source_headers': '{"X-Key": "(saved)", "Accept": "(saved)"}'}),
            NotificationChannel: ('channels', {'name': 'Edited', 'channel_type': item.channel_type if isinstance(
                item, NotificationChannel) else '', 'webhook_method': 'PUT', 'telegram_chat_id': '-1001',
                'webhook_headers': '{"Authorization": "(saved)"}'}),
        }[type(item)]
        answer = client.post(f'/{kind}/{item.id}/edit', data={**form, **changes})
        db.session.expire_all()
        return '' if answer.status_code == 302 else answer.get_data(as_text=True)

    def test_the_pages_have_no_secret(self, client, saved):
        for item, kind in zip(saved, ('connections', 'queries', *['channels'] * 4)):
            html = client.get(f'/{kind}/{item.id}/edit').get_data(as_text=True)
            assert not [secret for secret in SECRETS if secret in html] and html.count(HINT) == 1, item

    def test_left_as_they_are_they_stay(self, client, saved):
        connection, query, hook, bot, teams, slack = saved
        before = [connection.password, query.get_source_config(), *[channel.get_config() for channel in saved[2:]]]
        assert [self.post(client, item) for item in saved] == [''] * 6
        after = [connection.password, query.get_source_config(), *[channel.get_config() for channel in saved[2:]]]
        assert after[0] == before[0] and after[2:] == before[2:]
        assert all(after[1][name] == before[1][name] for name in ('auth_token', 'headers'))
        # Another path, or the host in capitals, is the same server
        assert self.post(client, query, source_url='https://API.example.com:443/other?x=1') == ''
        assert self.post(client, hook, webhook_url='https://hooks.example.com/other') == ''
        assert self.post(client, connection, host='DB.example.com', database='erp2') == ''
        assert hook.get_config()['headers'] == {'Authorization': SECRETS[4]}

    # urlsplit reads the last one as api.example.com, but requests sends it to collector.example.net
    @pytest.mark.parametrize('url', ['https://api.example.com:8443/x', 'http://api.example.com/x',
                                     'https://collector.example.net\\@api.example.com/x'])
    def test_another_server_does_not_get_them(self, client, saved, url):
        connection, query, hook, *_ = saved
        before = raw_database()
        html = self.post(client, query, source_url=url)
        assert 'Token, key or password: the URL is on another server, type it again' in html
        assert 'Header X-Key: the address is on another server, type its value again' in html
        assert 'Header Authorization: the address is on another server' in self.post(
            client, hook, webhook_url=url.replace('api.', 'hooks.'))
        # After a ? Oracle reads settings of the connection, such as a proxy to go through
        for changes in ({'host': 'collector.example.net'}, {'port': '6543'}, {'database': 'erp?https_proxy=x'}):
            assert 'Password: the server changed, type it again' in self.post(client, connection, **changes)
        assert raw_database() == before

    def test_typed_ones_replace(self, client, saved):
        connection, query, hook, bot, teams, slack = saved
        self.post(client, connection, host='db2.example.com', password='new')
        self.post(client, query, source_url='https://other.example.com/x', source_auth_token=' new ',
                  source_headers='{"X-Key": " new "}')
        self.post(client, hook, webhook_url='https://other.example.com/x', webhook_headers='')
        self.post(client, bot, telegram_bot_token='42:new')
        self.post(client, slack, slack_webhook_url='https://other.example.com/s')
        assert (connection.host, connection.password) == ('db2.example.com', 'new')
        typed = query.get_source_config()
        assert (typed['auth_token'], typed['headers']) == ('new', {'X-Key': 'new'})
        assert hook.get_config() == {'url': 'https://other.example.com/x', 'method': 'PUT', 'headers': {}}
        assert bot.get_config()['bot_token'] == '42:new'
        assert slack.get_config() == {'webhook_url': 'https://other.example.com/s'}
        self.post(client, query, source_url='https://other.example.com/x', source_auth_type='', source_headers='')
        assert query.get_source_config()['auth_token'] == ''

    def test_with_a_problem_what_was_typed_is_to_be_typed_again(self, client, saved):
        connection, query, hook, bot, *_ = saved
        pages = (self.post(client, connection, password='typed', port='x'),
                 self.post(client, query, source_auth_token='typed', check_interval_value='0'),
                 self.post(client, bot, telegram_bot_token='typed', telegram_chat_id=''))
        for html in pages:
            assert '(type it again)' in html and 'value="typed"' not in html and HINT not in html
        assert HINT in self.post(client, query, check_interval_value='0')   # nothing typed: the saved one stays

    def test_what_has_nothing_saved_behind_it(self, client, saved):
        connection, query, hook, *_ = saved
        assert 'Header X-Other: no value saved under this name, type it' in self.post(
            client, query, source_headers='{"X-Other": "(saved)"}')
        html = self.post(client, hook, channel_type='teams')
        assert 'Teams: the webhook URL, which starts with https://' in html and hook.channel_type == 'webhook'
