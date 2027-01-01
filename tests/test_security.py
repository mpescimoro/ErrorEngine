"""
Security: the pages hold only what the policy allows, statements that change data, secrets kept out of messages and
logs, what every answer tells the browser, and the server as serve.py starts it.
"""
import http.client
import io
import json
import logging
import os
import re
import runpy
import signal
import sqlite3
import subprocess
import sys
from contextlib import closing

import pytest
import requests
from sqlalchemy.exc import OperationalError

from errorengine import ROOT, STATIC, TEMPLATES
from errorengine.app import CONTENT_SECURITY_POLICY
from errorengine.config import Config, flag, whole_number
from errorengine.models import db, DatabaseConnection, NotificationChannel, QueryLog
from errorengine.monitor_service import monitor_service
from errorengine.notifications.notification_service import notification_service
from errorengine.sources.db_drivers import ALL_DRIVERS
from errorengine.utils import RedactSecretsFilter, get_configured_timezone, redact_secrets
from tests import edges
from tests.helpers import another_start, job_result, make_channel, make_query, project_copy, start


class TestPages:

    def test_no_script_or_style_in_the_html(self):
        """What the policy refuses, in the templates and in the HTML of the scripts. The emails are not pages."""
        code = re.compile(r'\sstyle\s*=|<style\b|\son[a-z]+\s*=|["\'`]javascript:|<script\b(?![^>]*(?:src=|json"))'
                          r'|setAttribute\(\s*["\'`]style|\beval\(|\bnew Function\('
                          r'|\bset(?:Timeout|Interval)\(\s*["\'`]', re.I)
        files = [path for path in TEMPLATES.rglob('*.html') if path.parent.name != 'email']
        found = {path.name: code.findall(re.sub(r'\{%.*?%\}', ' ', path.read_text(encoding='utf-8'), flags=re.S))
                 for path in [*files, *(STATIC / 'js').rglob('*.js')]}
        assert {name: what for name, what in found.items() if what} == {}

    def test_a_name_with_code_in_it_stays_text(self, app, client):
        name = "Order's <script>window.x=1</script>"
        make_query(name=name)
        db.session.add(DatabaseConnection(name=name, db_type='sqlite', database=':memory:'))
        make_channel(name)
        for page, kind in (('queries', 'query'), ('connections', 'connection'), ('channels', 'channel')):
            html = client.get(f'/{page}').get_data(as_text=True)
            assert f'data-confirm="Delete {kind} Order&#39;s &lt;script&gt;window.x=1&lt;/script&gt;?' in html
            assert '<script>window' not in html


OPEN = 'an unclosed string or comment'


