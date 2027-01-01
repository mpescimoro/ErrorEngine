"""
The pages in a real browser: Chromium, through Playwright, signed in from the sign-in page. Each page opens with no
error in the console, and its buttons, menus and fields do what they say, under the Content-Security-Policy of the app.
Skipped when Playwright or its browser is missing. The CI sets TEST_BROWSER=required, and then it fails instead.
"""
import json
import os
import sqlite3
import threading
from contextlib import closing
from datetime import timedelta

import pytest
from werkzeug.security import generate_password_hash
from werkzeug.serving import make_server

from errorengine import scheduler
from errorengine.app import CONTENT_SECURITY_POLICY
from errorengine.models import (db, DatabaseConnection, ErrorRecord, MonitoredQuery, NotificationChannel, QueryLog,
                                RoutingRule)
from errorengine.notifications.email_service import email_service
from errorengine.notifications.notification_pause import paused_until
from errorengine.sources.db_drivers import ALL_DRIVERS
from errorengine.utils import get_local_now, get_utc_now
from tests import edges
from tests.helpers import another_start, make_query

REQUIRED = os.environ.get('TEST_BROWSER') == 'required'
if REQUIRED:
    from playwright import sync_api
else:
    sync_api = pytest.importorskip('playwright.sync_api', reason='Playwright is not installed')

PAGES = ['/', '/queries', '/queries/new', '/queries/1', '/queries/1/edit', '/queries/2', '/queries/2/edit', '/errors',
         '/errors?state=assigned', '/logs', '/stats', '/settings', '/connections', '/connections/new',
         '/connections/1/edit', '/channels', '/channels/new', '/channels/1/edit', '/channels/2/edit']


@pytest.fixture(scope='module')
def server(tmp_path_factory):
    """ErrorEngine on a database file with a little of everything, on a free port: the app and its address."""
    folder = tmp_path_factory.mktemp('browser')
    with closing(sqlite3.connect(folder / 'source.db')) as source, source:
        source.execute('CREATE TABLE orders (id INTEGER, status TEXT)')
        source.executemany('INSERT INTO orders VALUES (?, ?)', [(1, 'late'), (2, 'late')])
    with another_start(SQLALCHEMY_DATABASE_URI=f"sqlite:///{(folder / 'ee.db').as_posix()}") as app:
        app.config.update(LOGIN_DISABLED=False, CSRF_DISABLED=False, LOGIN_USERNAME='admin',
                          LOGIN_PASSWORD_HASH=generate_password_hash('browser-pass', method='pbkdf2:sha256:1000'))
        for name, writes in (('Local', False), ('Writable', True)):
            db.session.add(DatabaseConnection(name=name, db_type='sqlite', database=str(folder / 'source.db'),
                                              allow_writes=writes))
        channels = []
        for kind, settings in (('webhook', {'url': 'http://127.0.0.1:9/hook'}),
                               ('telegram', {'bot_token': '1:x', 'chat_id': '1'})):
            channels.append(NotificationChannel(name=f'{kind.title()} ops', channel_type=kind, total_sent=0,
                                                is_active=True))
            channels[-1].set_config(settings)
        make_query('Late orders', db_connection_id=1, sql_query='SELECT id AS ID, status AS STATUS FROM orders',
                   email_recipients='ops@example.com', routing_enabled=True, channels=channels,
                   rules=[('wh@example.com', [('STATUS', 'late')])])
        tickets = make_query('Tickets', source_type='http', is_active=False)
        tickets.set_source_config({'url': 'http://127.0.0.1:9/rows', 'method': 'GET', 'auth_type': 'bearer',
                                   'auth_token': 'saved-token'})
        make_query('Spare', db_connection_id=1, sql_query='SELECT id AS ID FROM orders WHERE 1 = 0')
        for number, fields in enumerate((
                {'error_data': json.dumps({f'F{i}': i for i in range(6)}),
                 'notified_to': json.dumps([f'person{i}@example.com' for i in range(6)])},
                {}, {'state': 'assigned', 'assigned_to': 'Anna'}, {'resolved_at': get_utc_now()})):
            seen = get_utc_now() - timedelta(hours=abs(number - 1))
            db.session.add(ErrorRecord(**{'query_id': 1, 'error_hash': f'h{number}', 'first_seen_at': seen,
                                          'error_data': f'{{"ID": {number}}}', **fields}))
        db.session.add(QueryLog(query_id=1, status='success', rows_returned=2))
        db.session.commit()
        httpd = make_server('127.0.0.1', 0, app, threaded=True)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        yield app, f'http://127.0.0.1:{httpd.server_port}'
        httpd.shutdown()


