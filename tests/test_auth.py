"""
The sign-in (auth.py): what is closed without it, how long a session lasts, wrong passwords, the API token of the
scripts, and the CSRF token of the pages.
"""
import re
import threading
import time
from datetime import timedelta
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest
from werkzeug.security import generate_password_hash

from errorengine import auth, STATIC, TEMPLATES
from errorengine.config import TestingConfig
from errorengine.models import MonitoredQuery
from tests.helpers import another_start, make_channel, make_connection, make_query

SESSION = TestingConfig.SESSION_COOKIE_NAME
TOKEN = 'token-for-scripts-' + 'x' * 22
SCRIPT = {'Authorization': f'Bearer {TOKEN}'}
LOGIN = {'LOGIN_DISABLED': False, 'LOGIN_USERNAME': 'admin', 'API_TOKEN': '',
         'LOGIN_PASSWORD_HASH': generate_password_hash('secret', method='pbkdf2:sha256:1000')}


@pytest.fixture(autouse=True)
def app(app):
    """The app with the sign-in on: user admin, password secret."""
    app.config.update(LOGIN)
    return app


def login(client, password='secret', username='admin', next_url='', **options):
    return client.post('/login', data={'username': username, 'password': password, 'next': next_url}, **options)


def signed_in(client) -> bool:
    """Seen from a page; a request of the API would not keep the session alive."""
    return client.get('/api/queries').status_code == 200


@pytest.fixture
def clock(monkeypatch):
    now = [1_000_000.0]
    monkeypatch.setattr(auth, 'time', SimpleNamespace(time=lambda: now[0], monotonic=lambda: now[0]))
    return now


class TestWithoutIt:

    @pytest.mark.parametrize('method, url, sent_from, back_to', [
        ('GET', '/errors?query_id=3', '', ['/errors?query_id=3']),
        # A form: the address it is sent to opens only from the form
        ('POST', '/queries/3/delete', 'http://localhost/queries?tag=a', ['/queries?tag=a']),
        ('POST', '/queries/3/delete', 'https://example.com/x', [])])
    def test_a_page_goes_to_the_sign_in_and_then_back(self, client, method, url, sent_from, back_to):
        answer = client.open(url, method=method, headers={'Referer': sent_from})
        location = urlsplit(answer.location)
        assert location.path == '/login' and parse_qs(location.query).get('next', []) == back_to
        # The sign-in page needs its files
        assert client.get('/login').status_code == 200
        for file in re.findall(r'(?:href|src)="(/static/[^"]+)"', client.get('/login').get_data(as_text=True)):
            with client.get(file) as answer:
                assert answer.status_code == 200

    def test_the_api_answers_401_and_the_health_check_only_the_state(self, client):
        answer = client.get('/api/queries')
        assert (answer.status_code, answer.get_json()['error']) == (401, 'unauthorized')
        health = client.get('/api/health').get_json()
        assert 'version' not in health and set(health['checks']) == {'database', 'scheduler'}