class TestStatementsThatChangeData:

    @pytest.mark.parametrize('sql, word', [
        ('SELECT 1;', None), ('WITH a AS (SELECT 1) SELECT * FROM a', None), ('', None),
        ('DELETE FROM t', 'DELETE'), ('SELECT 1; DROP TABLE t', 'DROP'), ('SELECT * INTO x FROM t', 'INTO'),
        ('WITH a AS (DELETE FROM t RETURNING *) SELECT * FROM a', 'DELETE'), ('{CALL x()}', 'CALL'),
        ('SELCT 1', 'SELCT'),
        # What strings, names and comments hold is not code
        ("SELECT 'it''s a DELETE; DROP' FROM t", None), ('SELECT "UPDATE" FROM t', None),
        ('-- DELETE\nSELECT 1 /* DROP; */', None), ("SELECT 'a", OPEN), ('SELECT 1 /* a', OPEN),
    ])
    def test_every_database(self, sql, word):
        assert {name: driver.reading.write_keyword(sql) for name, driver in ALL_DRIVERS.items()} == dict.fromkeys(
            ALL_DRIVERS, word)

    @pytest.mark.parametrize('database, sql, word', [
        ('mysql', "SELECT 'it\\'s a DELETE', \"DELETE\", `DROP` FROM t # UPDATE", None), ('mysql', 'TABLE t', None),
        ('mysql', '/*!50000 DELETE */ FROM t', 'DELETE'),
        ('postgres', "SELECT $$it's a DELETE$$, $a$ $$ DROP $a$, E'it\\'s', a[1] /* a /* b */ DROP */", None),
        ('oracle', "SELECT q'[it's a DELETE]', q'!DROP!' FROM dual", None),
        ('sqlserver', 'SELECT [DELETE] FROM t /* a /* b */ DROP */', None),
        ('sqlserver', 'SET NOCOUNT ON SELECT 1', None), ('sqlserver', 'DECLARE @a int = 1; SELECT @a', None),
        ('sqlserver', 'SELECT 1 KILL 5', 'KILL'),
        ('sqlserver', '[dbo].[CleanUp]', 'a statement that starts with a name'),   # it runs, even without an EXEC
        ('sqlite', "ATTACH 'x' AS y", 'ATTACH'), ('ibmi', 'VALUES 1 /* a /* b */ DROP */', None),
    ])
    def test_as_each_database_writes(self, database, sql, word):
        assert ALL_DRIVERS[database].reading.write_keyword(sql) == word

    @pytest.fixture
    def source(self, app, tmp_path):
        """A connection to a file with the table orders, and what is in the table."""
        path = tmp_path / 'source.db'

        def orders():
            with closing(sqlite3.connect(path)) as database:
                return [row[0] for row in database.execute('SELECT id FROM orders')]
        with closing(sqlite3.connect(path)) as database:
            database.execute('CREATE TABLE orders (id INTEGER)')
        connection = DatabaseConnection(name='Source', db_type='sqlite', database=str(path))
        db.session.add(connection)
        db.session.commit()
        return connection, orders

    def test_refused_where_the_connection_does_not_allow_it(self, client, source):
        """In the test of the form, and for a query saved when the connection allowed it."""
        connection, orders = source
        sql = 'INSERT INTO orders VALUES (1)'
        query = make_query(sql_query=sql, db_connection_id=connection.id)
        refusal = 'The query contains INSERT, and the connection Source only allows queries that read'
        typed = client.post(f'/api/connections/{connection.id}/test-query', json={'sql': sql, 'confirm_write': True})
        assert refusal in typed.get_json()['error']
        assert refusal in job_result(client, client.post(f'/api/queries/{query.id}/run'))['error_message']
        assert orders() == []

    def test_where_allowed_the_test_asks_first_and_what_changes_is_saved(self, client, source):
        connection, orders = source
        connection.allow_writes = True
        query = make_query(sql_query='INSERT INTO orders VALUES (2)', db_connection_id=connection.id)
        url = f'/api/connections/{connection.id}/test-query'
        asked = {'sql': 'INSERT INTO orders VALUES (1) RETURNING id'}
        assert client.post(url, json=asked).get_json()['confirm'] == 'INSERT' and orders() == []
        tested = job_result(client, client.post(url, json={**asked, 'confirm_write': True}))
        assert tested['sample_rows'] == [{'id': 1}]
        assert job_result(client, client.post(f'/api/queries/{query.id}/run'))['status'] == 'success'
        assert orders() == [1, 2]


class TestSecrets:

    @pytest.mark.parametrize('text, hidden', [
        ('for url: https://api.x.com/items?apikey=TOP&page=2', 'for url: https://api.x.com/items?apikey=***&page=***'),
        ('https://admin:p@ss@w0rd@db.example.com/x#part', 'https://***@db.example.com/x#***'),
        ('with url: /bot123456:AAE-xyz_abcdefghijklmnop/sendMessage', 'with url: /bot***/sendMessage'),
        (f"https://hooks.example.com/in/{'a1' * 12}/x", 'https://hooks.example.com/in/***/x'),   # by its length
        ('no such table: shipments', 'no such table: shipments'),
    ])
    def test_out_of_a_message(self, text, hidden):
        assert redact_secrets(text) == hidden

    def test_a_known_secret_word_by_word(self):
        """An error can write the spaces of a header in its own way. A word that is too short is no secret."""
        assert redact_secrets("value 'Token\\nabc-1234'", ['Token abc-1234']) == "value '***\\n***'"
        assert redact_secrets('to be or not', ['to be 1234']) == 'to be or not'

    def test_the_failure_of_a_source(self, app):
        """Its key is neither in the run log nor in the alert."""
        app.config['MONITOR_FAILURE_THRESHOLD'] = 1
        address = 'https://api.example.com/items?apikey=TOPSECRET-123'
        query = make_query(source_type='http', email_recipients='ops@x.it')
        query.set_source_config({'url': address})
        with edges.http_request(return_value=edges.answer(status=401, url=address)), \
                edges.system_emails(return_value=True) as alert:
            monitor_service.check_query(query)
        said = QueryLog.query.one().error_message, query.last_failure_message, str(alert.call_args)
        assert all('401' in text and 'TOPSECRET' not in text for text in said)

    @pytest.mark.parametrize('path, secret', [('/hooks/catch/1234567/abcde12/', 'abcde12'),
                                              ('/api/webhook/allarme_unità', 'allarme')])
    def test_the_address_of_a_channel(self, app, caplog, path, secret):
        """Not even when it does not look like a token, as saved or as sent."""
        channel = NotificationChannel(name='Hook', channel_type='webhook', total_sent=0)
        channel.set_config({'url': f'http://hooks.local{path}'})
        said = []
        for answer in ({'side_effect': requests.ConnectionError(f'refused by http://hooks.local{path}')},
                       {'return_value': edges.answer(status=301, Location=f'https://hooks.local{path}')}):
            with edges.http_request(**answer):
                query = make_query(str(len(said)))
                said.append(notification_service.send_to_channel(channel, query, [{'ID': 1}]).message)
        assert all('***' in message for message in said) and secret not in str(said) + caplog.text

    def test_out_of_the_log(self, app, caplog):
        stream = io.StringIO()
        handler = logging.StreamHandler(stream)
        handler.addFilter(RedactSecretsFilter())
        logger = logging.getLogger('test_redaction')
        logger.addHandler(handler)
        try:
            raise RuntimeError('for url: https://h.x.com/b?key=TOPSECRET')
        except RuntimeError:
            logger.exception('failed: %s', 'https://h.x.com/a?token=TOPSECRET')
        finally:
            logger.removeHandler(handler)
        assert 'TOPSECRET' not in stream.getvalue() and 'token=***' in stream.getvalue()
        # At DEBUG urllib3 writes the path of every request, which for many webhooks is the secret
        caplog.set_level(logging.DEBUG)
        assert not logging.getLogger('urllib3.connectionpool').isEnabledFor(logging.DEBUG)

    def test_a_write_that_fails_does_not_say_the_values(self, app):
        """They are the rows of the sources, and the log is what people send to those who help them."""
        with pytest.raises(OperationalError) as failed:
            db.session.execute(db.text('INSERT INTO nowhere VALUES (:value)'), {'value': 'Mario Rossi'})
        assert 'INSERT INTO nowhere' in str(failed.value) and 'Mario Rossi' not in str(failed.value)