@pytest.fixture(scope='module')
def chromium():
    with sync_api.sync_playwright() as playwright:
        try:
            chromium = playwright.chromium.launch(executable_path=os.environ.get('CHROMIUM_PATH') or None)
        except Exception as error:   # the package, without its browser
            if REQUIRED:
                raise
            pytest.skip(f'Chromium does not start: {str(error).splitlines()[0]}')
        yield chromium
        chromium.close()


def sign_in(page):
    page.fill('input[name="username"]', 'admin')
    page.fill('input[name="password"]', 'browser-pass')
    page.click('button[type="submit"]')


@pytest.fixture(scope='module')
def signed_in(server, chromium):
    """The browser of the tests, signed in, in a different time zone from ErrorEngine."""
    context = chromium.new_context(viewport={'width': 1400, 'height': 1000}, timezone_id='America/New_York')
    page = context.new_page()
    page.goto(server[1] + '/login')
    sign_in(page)
    page.wait_for_url(server[1] + '/')
    page.close()
    yield context
    context.close()


@pytest.fixture
def visit(server, signed_in):
    """visit(path) opens a page. At the end no page may have an error in the console, or a breach of the policy."""
    opened, problems = [], []

    def visit(path, browser=signed_in, script=None):
        page = browser.new_page()
        opened.append(page)
        page.set_default_timeout(5000)
        page.on('pageerror', lambda error: problems.append(f'script: {error}'))
        page.on('console', lambda message: message.type == 'error' and problems.append(f'console: {message.text}'))
        # Confirmations, and the name of the person working on an error, answered as a person would
        page.on('dialog', lambda dialog: dialog.accept('Bruno') if dialog.type == 'prompt' else dialog.accept())
        if script:   # before the scripts of the page, like a setting of the browser
            page.add_init_script(script)
        answer = page.goto(server[1] + path)
        assert answer.headers['content-security-policy'] == CONTENT_SECURITY_POLICY
        page.wait_for_load_state('networkidle')
        return page
    visit.problems = problems
    yield visit
    for page in opened:
        page.close()
    assert problems == []


@pytest.fixture
def alone(server, chromium):
    """A page in a browser of its own, signed in: its session can end."""
    context = chromium.new_context()
    page = context.new_page()
    page.set_default_timeout(5000)
    page.goto(server[1] + '/login')
    assert page.is_hidden('#draftKept')
    sign_in(page)
    page.wait_for_url(server[1] + '/')
    yield page
    context.close()


def told(page, text):
    """Waits for the message, which can show after the page has reloaded, as with many actions."""
    page.wait_for_selector(f'.toast:has-text("{text}")')
    page.wait_for_load_state('networkidle')


def focused(page, script='element => element.id'):
    """The element that has the keyboard."""
    return page.evaluate(f'({script})(document.activeElement)')


def saved(model, ident):
    """The record as it is in the database now."""
    db.session.rollback()
    db.session.expire_all()
    return db.session.get(model, ident)


@pytest.mark.parametrize('path', PAGES)
def test_every_page_opens_without_errors(visit, path):
    visit(path)


def test_the_sign_in_page_says_that_the_cookie_needs_https(server, chromium, visit, monkeypatch):
    """With ERRORENGINE_HTTPS, over plain http. On 127.0.0.1, which counts as secure, the notice stays hidden."""
    monkeypatch.setitem(server[0].config, 'HTTPS', True)
    signed_out = chromium.new_context()
    assert visit('/login', signed_out).is_hidden('#httpsOnly')
    plain_http = "Object.defineProperty(window, 'isSecureContext', {value: false})"
    assert visit('/login', signed_out, plain_http).is_visible('#httpsOnly')