class TestSignIn:

    def test_it_goes_back_to_the_page_asked_for(self, client):
        answer = login(client, next_url='/errors?query_id=3')
        assert answer.location == '/errors?query_id=3'
        cookie = answer.headers['Set-Cookie']
        assert 'HttpOnly' in cookie and 'SameSite=Lax' in cookie and 'Expires=' in cookie
        html = client.get('/errors').get_data(as_text=True)
        assert 'class="sidebar-user-name" title="admin"' in html and 'action="/logout"' in html
        assert client.get('/login?next=/errors').location == '/errors'

    # Browsers read the last ones as //example.com, because they drop tabs and line breaks
    @pytest.mark.parametrize('target', [
        'https://example.com/x', 'javascript:alert(1)', '//example.com', '///example.com', '/\\example.com',
        '/\t/example.com', '/\t//example.com', '/\n/example.com'])
    def test_not_to_another_site(self, client, target):
        assert login(client, next_url=target).location == '/'

    @pytest.mark.parametrize('username, password', [('admin', 'wrong'), ('root', 'secret')])
    def test_a_wrong_name_or_password(self, client, username, password):
        """The next attempt starts with the name already typed, and ends on the page asked for."""
        html = login(client, password, username, '/errors').get_data(as_text=True)
        assert 'Wrong username or password' in html and not signed_in(client)
        assert f'value="{username}"' in html and 'name="next" value="/errors"' in html

    def test_a_user_name_cannot_add_lines_to_the_log(self, client, caplog):
        login(client, 'wrong', 'nobody\n2026-01-01 00:00:00,000 - auth - INFO - Login: admin')
        assert "Failed login for 'nobody\\n2026-01-01" in caplog.text

    def test_five_wrong_passwords_make_the_address_wait(self, client, clock):
        """
        It waits a minute, without holding a thread. They are forgotten after a quarter of an hour, or with the right
        password.
        """
        def tries(number):
            return [login(client, 'wrong').status_code for _ in range(number)]
        assert tries(4) == [200] * 4 and login(client).status_code == 302
        client.post('/logout')
        assert tries(5) == [200] * 5
        waiting = login(client)   # the right one, but too soon
        assert waiting.status_code == 429 and 'try again in 60 seconds.' in waiting.get_data(as_text=True)
        assert login(client, environ_base={'REMOTE_ADDR': '10.0.0.2'}).status_code == 302   # another address
        client.post('/logout')
        clock[0] += 59
        assert 'try again in 1 second.' in login(client).get_data(as_text=True)
        clock[0] += 1
        assert tries(2) == [200, 429]   # one attempt, then the wait again
        clock[0] += auth.LOGIN_FORGET_SECONDS + 1
        assert tries(2) == [200, 200]

    def test_tries_that_arrive_together_are_counted_before_the_password_is_checked(self, file_app, monkeypatch):
        file_app.config.update(LOGIN)   # on a file: threads cannot share the database in memory
        checked, together, codes = [], threading.Barrier(12), []
        monkeypatch.setattr(auth, 'check_password_hash', lambda *_: checked.append(1) or time.sleep(0.1))

        def one():
            client = file_app.test_client()
            together.wait()
            codes.append(login(client, 'wrong').status_code)
        threads = [threading.Thread(target=one) for _ in range(12)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        assert len(checked) == auth.LOGIN_ATTEMPTS and sorted(codes) == [200] * 5 + [429] * 7

    def test_without_a_password_nobody_gets_in(self, app, client, caplog):
        app.config['LOGIN_PASSWORD_HASH'] = ''
        html = login(client, '').get_data(as_text=True)
        assert 'There is no password yet (ERRORENGINE_PASSWORD_HASH in .env)' in html and not signed_in(client)
        app.config['LOGIN_PASSWORD_HASH'] = 'unknown$salt$hash'
        login(client)
        assert not signed_in(client) and 'ERRORENGINE_PASSWORD_HASH in .env is not valid' in caplog.text


class TestSessions:
    """They end after ERRORENGINE_SESSION_HOURS without activity."""

    def test_what_the_user_does_keeps_it_alive(self, app, client, clock):
        """A page opened or a change, not what a page does by itself: the API it reads, its own reload."""
        app.config['PERMANENT_SESSION_LIFETIME'] = timedelta(hours=1)
        login(client)
        for request in (lambda: client.get('/'), lambda: client.post('/api/queries/9/toggle')):
            clock[0] += 3000
            assert request().status_code != 401
        for alone in (lambda: client.get('/api/errors/summary'), lambda: client.get('/errors')):
            client.get('/')
            clock[0] += 3000
            client.set_cookie('errorengine_background', '1')   # as app.js does before it reloads a page by itself
            assert alone().status_code == 200 and client.get_cookie('errorengine_background') is None
            clock[0] += 700
            assert client.get('/').status_code == 302
            login(client)
        script = (STATIC / 'js' / 'app.js').read_text(encoding='utf-8')
        assert re.search(r"document\.cookie = 'errorengine_background=1[^\n]*\n[^}]*location\.reload\(\)", script)

    def test_signing_out_ends_every_copy(self, app, client):
        """Only a signed-in user can do it."""
        copy, stranger = app.test_client(), app.test_client()
        login(client)
        copy.set_cookie(SESSION, client.get_cookie(SESSION).value)
        stranger.post('/logout')
        assert signed_in(copy)
        assert client.post('/logout').location == '/login' and not signed_in(client) and not signed_in(copy)

    def test_a_new_password_or_a_restart_ends_them(self, app, client):
        login(client)
        with another_start(**LOGIN) as restarted:
            copy = restarted.test_client()
            copy.set_cookie(SESSION, client.get_cookie(SESSION).value)
            assert not signed_in(copy)
        assert signed_in(client)
        app.config['LOGIN_PASSWORD_HASH'] = generate_password_hash('new', method='pbkdf2:sha256:1000')
        assert not signed_in(client)


class TestTheTokenOfTheScripts:

    @pytest.fixture(autouse=True)
    def token(self, app):
        app.config['API_TOKEN'] = TOKEN

    @pytest.mark.parametrize('saved, sent, status', [(TOKEN, TOKEN, 200), (TOKEN, 'other', 401), ('', '', 401),
                                                     ('x' * 32, 'x' * 32, 200), ('x' * 31, 'x' * 31, 401)])
    def test_which_one_is_good(self, app, client, saved, sent, status):
        app.config['API_TOKEN'] = saved
        assert client.get('/api/queries', headers={'Authorization': f'Bearer {sent}'}).status_code == status
        assert client.get('/', headers={'Authorization': f'Bearer {sent}'}).status_code == 302   # not the pages

    def test_a_short_one_is_named_at_startup(self, caplog):
        for length in (32, 31):
            with another_start(**{**LOGIN, 'API_TOKEN': 'x' * length}):
                assert ('ERRORENGINE_API_TOKEN is shorter than 32 characters' in caplog.text) is (length == 31)

    def test_it_reads_and_runs_only_the_actions_of_the_api_reference(self, app, client):
        """Every route, even those added later: SQL or servers typed in a form need the session."""
        refused = set()
        for rule in app.url_map.iter_rules():
            for method in rule.methods - {'HEAD', 'OPTIONS'} if rule.rule.startswith('/api/') else ():
                url = re.sub(r'<(?:\w+:)?\w+>', '9', rule.rule)
                if client.open(url, method=method, headers=SCRIPT).status_code == 403:
                    refused.add(rule.endpoint.removeprefix('api.api_'))
        assert refused == {'toggle_query', 'create_routing_rule', 'update_routing_rule', 'delete_routing_rule',
                           'connection_test_new', 'connection_test_query', 'source_test', 'test_email', 'sample_email',
                           'run_cleanup'}
        assert 'version' in client.get('/api/health', headers=SCRIPT).get_json()

    def test_it_tests_a_connection_as_saved_and_not_fields_it_sends(self, client, tmp_path):
        """With the saved password they could try other users of the server, or find out whether a file exists."""
        make_connection()
        typed = {'db_type': 'sqlite', 'database': str(tmp_path / 'missing.db')}
        assert client.post('/api/connections/1/test', json=typed, headers=SCRIPT).get_json()['status'] == 'ok'
        login(client)
        assert 'missing.db' in client.post('/api/connections/1/test', json=typed).get_json()['message']


class TestCsrf:
    """A request of the pages that changes something carries a token of the session. Scripts do not need it."""

    @pytest.fixture(autouse=True)
    def check_on(self, app):
        """As in production: TestingConfig turns it off for the other tests."""
        app.config.update(CSRF_DISABLED=False, LOGIN_DISABLED=True, API_TOKEN=TOKEN)

    @staticmethod
    def token_of(client, page='/queries') -> str:
        html = client.get(page).get_data(as_text=True)
        return re.search(r'name="csrf[-_]token" (?:content|value)="([^"]+)"', html)[1]

    def test_every_route_that_changes_something_wants_it(self, app, client):
        make_query(db_connection_id=make_connection().id, channels=[make_channel('Hook')])
        token, page, checked = self.token_of(client), {'Referer': 'http://localhost/queries'}, 0
        for rule in app.url_map.iter_rules():
            url = re.sub(r'<(?:int:)?\w+>', '1', rule.rule)
            for method in rule.methods & auth.UNSAFE_METHODS:
                for sent in ({}, {'X-CSRF-Token': 'x' + token}):
                    answer = client.open(url, method=method, json={}, headers={**page, **sent})
                    if url.startswith('/api/'):
                        assert answer.status_code == 403 and answer.get_json()['error'] == 'csrf', (method, url)
                    else:   # back to the page with the form, which says what happened
                        assert answer.status_code == 302 and answer.location.endswith('/queries'), (method, url)
                checked += 1
        assert checked == 30 and MonitoredQuery.query.one().is_active
        assert 'The page was out of date' in client.get('/queries').get_data(as_text=True)
        assert client.post('/api/queries/1/toggle', headers={'X-CSRF-Token': token}).status_code == 200
        assert client.post('/queries/1/delete', data={'csrf_token': token}).location.endswith('/queries')
        assert MonitoredQuery.query.count() == 0

    def test_every_form_has_it_and_so_do_the_requests_of_the_scripts(self):
        pages = ''.join(path.read_text(encoding='utf-8') for path in TEMPLATES.glob('*.html'))
        forms = re.findall(r'(?s)<form[^>]*method="post".*?</form>', pages, re.I)
        assert len(forms) == 8 and all('csrf_token()' in form for form in forms)
        helper = (STATIC / 'js' / 'app.js').read_text(encoding='utf-8').split('const api = {')[1].split('\n};')[0]
        assert "'X-CSRF-Token': document.querySelector('meta[name=\"csrf-token\"]')?.content" in helper

    def test_refused_it_goes_back_to_a_page_of_errorengine_only(self, client, caplog):
        """Behind a proxy that changes the host, the browser says that the form came from this site."""
        self.token_of(client)
        for said, page in (({}, '/'), ({'Sec-Fetch-Site': 'same-origin'}, '/queries')):
            form = {'Referer': 'https://errorengine.example.com/queries', **said}
            assert client.post('/queries/1/delete', headers=form).location == page
        assert "Refused POST '/queries/1/delete' from 127.0.0.1: CSRF token missing" in caplog.text

    def test_without_a_session_the_answer_sets_no_cookie(self, app, client):
        """Another site posts to /login, and the browser does not send the cookie: a new one would sign the user out."""
        app.config['LOGIN_DISABLED'] = False
        for url in ('/login', '/queries/1/delete', '/api/cleanup/run'):
            assert 'Set-Cookie' not in client.post(url, data={'username': 'admin', 'password': 'secret'}).headers, url

    def test_the_sign_in_needs_it_and_gives_a_new_one(self, app, client):
        app.config['LOGIN_DISABLED'] = False
        before = self.token_of(client, '/login')
        login(client)
        assert not signed_in(client)
        client.post('/login', data={'username': 'admin', 'password': 'secret', 'csrf_token': before})
        assert signed_in(client) and self.token_of(client) != before

    def test_scripts_do_not_need_it(self, app, client):
        app.config['LOGIN_DISABLED'] = False
        make_query()
        assert client.post('/api/queries/1/routing/test', headers=SCRIPT).status_code == 200