class TestHeaders:

    def test_what_every_answer_tells_the_browser(self, app, client):
        """
        Every page, with a query, a connection and a channel where it takes one; the API, a file, and an address that
        does not exist.
        """
        db.session.add(DatabaseConnection(name='Local', db_type='sqlite', database=':memory:'))
        make_query(channels=[make_channel('Ops')])
        pages = [re.sub('<.*?>', '1', rule.rule) for rule in app.url_map.iter_rules()
                 if 'GET' in rule.methods and not rule.rule.startswith(('/api', '/static'))]
        assert len(pages) > 15
        for url in (*pages, '/api/queries', '/static/css/app.css', '/nowhere'):
            with client.get(url) as response:
                assert response.status_code == (404 if url == '/nowhere' else 200), url
                assert {name: value for name, value in response.headers.items() if name in (
                    'X-Content-Type-Options', 'X-Frame-Options', 'Referrer-Policy', 'Content-Security-Policy',
                    'Strict-Transport-Security')} == {
                        'X-Content-Type-Options': 'nosniff', 'X-Frame-Options': 'DENY',
                        'Referrer-Policy': 'same-origin', 'Content-Security-Policy': CONTENT_SECURITY_POLICY}, url
        assert "script-src 'self'" in CONTENT_SECURITY_POLICY and 'unsafe' not in CONTENT_SECURITY_POLICY

    def test_with_https_the_cookie_travels_only_over_https(self):
        for https in (True, False):
            with another_start(HTTPS=https, SESSION_COOKIE_SECURE=https) as app:
                page = app.test_client().get('/login')
            assert ('Secure' in page.headers['Set-Cookie']) is https
            assert ('id="httpsOnly"' in page.get_data(as_text=True)) is https

    def test_scripts_and_styles_keep_their_type_whatever_the_windows_registry_says(self):
        import mimetypes
        mimetypes.add_type('text/plain', '.js')
        with another_start() as app, app.test_client().get('/static/js/app.js') as script:
            assert script.mimetype == 'text/javascript'


class TestSettings:

    def test_an_empty_setting_has_its_default(self, monkeypatch):
        for value, read in (('', 5000), (' 12 ', 12), ('1', 1), ('65535', 65535)):
            monkeypatch.setenv('ERRORENGINE_PORT', value)
            assert whole_number('ERRORENGINE_PORT', 5000, (1, 65535)) == read
        for value, read in (('', False), ('false', False), (' TRUE ', True)):
            monkeypatch.setenv('ERRORENGINE_HTTPS', value)
            assert flag('ERRORENGINE_HTTPS') is read

    @pytest.mark.parametrize('name, value, wanted', [
        *[('MAIL_PORT', value, 'a whole number from 1 to 65535') for value in ('abc', '2.5', '0', '65536')],
        ('ERRORENGINE_HTTPS', 'yes', 'true or false'), ('MAIL_SECURITY', 'tls', 'starttls, ssl or none'),
        ('CSV_SEPARATOR', '|', ', or ;'), ('ERRORENGINE_URL', 'errors.example.com', 'the address of a server'),
        ('DATABASE_URL', 'postgresql://db.local/errorengine', 'the address of a SQLite file')])
    def test_a_wrong_one_stops_errorengine_and_is_named(self, monkeypatch, caplog, name, value, wanted):
        monkeypatch.setenv(name, value)
        with pytest.raises(SystemExit):
            runpy.run_path(str(ROOT / 'errorengine' / 'config.py'))
        assert f'{name}={value} in .env is not {wanted}' in caplog.text

    def test_a_time_zone_that_does_not_exist_is_named(self, caplog):
        with another_start(TIMEZONE='Europe/Rom'):
            assert get_configured_timezone().key == 'UTC'
        assert "TIMEZONE='Europe/Rom' is not a time zone" in caplog.text

    def test_the_api_of_the_scheduler_is_off(self):
        """It would let a request register jobs with any Python function."""
        assert Config.SCHEDULER_API_ENABLED is False