def test_the_pause_of_the_notifications(visit):
    page = visit('/')
    page.click('button:has-text("Pause")')
    page.click('#pauseModal .btn-primary')
    told(page, 'Notifications paused')
    db.session.expire_all()
    assert paused_until()
    page.click('button:has-text("Resume now")')
    told(page, 'Notifications resumed')
    db.session.expire_all()
    assert not paused_until()


def test_a_window_keeps_the_keyboard_and_gives_it_back(visit):
    page = visit('/')
    opener = page.locator('button:has-text("Pause notifications")')
    opener.focus()
    page.keyboard.press('Enter')
    assert focused(page) == 'pauseMinutes'
    for key in ['Tab'] * 12 + ['Shift+Tab'] * 12:   # more than the window holds, forwards and backwards
        page.keyboard.press(key)
        assert focused(page, 'element => element === document.body || !!element.closest("#pauseModal")')
    page.keyboard.press('Escape')
    page.wait_for_selector('#pauseModal', state='hidden')
    assert focused(page, 'element => element.textContent.trim()') == 'Pause notifications'
    # A message shows above the window; a click beside the window closes it, a click on the message does not
    opener.click()
    page.click('#pauseModal .modal-body p')
    page.evaluate("toast.info('Over the window')")
    assert page.locator('#pauseModal .toast:visible').count() == 1
    page.mouse.click(10, 10)
    page.wait_for_selector('#pauseModal', state='hidden')


def test_run_now_and_the_switch_of_a_query(visit):
    """On the query Spare, which finds nothing."""
    page = visit('/')
    page.click('button[aria-label="Run query Spare"]')
    told(page, 'Done: 0 rows')
    for active, message in ((False, 'Query deactivated'), (True, 'Query activated')):
        page.click('tr:has-text("Spare") .btn-toggle')
        told(page, message)
        assert saved(MonitoredQuery, 3).is_active is active


def test_run_now_says_what_did_not_go_well(visit):
    page = visit('/queries/3')
    for outcome, messages in (
            # The source was read, but not all the notifications went out
            ({'status': 'success', 'rows_returned': 2, 'new_errors': 1, 'error_message': 'Teams ops: HTTP 500'},
             ['.toast-success:has-text("Done: 2 rows, 1 new error")', '.toast-warning:has-text("HTTP 500")']),
            ({'status': 'error', 'error_message': 'No such table'}, ['.toast-danger:has-text("No such table")']),
            ({'status': 'skipped', 'error_message': 'Already running'}, ['.toast-warning:has-text("Already")'])):
        with edges.checks(return_value=outcome):
            page.click('button:has-text("Run now")')
            for message in messages:
                page.wait_for_selector(message)
        page.wait_for_load_state('networkidle')
        page.reload()   # said only once
        assert page.locator('.toast').count() == 0


def test_a_button_while_errorengine_is_stopped(visit):
    """Each browser has its own words for it, and a reverse proxy answers with a page."""
    page = visit('/queries/3')
    for answer, message in ((lambda route: route.abort(), 'ErrorEngine does not answer. Check your network.'),
                            (lambda route: route.fulfill(status=502, content_type='text/html', body='<h1>502</h1>'),
                             'ErrorEngine does not answer (HTTP 502)')):
        page.route('**/api/queries/3/run', answer)
        page.click('button:has-text("Run now")')
        page.wait_for_selector(f'.toast:has-text("Error: {message}")')
        page.unroute('**/api/queries/3/run')
    assert all('Failed to load resource' in problem for problem in visit.problems)
    visit.problems.clear()


def test_what_the_pages_refresh_by_themselves(visit):
    """The queries that are not being checked. And a query that cannot read its source is not "all clear"."""
    page = visit('/')
    scheduler._due_since[1] = get_utc_now() - timedelta(minutes=10)
    page.evaluate('liveUpdates.check()')
    page.wait_for_selector('.notice-bar-danger:has-text("ErrorEngine is not checking Late orders:")')
    scheduler._due_since.clear()
    page.evaluate('liveUpdates.check()')
    page.wait_for_selector('.notice-bar-danger', state='detached')
    for failures in (0, 3, 0):
        saved(MonitoredQuery, 3).consecutive_failures = failures
        db.session.commit()
        page = visit('/queries/3')
        page.wait_for_selector('#queryStatsContainer :text("Active errors")')
        assert page.locator('#queryStatsContainer .badge:has-text("all clear")').count() == (failures == 0)