@pytest.mark.skipif(sys.platform == 'win32', reason='SIGTERM and the permissions of a file: not on Windows')
class TestServer:

    @staticmethod
    def ask(port, method, path, headers=None, size=None):
        connection = http.client.HTTPConnection('127.0.0.1', port, timeout=60)
        connection.request(method, path, headers={**(headers or {}), **({'Content-Length': str(size)} if size else {})})
        answer = connection.getresponse()
        answer.text = answer.read().decode()
        connection.close()
        return answer

    def test_one_copy_from_its_start_to_its_stop(self, tmp_path):
        project, port, env = project_copy(tmp_path)
        (project / '.env').write_text('# copied with cp\n', encoding='utf-8')
        (project / '.env').chmod(0o644)

        def refused(**settings):
            out = subprocess.run([sys.executable, str(project / 'serve.py')], env=dict(env, **settings),
                                 capture_output=True, text=True, timeout=60)
            # Before the database and the scheduler, so the locks of the first copy are left alone
            assert out.returncode == 1 and 'Scheduler' not in out.stderr and 'Traceback' not in out.stderr, out.stderr
            return out.stderr
        assert 'ERRORENGINE_TRUSTED_PROXY=proxy.local in .env' in refused(ERRORENGINE_TRUSTED_PROXY='proxy.local')
        server = start(project, port, env)
        try:
            assert 'Is ErrorEngine already running?' in refused()
            assert json.loads(self.ask(port, 'GET', '/api/health').text)['checks'] == {
                'database': 'ok', 'scheduler': 'ok'}
            # Waitress would accept 1 GB, and write it to disk, from someone who has not signed in
            assert self.ask(port, 'POST', '/login', size=10 * 1024 ** 2 + 1).status == 413
            server.send_signal(signal.SIGTERM)
            assert server.wait(timeout=60) == 0
        finally:
            server.kill()
        log = project / 'logs' / 'errorengine.log'
        said = log.read_text(encoding='utf-8')
        assert said.count('Scheduler started') == said.count('ErrorEngine stopped') == 1 and 'unexpected' not in said
        # The files it creates are only for its account, and it names those that others can read
        assert all(os.stat(path).st_mode & 0o077 == 0 for path in (log, tmp_path / 'ee.db'))
        assert f"chmod 600 {project / '.env'}\n" in said

    def test_the_headers_of_the_trusted_proxy_alone_count(self, tmp_path):
        """Its address can be written in full: 0:0:0:0:0:0:0:1 is ::1. Here the client is 127.0.0.1."""
        project, port, env = project_copy(tmp_path)
        forwarded = {'X-Forwarded-For': '203.0.113.9', 'X-Forwarded-Host': 'errorengine.example.com',
                     'X-Forwarded-Proto': 'https', 'Referer': 'https://errorengine.example.com/queries'}
        for proxy, page in (('0:0:0:0:0:0:0:1', '/'), ('127.0.0.1', '/queries')):
            server = start(project, port, dict(env, ERRORENGINE_TRUSTED_PROXY=proxy))
            try:
                # A form without its CSRF token: back to its page, if the host is the one of the form
                answer = self.ask(port, 'POST', '/login', forwarded)
                assert (answer.getheader('Location'), answer.getheader('Server')) == (page, None)
            finally:
                server.kill()
                server.wait()
        log = (project / 'logs' / 'errorengine.log').read_text(encoding='utf-8')
        assert 'Trusted reverse proxy: ::1' in log
        assert log.count("'/login' from 127.0.0.1") == log.count("'/login' from 203.0.113.9") == 1


def test_start_scripts_start_serve_py():
    for script in ('start.bat', 'start.sh'):
        assert re.search(r'python(\.exe)? serve\.py --ask-password (%\*|"\$@")$', (ROOT / script).read_text(), re.M)