def test_the_actions_of_an_error(visit):
    page = visit('/errors')
    for part in ('1', 'r1'):   # the other fields, the other recipients
        page.click(f'[aria-controls="error-details-{part}"]')
        assert page.get_attribute(f'[aria-controls="error-details-{part}"]', 'aria-expanded') == 'true'
        assert 'show' in page.get_attribute(f'#error-details-{part}', 'class')
    for path, button, message, state in (
            ('/errors', 'button[title^="Say who is working on it"]', 'Assigned to Bruno', 'assigned'),
            ('/errors?state=assigned', 'button:has-text("Unassign")', 'Error open again', None),
            ('/errors', 'button:has-text("Ignore")', 'Error ignored', 'ignored'),
            ('/errors?state=ignored', 'button:has-text("Stop ignoring")', 'Error open again', None)):
        page = visit(path)
        page.click(f'tr:has(#error-details-1) {button}')
        told(page, message)
        error = saved(ErrorRecord, 1)
        assert (error.state, error.assigned_to) == (state, 'Bruno' if state == 'assigned' else None)
    page, asked = visit('/queries/1'), []
    page.on('dialog', lambda dialog: asked.append(dialog.message))
    page.click('button[aria-label="Resolve error"] >> nth=0')
    told(page, 'Error marked as resolved')
    assert 'it comes back' in asked[0] and ErrorRecord.query.filter(ErrorRecord.resolved_at.isnot(None)).count() == 2


def test_a_filter_opens_its_page(server, visit):
    """
    With the keys, a choice goes through the ones before it: the page opens with Enter, or when the user leaves the
    filter.
    """
    page = visit('/logs')
    page.select_option('select[name="query_id"]', '1')
    page.wait_for_url('**query_id=1**')
    for key in ('Enter', 'Tab'):
        page.goto(server[1] + '/errors')
        page.focus('select[name="state"]')
        page.keyboard.press('ArrowDown')
        page.keyboard.press('ArrowDown')
        page.wait_for_timeout(200)
        assert page.url == server[1] + '/errors' and page.input_value('select[name="state"]') == 'ignored'
        page.keyboard.press(key)
        page.wait_for_url('**state=ignored**')


def test_the_statistics(visit):
    page = visit('/stats')
    page.wait_for_selector('#queryDetails tr[data-query-id="1"]')
    # The line of the highest number is at the top of the highest bar
    line, bar = page.evaluate("""['.timeline-grid', '.timeline-bar'].map(
        kind => Math.min(...[...document.querySelectorAll(kind)].map(each => each.getBoundingClientRect().top)))""")
    assert abs(line - bar) < 2
    page.select_option('#queryFilter', '1')
    page.wait_for_url('**query_id=1**')
    assert 'row-selected' in page.get_attribute('#queryDetails tr[data-query-id="1"]', 'class')
    page.click('#queryDetails tr[data-query-id="1"] td:nth-child(3)')
    assert page.input_value('#queryFilter') == ''
    page = visit('/queries/1')
    page.click('#queryStatsContainer a')
    page.wait_for_url('**/stats?query_id=1')


def test_the_menu_of_a_narrow_window(server, visit):
    page = visit('/')
    page.set_viewport_size({'width': 390, 'height': 800})
    menu = page.locator('.sidebar-toggle')
    menu.click()
    assert page.locator('.sidebar.open').count() == 1 and menu.get_attribute('aria-expanded') == 'true'
    page.mouse.click(380, 400)   # beside the menu
    page.wait_for_selector('.sidebar:not(.open)', state='attached')
    assert menu.get_attribute('aria-expanded') == 'false'
    # With the keys: when the menu is closed its links cannot be reached, when it is open the rest of the page cannot,
    # and Esc closes it
    page.goto(server[1] + '/')
    page.keyboard.press('Tab')
    assert focused(page, 'element => element.className') == 'sidebar-toggle'
    page.keyboard.press('Tab')
    assert not focused(page, 'element => !!element.closest(".sidebar")')
    page.keyboard.press('Shift+Tab')
    page.keyboard.press('Enter')
    page.wait_for_selector('.sidebar.open .nav-link')
    for _ in range(14):   # more than the menu holds
        page.keyboard.press('Tab')
        assert not focused(page, 'element => !!element.closest(".main-content")')
    page.keyboard.press('Escape')
    page.wait_for_selector('.sidebar:not(.open)', state='attached')
    assert focused(page, 'element => element.className') == 'sidebar-toggle'


def test_the_pages_fit_their_window(server, visit):
    """
    The buttons of a row stay at the right edge of its table and, on a phone, in the card that each row becomes. There a
    name of ninety characters without a space, in an address and in an error too, does not widen the page. No value is
    squeezed into a column of a few letters.
    """
    buttons = {'/': 'button[aria-label="Run query Late orders"]', '/errors': 'button:has-text("Resolve") >> nth=0',
               '/queries/1': 'button[aria-label="Resolve error"] >> nth=0',
               '/connections': 'button[title="Test connection"] >> nth=0',
               '/channels': 'button[title="Test channel"] >> nth=0'}
    page = visit('/')

    def fits(width, *paths):
        page.set_viewport_size({'width': width, 'height': 800})
        for path in paths:
            page.goto(server[1] + path)
            page.wait_for_load_state('networkidle')
            assert page.evaluate('document.documentElement.scrollWidth') <= width, (path, width)
            assert page.evaluate("""[...document.querySelectorAll('td')].filter(cell => {
                const text = document.createRange();
                text.selectNodeContents(cell);
                const {width, height} = text.getBoundingClientRect();
                return height > 100 && height > 3 * width;
            }).map(cell => cell.innerText)""") == [], (path, width)
            if path in buttons:
                box = page.locator(buttons[path]).bounding_box()
                assert 0 <= box['x'] and box['x'] + box['width'] <= width, (path, width, box)
    connection = DatabaseConnection(name='Production ERP', db_type='ibmi', host='erp-db.example.com')
    db.session.add(connection)
    db.session.commit()
    fits(1366, *buttons)
    fits(1024, *buttons)
    fits(800, '/settings')
    name = 'BLOCKED_ORDERS_' * 6
    channel = NotificationChannel(name=name, channel_type='slack', is_active=True, config='{}')
    long = make_query(name, description=name, tags=name, source_type='http', key_fields=name, consecutive_failures=3,
                      last_failure_message=name, routing_enabled=True, channels=[channel],
                      rules=[(f'{name}@example.com', [])])
    long.set_source_config({'url': f'http://127.0.0.1:9/{name}', 'method': 'GET'})
    db.session.add(ErrorRecord(query_id=long.id, error_hash='long', error_data=json.dumps({name: name})))
    db.session.commit()
    fits(390, *buttons, '/queries', f'/queries/{long.id}', f'/queries/{long.id}/edit', '/stats', '/logs', '/settings')
    # On a phone: the names of the columns beside the values, the queries before the numbers
    page.goto(server[1] + '/')
    assert page.locator('.table-cards thead').is_hidden()
    assert page.locator('.dashboard-queries').bounding_box()['y'] < page.locator('.stat-card').first.bounding_box()['y']
    db.session.delete(long)
    db.session.delete(connection)
    db.session.commit()


def test_the_clock_of_the_menu_is_the_one_of_errorengine(server, visit, monkeypatch):
    """Not that of the browser: the dates and the schedules of the pages are not in its time zone."""
    monkeypatch.setitem(server[0].config, 'TIMEZONE', 'Asia/Kathmandu')   # 5 hours and 45 minutes ahead of UTC
    page = visit('/queries/new')
    now = get_local_now()
    assert page.inner_text('#currentTime')[-5:] in (f'{now:%H:%M}', f'{now - timedelta(minutes=1):%H:%M}')
    assert page.inner_text('label[for="schedule_reference_time"]') == 'First run at (Asia/Kathmandu)'


class TestWhatWasTyped:
    """It is still there when the session ends, except for the passwords."""

    @pytest.mark.parametrize('found_out', [lambda page: page.evaluate('liveUpdates.check()'),
                                           lambda page: page.click('button:has-text("Test query")'),
                                           lambda page: page.click('#queryForm button[type="submit"]')])
    def test_after_the_sign_in(self, server, alone, found_out):
        """
        Whatever finds out that the session has ended: the refresh of the page, a button, or the form when it is sent.
        """
        page, form = alone, server[1] + '/queries/1/edit'
        page.goto(form)
        page.fill('#name', 'Half written')
        page.select_option('#source_type', 'http')
        page.fill('#source_url', 'http://127.0.0.1:9/half')
        page.fill('#source_auth_token', 'half-secret')
        page.select_option('#source_type', 'database')
        page.fill('#sql_query', 'SELECT id AS ID\nFROM orders')
        page.uncheck('#is_active')
        page.click('.day-picker-btn[data-day="7"]')
        page.context.clear_cookies()
        found_out(page)
        page.wait_for_selector('#draftKept:visible')
        assert 'half-secret' not in page.evaluate('JSON.stringify(sessionStorage)')
        sign_in(page)
        page.wait_for_url(form)
        page.wait_for_selector('.alert-info:has-text("Type passwords, tokens and headers again")')
        for field, value in (('name', 'Half written'), ('sql_query', 'SELECT id AS ID\nFROM orders'),
                             ('source_url', 'http://127.0.0.1:9/half'), ('schedule_days', '1,2,3,4,5,6'),
                             ('source_auth_token', '')):
            assert page.input_value(f'#{field}') == value
        assert not page.is_checked('#is_active')
        # Only once: opened again, the page shows the query as saved
        page.goto(form)
        assert page.input_value('#name') == 'Late orders' and page.locator('text=What you typed').count() == 0

    def test_signed_in_again_in_another_tab(self, server, alone):
        """What this page sends is refused once, and nothing typed in it is lost."""
        other = alone.context.new_page()
        alone.goto(server[1] + '/queries/1/edit')
        for button in ('#queryForm button[type="submit"]', 'button:has-text("Test query")'):
            alone.fill('#name', f'With {button[1:10]}')
            alone.context.clear_cookies()
            other.goto(server[1] + '/login')
            sign_in(other)
            other.wait_for_url(server[1] + '/')
            alone.click(button)
            alone.wait_for_selector(':is(.alert, .toast):has-text("The page was out of date and has been reloaded")')
            assert alone.input_value('#name') == f'With {button[1:10]}'

    def test_only_where_it_was_lost(self, server, alone):
        """Not in the form of another page, nor in one that the server refused, which comes back as it was sent."""
        alone.goto(server[1] + '/queries/1/edit')
        alone.fill('#name', 'Half written')
        alone.evaluate('draft.keep()')
        alone.goto(server[1] + '/connections/new')
        assert alone.input_value('#name') == ''
        alone.goto(server[1] + '/queries/3/edit')
        alone.fill('#name', 'Refused')
        alone.fill('#schedule_end_time', '09:00')
        alone.fill('#schedule_reference_time', '10:00')
        alone.click('#queryForm button[type="submit"]')
        alone.wait_for_selector('.alert:has-text("First run at: before the end of the time window")')
        assert alone.input_value('#name') == 'Refused' and alone.locator('text=What you typed').count() == 0


def test_settings_connections_and_channels(visit):
    page = visit('/settings')
    assert page.inner_text('#cleanupStats').count('Retention: 1 day\n') == 2
    page.fill('#testEmailRecipient', 'me@example.com')
    page.click('#testEmailBtn')
    page.wait_for_selector('.toast')
    page.click('button:has-text("cleanup")')
    told(page, 'Cleanup done')
    page = visit('/connections')
    page.click('button[title="Test connection"] >> nth=0')
    told(page, 'Connection successful')
    page = visit('/channels')
    page.click('button[title="Test channel"] >> nth=0')
    told(page, 'Error')
    # A long error stays inside its message, with the button that closes it
    close, message = page.evaluate("""['.toast-danger .toast-close', '.toast-danger'].map(
        part => document.querySelector(part).getBoundingClientRect().right)""")
    assert close < message


def test_the_connection_form(visit, monkeypatch):
    monkeypatch.setattr(ALL_DRIVERS['ibmi'], 'needs', lambda: ['Java 11 or later'])
    page = visit('/connections/new')
    # Each type shows its fields, and what this computer still needs for it
    for db_type, network, port, needs in (('sqlite', False, False, 0), ('ibmi', True, False, 1),
                                          ('postgres', True, True, 0)):
        page.select_option('#db_type', db_type)
        assert (page.is_visible('#networkFields'), page.is_visible('#portField')) == (network, port)
        assert page.locator('[data-needs-of]:visible').count() == needs
    assert page.get_attribute('#port', 'placeholder') == 'Default: 5432'
    page = visit('/connections/1/edit')
    page.click('button:has-text("Test connection")')
    page.wait_for_selector('#testResult .alert-success')


def test_the_channel_form(visit):
    page = visit('/channels/new')
    for kind in ('telegram', 'teams', 'slack', 'webhook'):
        page.select_option('#channel_type', kind)
        assert page.is_visible(f'#config-{kind}') and page.locator('[id^="config-"]:visible').count() == 1
    page = visit('/channels/1/edit')
    page.click('button:has-text("Send test")')
    page.wait_for_selector('#testResult .alert-danger')


class TestTheQueryForm:

    def test_the_test_of_a_query(self, visit):
        page = visit('/queries/new')

        def test(sql, shows, **fields):
            page.fill('#sql_query', sql)
            for name, value in fields.items():
                page.fill(f'#{name}', value)
            page.click('button:has-text("Test query")')
            page.wait_for_selector(shows)
        page.select_option('#db_connection_id', '1')
        test('SELECT id AS ID FROM orders', '#testResults .alert-success')
        test('SELECT id AS ID, status AS STATUS FROM orders', '#testResults .alert-warning:has-text("2 rows are 1 '
             'error: those with the same status count as one.")', key_fields='status')
        test('DELETE FROM orders', '#testResults .alert-danger:has-text("DELETE")')
        # Where the connection allows it, the page asks each time before it runs the statement. Esc means no
        page.select_option('#db_connection_id', '2')
        test('UPDATE orders SET status = status', '#sqlWarningModal[open]')
        page.click('#sqlWarningModal button:has-text("I know what")')
        page.wait_for_selector('#testResults .alert-success')
        page.click('button:has-text("Test query")')
        page.wait_for_selector('#sqlWarningModal[open]')
        page.keyboard.press('Escape')
        page.wait_for_selector('#sqlWarningModal', state='hidden')
        assert not page.is_visible('#testResults')
        page.fill('#sampleEmailRecipients', 'me@example.com')
        page.press('#sampleEmailRecipients', 'Enter')
        page.wait_for_selector('#sampleEmailResult .alert')

    def test_the_test_of_an_http_source(self, visit):
        rows = [{'id': 1, 'state': 'late', 'lines': [1, 2]}, {'id': 1}]
        page = visit('/queries/new')
        page.select_option('#source_type', 'http')
        assert page.is_visible('#source-http') and not page.is_visible('#source-database')
        with edges.http_request(side_effect=lambda **sent: edges.answer(rows)) as request:
            for address, key_fields, shows in (
                    ('https://api.example.com/items', 'id, no', '.alert-warning:has-text("not among the columns: no")'),
                    ('https://api.example.com/items', 'id', '.alert-warning:has-text("2 rows are 1 error")'),
                    ('api.example.com', 'id', '.alert-danger:has-text("URL: an address that starts with")')):
                page.fill('#source_url', address)
                page.fill('#key_fields', key_fields)
                page.click('button:has-text("Test source")')
                page.wait_for_selector(f'#sourceTestResults {shows}')
                # A row without a field that others have, and a list inside a row
                assert 'danger' in shows or page.inner_text('#sourceTestResults tbody').split() == [
                    '1', 'late', '[1,2]', '1', 'NULL', 'NULL']
            # For a saved query, with the token that the form does not show
            page = visit('/queries/2/edit')
            page.click('button:has-text("Test source")')
            page.wait_for_selector('#sourceTestResults .alert-success')
        assert request.call_args.kwargs['headers']['Authorization'] == 'Bearer saved-token'

    def test_what_is_wrong_with_a_field_shows_below_it(self, visit):
        page = visit('/queries/new')
        page.fill('#check_interval_value', '300')
        page.select_option('#check_interval_unit', 'hours')
        assert page.input_value('#check_interval_value') == '24'
        page.fill('#check_interval_value', '0')
        page.press('#check_interval_value', 'Tab')
        assert page.inner_text('#check_interval_value-error') == 'Minimum value: 1'
        page.fill('#check_interval_value', '15')
        page.fill('#name', 'ab')
        page.fill('#email_recipients', 'ops@example.com, ops')
        page.click('#queryForm button[type="submit"]')
        told(page, 'Please fix the errors')
        assert page.inner_text('#name-error') == 'Minimum 3 characters'
        assert page.inner_text('#email_recipients-error') == 'Invalid email: ops'
        # Screen readers read it with the field, after its help
        assert page.get_attribute('#name', 'aria-describedby') == 'nameHelp name-error'
        page.fill('#name', 'Orders')
        page.wait_for_selector('#name-error', state='detached')
        assert page.get_attribute('#name', 'aria-describedby') == 'nameHelp'
        monday = page.locator('.day-picker-btn').first
        monday.click()
        assert monday.get_attribute('aria-pressed') == 'false' and page.input_value('#schedule_days') == '2,3,4,5,6,7'

    def test_the_routing_rules(self, visit):
        page = visit('/queries/1/edit')
        page.click('button[aria-label="Edit rule"]')
        page.wait_for_selector('#ruleModal[open]')
        assert page.input_value('#ruleName') == 'Rule 0'
        page.click('#ruleModal button:has-text("Add")')
        # The fields that the conditions suggest, asked once for all of them
        assert page.locator('datalist').count() == 1 and page.locator('#fieldsList option').count() > 0
        page.click('#conditionsContainer .condition-row >> nth=1 >> button[aria-label="Remove condition"]')
        assert page.locator('#conditionsContainer .condition-row').count() == 1
        page.fill('#ruleName', 'Warehouse north')
        page.click('#ruleModal button:has-text("Save rule")')
        page.wait_for_selector('#routingRulesContainer :text("Warehouse north")')
        rule = saved(RoutingRule, 1)
        assert (rule.recipients, rule.is_active, rule.conditions[0].value) == ('wh@example.com', True, 'late')
        page.click('button:has-text("Active errors")')
        page.wait_for_selector('#routingTestResults *')
        page.click('button[aria-label="Delete rule"]')
        page.wait_for_selector('#noRulesMessage', state='visible')
        assert saved(RoutingRule, 1) is None
        # Saving with no day ticked asks first
        page.evaluate("document.getElementById('schedule_days').value = ''")
        page.click('#queryForm button[type="submit"]')
        page.wait_for_selector('#noDaysModal[open]')


def test_the_default_email_is_as_wide_as_a_phone(server, chromium):
    """Eight columns: a table on a computer, and on a phone each error as a list of its fields."""
    columns = [f'COLUMN_{i}' for i in range(8)]
    rows = [{column: f'value {row} of {column}' for column in columns} for row in range(3)]
    page = chromium.new_page(viewport={'width': 1200, 'height': 800})
    page.set_content(email_service.render_notification(MonitoredQuery(name='Late orders'), rows, columns)[0])
    assert page.is_visible('.names th >> nth=0') and page.locator('.name:visible').count() == 0
    page.set_viewport_size({'width': 390, 'height': 800})
    assert page.evaluate('document.documentElement.scrollWidth') <= 390
    assert not page.is_visible('.names th >> nth=0')
    assert page.inner_text('.errors td >> nth=1') == 'COLUMN_1: value 0 of COLUMN_1'
    page.close()
