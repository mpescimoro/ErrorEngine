"""
The pages in a real browser, Chromium through Playwright, signed in through the sign-in page: each page opens with
no error in the console, and the buttons, menus and fields that run JavaScript do what they did, under the
Content-Security-Policy of the app, which allows only its files: a script or a style written in the HTML is refused
and shows in the console. Skipped where Playwright or its browser is missing; the CI installs both in a job of its
own, which sets TEST_BROWSER=required: there a missing one fails.
"""
import json
import os
import sqlite3
import threading
from datetime import timedelta

import pytest
from werkzeug.security import generate_password_hash

from errorengine.app import CONTENT_SECURITY_POLICY
from errorengine.models import (db, DatabaseConnection, EmailLog, ErrorRecord, MonitoredQuery, NotificationChannel,
                                NotificationPause, QueryLog, RoutingCondition, RoutingRule)
from errorengine.sources.db_drivers import ALL_DRIVERS
from errorengine.utils import get_utc_now

REQUIRED = os.environ.get('TEST_BROWSER') == 'required'
if REQUIRED:
    from playwright import sync_api
else:
    sync_api = pytest.importorskip('playwright.sync_api', reason='Playwright is not installed')

PASSWORD = 'browser-pass'
PAGES = ['/', '/queries', '/queries/new', '/queries/1', '/queries/1/edit', '/queries/2', '/queries/2/edit', '/errors',
         '/errors?state=assigned', '/logs', '/stats', '/settings', '/connections', '/connections/new',
         '/connections/1/edit', '/channels', '/channels/new', '/channels/1/edit', '/channels/2/edit']


@pytest.fixture(scope='module')
def server(tmp_path_factory):
    """ErrorEngine on a database file with a little of everything, served on a free port."""
    from errorengine import config
    from werkzeug.serving import make_server
    from errorengine.app import create_app
    folder = tmp_path_factory.mktemp('browser')
    source = folder / 'source.db'
    connection = sqlite3.connect(source)
    with connection:
        connection.execute('CREATE TABLE orders (id INTEGER, status TEXT)')
        connection.executemany('INSERT INTO orders VALUES (?, ?)', [(1, 'late'), (2, 'late')])
    connection.close()
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(config.TestingConfig, 'SQLALCHEMY_DATABASE_URI',
                      f"sqlite:///{(folder / 'errorengine.db').as_posix()}")
        app = create_app('testing')
    app.config.update(LOGIN_DISABLED=False, LOGIN_USERNAME='admin',
                      LOGIN_PASSWORD_HASH=generate_password_hash(PASSWORD, method='pbkdf2:sha256:1000'))
    with app.app_context():
        db.create_all()
        local = DatabaseConnection(name='Local', db_type='sqlite', database=str(source), is_active=True)
        db.session.add(local)
        db.session.add(DatabaseConnection(name='Writable', db_type='sqlite', database=str(source), is_active=True,
                                          allow_writes=True))
        channels = []
        for kind, settings in (('webhook', {'url': 'http://127.0.0.1:9/hook', 'method': 'POST'}),
                               ('telegram', {'bot_token': '1:x', 'chat_id': '-1'}),
                               ('teams', {'webhook_url': 'http://127.0.0.1:9/teams'}),
                               ('slack', {'webhook_url': 'http://127.0.0.1:9/slack'})):
            channel = NotificationChannel(name=f'{kind.title()} ops', channel_type=kind, is_active=True)
            channel.set_config(settings)
            channels.append(channel)
        db.session.add_all(channels)
        db.session.flush()
        query = MonitoredQuery(name='Late orders', source_type='database', db_connection_id=local.id,
                               sql_query="SELECT id AS ID, status AS STATUS FROM orders WHERE status = 'late'",
                               key_fields='ID', email_recipients='ops@example.com', check_interval_minutes=15,
                               is_active=True, routing_enabled=True)
        query.notification_channels.extend(channels[:2])
        db.session.add(query)
        tickets = MonitoredQuery(name='Tickets', source_type='http', key_fields='ID', check_interval_minutes=30,
                                 is_active=False)
        tickets.set_source_config({'url': 'http://127.0.0.1:9/rows', 'method': 'GET'})
        db.session.add(tickets)
        db.session.add(MonitoredQuery(name='Spare', source_type='database', db_connection_id=local.id,
                                      sql_query='SELECT id AS ID FROM orders WHERE 1 = 0', key_fields='ID',
                                      check_interval_minutes=60, is_active=True))
        db.session.flush()
        rule = RoutingRule(query_id=query.id, name='Warehouse', recipients='wh@example.com', priority=0,
                           is_active=True, condition_logic='OR')
        db.session.add(rule)
        db.session.flush()
        db.session.add(RoutingCondition(rule_id=rule.id, field_name='STATUS', operator='equals', value='late'))
        now = get_utc_now()
        many = json.dumps([f'person{i}@example.com' for i in range(6)])
        db.session.add_all([
            ErrorRecord(query_id=query.id, error_hash='a1', error_data=json.dumps({f'F{i}': i for i in range(6)}),
                        first_seen_at=now - timedelta(hours=3), notified_to=many),
            ErrorRecord(query_id=query.id, error_hash='a2', error_data=json.dumps({'ID': 2}), first_seen_at=now),
            ErrorRecord(query_id=query.id, error_hash='a3', error_data=json.dumps({'ID': 3}), first_seen_at=now,
                        state='assigned', assigned_to='Anna'),
            ErrorRecord(query_id=query.id, error_hash='a4', error_data=json.dumps({'ID': 4}),
                        first_seen_at=now - timedelta(days=2), resolved_at=now - timedelta(days=1)),
            QueryLog(query_id=query.id, status='success', rows_returned=2, new_errors=2),
            EmailLog(query_id=query.id, recipients='ops@example.com', subject='Late orders', status='sent',
                     error_count=2)])
        db.session.commit()
    httpd = make_server('127.0.0.1', 0, app, threaded=True)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    yield app, f'http://127.0.0.1:{httpd.server_port}'
    httpd.shutdown()
    with app.app_context():
        db.session.remove()
        db.engine.dispose()


@pytest.fixture(scope='module')
def chromium():
    with sync_api.sync_playwright() as playwright:
        try:
            chromium = playwright.chromium.launch(executable_path=os.environ.get('CHROMIUM_PATH') or None)
        except Exception as exc:  # the package without its browser
            if REQUIRED:
                raise
            pytest.skip(f'Chromium does not start: {str(exc).splitlines()[0]}')
        yield chromium
        chromium.close()


@pytest.fixture(scope='module')
def browser(server, chromium):
    """The browser of a person signed in through the sign-in page, as anyone opens the pages."""
    app, base = server
    context = chromium.new_context(viewport={'width': 1400, 'height': 1000})
    page = context.new_page()
    page.goto(base + '/login')
    page.fill('input[name="username"]', 'admin')
    page.fill('input[name="password"]', PASSWORD)
    page.click('button[type="submit"]')
    page.wait_for_url(base + '/')
    page.close()
    yield context
    context.close()


class Page:
    """A page of ErrorEngine with what goes wrong in it: errors of its scripts and of the console."""

    def __init__(self, browser, base, path, script=None):
        self.problems = []
        self.page = browser.new_page()
        self.page.set_default_timeout(5000)
        self.page.on('pageerror', lambda error: self.problems.append(f'script: {error}'))
        self.page.on('console', lambda message: message.type == 'error' and self.problems.append(
            f'console: {message.text}'))
        # Confirmations and the name of who is on an error: answered as a person would
        self.page.on('dialog', lambda dialog: dialog.accept('Bruno') if dialog.type == 'prompt' else dialog.accept())
        if script:  # before the scripts of the page, as a setting of the browser
            self.page.add_init_script(script)
        self.base = base
        response = self.page.goto(base + path)
        assert response.headers.get('content-security-policy') == CONTENT_SECURITY_POLICY
        self.page.wait_for_load_state('networkidle')

    def toast(self, text):
        self.page.wait_for_selector(f'.toast:has-text("{text}")', timeout=5000)

    def reloaded(self):
        """After the page reloads itself, as many actions do."""
        self.page.wait_for_event('load', timeout=5000)
        self.page.wait_for_load_state('networkidle')

    def close(self):
        self.page.close()
        assert self.problems == []


def paused(app):
    with app.app_context():
        db.session.expire_all()
        return NotificationPause.query.filter(NotificationPause.until > get_utc_now()).count() == 1


def state(app, model, ident):
    with app.app_context():
        db.session.expire_all()
        return db.session.get(model, ident)


@pytest.mark.parametrize('path', PAGES)
def test_every_page_opens_without_errors(server, browser, path):
    app, base = server
    Page(browser, base, path).close()


def test_the_sign_in_page(server, chromium):
    """
    Signed out. Its script comes from its file: with ERRORENGINE_HTTPS, the notice that the browser drops the Secure
    cookie over plain http, hidden on 127.0.0.1, which counts as secure; without it, no notice and no error either.
    """
    app, base = server
    plain_http = "Object.defineProperty(window, 'isSecureContext', {value: false})"
    https = app.config['HTTPS']
    app.config['HTTPS'] = True
    signed_out = chromium.new_context()
    try:
        page = Page(signed_out, base, '/login')
        loaded = page.page.evaluate("performance.getEntriesByType('resource').map(e => e.name)")
        assert base + '/static/js/pages/login.js' in loaded
        assert page.page.locator('#httpsOnly').count() == 1 and page.page.is_hidden('#httpsOnly')
        page.close()
        page = Page(signed_out, base, '/login', script=plain_http)
        assert page.page.is_visible('#httpsOnly')
        page.close()
        app.config['HTTPS'] = False
        page = Page(signed_out, base, '/login', script=plain_http)
        assert page.page.locator('#httpsOnly').count() == 0
        page.close()
    finally:
        app.config['HTTPS'] = https
        signed_out.close()


def test_the_pause_of_the_notifications(server, browser):
    app, base = server
    page = Page(browser, base, '/')
    page.page.click('button:has-text("Pause")')
    assert page.page.is_visible('#pauseModal')
    page.page.click('#pauseModal [aria-label="Close"]')
    page.page.wait_for_selector('#pauseModal', state='hidden')
    page.page.click('button:has-text("Pause")')
    page.page.click('#pauseModal .btn-primary')
    page.reloaded()
    assert paused(app)
    page.page.click('button:has-text("Resume now")')
    page.reloaded()
    assert not paused(app)
    page.close()


def test_run_now_and_the_switch_of_a_query(server, browser):
    """On Spare, which finds nothing: the errors of the other tests stay as they are."""
    app, base = server
    for path, button in (('/', 'button[aria-label="Run query Spare"]'),
                         ('/queries', 'button[aria-label="Run query Spare"]'),
                         ('/queries/3', 'button:has-text("Run now")')):
        page = Page(browser, base, path)
        page.page.click(button)
        page.toast('Done: 0 rows')
        page.reloaded()
        page.close()
    for path, button in (('/', 'tr:has-text("Spare") .btn-toggle'),
                         ('/queries/3', 'button:has-text("Deactivate"), button:has-text("Activate")')):
        page = Page(browser, base, path)
        before = state(app, MonitoredQuery, 3).is_active
        page.page.click(button)
        page.reloaded()
        assert state(app, MonitoredQuery, 3).is_active is (not before)
        page.close()


def test_the_bar_of_the_queries_that_are_not_checked(server, browser):
    """It comes and goes with the refresh of the pages."""
    from errorengine import scheduler
    app, base = server
    page = Page(browser, base, '/')
    assert page.page.locator('.notice-bar-danger').count() == 0
    scheduler._due_since[1] = get_utc_now() - timedelta(minutes=10)
    page.page.evaluate('liveUpdates.check()')
    page.page.wait_for_selector('.notice-bar-danger:has-text("ErrorEngine is not checking Late orders:")')
    scheduler._due_since.clear()
    page.page.evaluate('liveUpdates.check()')
    page.page.wait_for_selector('.notice-bar-danger', state='detached')
    page.close()


def test_the_actions_of_an_error(server, browser):
    app, base = server
    page = Page(browser, base, '/errors')
    page.page.click('[aria-controls="error-details-1"]')
    assert page.page.get_attribute('[aria-controls="error-details-1"]', 'aria-expanded') == 'true'
    assert 'show' in page.page.get_attribute('#error-details-1', 'class')
    page.page.click('[aria-controls="error-details-r1"]')
    assert 'show' in page.page.get_attribute('#error-details-r1', 'class')
    page.page.click('tr:has(#error-details-1) button[title^="Who is on it"]')
    page.reloaded()
    assert (state(app, ErrorRecord, 1).state, state(app, ErrorRecord, 1).assigned_to) == ('assigned', 'Bruno')
    page.close()
    page = Page(browser, base, '/errors?state=assigned')
    page.page.click('tr:has-text("Bruno") button:has-text("Unassign")')
    page.reloaded()
    assert state(app, ErrorRecord, 1).state is None
    page.close()
    page = Page(browser, base, '/errors')
    page.page.click('tr:has(#error-details-1) button:has-text("Ignore")')
    page.reloaded()
    assert state(app, ErrorRecord, 1).state == 'ignored'
    page.close()
    page = Page(browser, base, '/errors?state=ignored')
    page.page.click('button:has-text("Stop ignoring")')
    page.reloaded()
    assert state(app, ErrorRecord, 1).state is None
    page.close()
    page = Page(browser, base, '/queries/1')
    page.page.click('[aria-controls="error-details-1"]')
    assert 'show' in page.page.get_attribute('#error-details-1', 'class')
    page.page.click('button[aria-label="Resolve error"] >> nth=0')
    page.reloaded()
    with app.app_context():
        assert ErrorRecord.query.filter(ErrorRecord.resolved_at.isnot(None)).count() == 2
    page.close()


def test_the_filters_of_errors_and_logs(server, browser):
    app, base = server
    page = Page(browser, base, '/errors')
    page.page.select_option('select[name="query_id"]', '1')
    page.page.wait_for_url('**query_id=1**')
    page.page.select_option('select[name="state"]', 'assigned')
    page.page.wait_for_url('**state=assigned**')
    page.close()
    page = Page(browser, base, '/logs')
    page.page.select_option('select[name="query_id"]', '1')
    page.page.wait_for_url('**query_id=1**')
    page.close()


def test_the_statistics(server, browser):
    app, base = server
    page = Page(browser, base, '/stats')
    page.page.wait_for_selector('#queryDetails tr[data-query-id="1"]')
    page.page.select_option('#queryFilter', '1')
    page.page.wait_for_url('**query_id=1**')
    assert 'row-selected' in page.page.get_attribute('#queryDetails tr[data-query-id="1"]', 'class')
    page.page.click('#queryDetails tr[data-query-id="1"] td:nth-child(3)')
    assert page.page.input_value('#queryFilter') == ''
    page.page.select_option('#periodFilter', '30')
    page.page.wait_for_load_state('networkidle')
    assert page.page.inner_text('#statPeriod').strip() != ''
    page.close()
    page = Page(browser, base, '/queries/1')
    page.page.wait_for_selector('#queryStatsContainer :text("Errors (last 30 days)")')
    page.page.click('#queryStatsContainer a')
    page.page.wait_for_url('**/stats?query_id=1')
    page.close()


def test_the_menu_of_a_narrow_window(server, browser):
    app, base = server
    page = Page(browser, base, '/')
    page.page.set_viewport_size({'width': 390, 'height': 800})
    menu = page.page.locator('.sidebar-toggle')
    assert menu.get_attribute('aria-expanded') == 'false'
    menu.click()
    assert page.page.locator('.sidebar.open').count() == 1 and menu.get_attribute('aria-expanded') == 'true'
    page.page.mouse.click(380, 400)   # beside the menu
    page.page.wait_for_selector('.sidebar:not(.open)', state='attached')
    assert menu.get_attribute('aria-expanded') == 'false'
    page.close()


def test_settings(server, browser):
    app, base = server
    page = Page(browser, base, '/settings')
    page.page.fill('#testEmailRecipient', 'me@example.com')
    page.page.click('#testEmailBtn')
    page.page.wait_for_selector('.toast')
    page.page.click('button:has-text("cleanup")')
    page.toast('Cleanup done')
    # The messages come in the area the page has from the start, the one that screen readers follow
    assert page.page.locator('.toast-container').count() == 1
    page.close()


def test_the_lists_of_connections_and_channels(server, browser):
    app, base = server
    page = Page(browser, base, '/connections')
    page.page.click('button[title="Test connection"]')
    page.toast('Connection successful')
    page.close()
    page = Page(browser, base, '/channels')
    page.page.click('button[title="Test channel"] >> nth=0')
    page.toast('Error')
    # A long error stays inside its message, with the button that closes it
    assert page.page.evaluate("""() => {
        const right = selector => document.querySelector(selector).getBoundingClientRect().right;
        return right('.toast-danger .toast-close') < right('.toast-danger');
    }""")
    page.close()


def test_the_connection_form(server, browser, monkeypatch):
    app, base = server
    monkeypatch.setattr(ALL_DRIVERS['ibmi'], 'needs', lambda: ['Java 11 or later'])
    page = Page(browser, base, '/connections/new')
    page.page.select_option('#db_type', 'sqlite')
    assert not page.page.is_visible('#networkFields')
    assert page.page.inner_text('#databaseLabel').strip() != 'Database'
    page.page.select_option('#db_type', 'ibmi')
    assert page.page.is_visible('#networkFields') and not page.page.is_visible('#portField')
    # What this computer still needs: only under the type it is about
    assert 'needs Java 11 or later' in page.page.inner_text('[data-needs-of]:visible')
    page.page.select_option('#db_type', 'postgres')
    assert page.page.is_visible('#portField') and page.page.locator('[data-needs-of]:visible').count() == 0
    assert page.page.get_attribute('#port', 'placeholder') == 'Default: 5432'
    page.close()
    page = Page(browser, base, '/connections/1/edit')
    assert not page.page.is_visible('#networkFields')
    page.page.click('button:has-text("Test connection")')
    page.page.wait_for_selector('#testResult .alert-success')
    page.close()


def test_the_channel_form(server, browser):
    app, base = server
    page = Page(browser, base, '/channels/new')
    for kind in ('telegram', 'teams', 'slack', 'webhook'):
        page.page.select_option('#channel_type', kind)
        assert page.page.is_visible(f'#config-{kind}')
        assert page.page.locator('[id^="config-"]:visible').count() == 1
    page.close()
    page = Page(browser, base, '/channels/1/edit')
    assert page.page.is_visible('#config-webhook')
    page.page.click('button:has-text("Send test")')
    page.page.wait_for_selector('#testResult .alert-danger')
    page.close()


def test_the_query_form(server, browser):
    app, base = server
    page = Page(browser, base, '/queries/new')
    page.page.select_option('#source_type', 'http')
    assert page.page.is_visible('#source-http') and not page.page.is_visible('#source-database')
    page.page.select_option('#source_type', 'database')
    assert page.page.is_visible('#source-database')
    page.page.fill('#check_interval_value', '300')
    page.page.select_option('#check_interval_unit', 'hours')
    assert page.page.input_value('#check_interval_value') == '24'
    page.page.select_option('#db_connection_id', '1')
    page.page.fill('#sql_query', "SELECT id AS ID FROM orders")
    page.page.click('button:has-text("Test query")')
    page.page.wait_for_selector('#testResults .alert-success')
    page.page.fill('#sql_query', "SELECT id AS ID, status AS STATUS FROM orders")
    page.page.fill('#key_fields', 'status')
    page.page.click('button:has-text("Test query")')
    page.page.wait_for_selector('#testResults .alert-warning:has-text("2 rows are 1 error: those with the same status '
                                'count as one.")')
    page.page.fill('#sql_query', 'DELETE FROM orders')
    page.page.click('button:has-text("Test query")')
    page.page.wait_for_selector('#testResults .alert-danger:has-text("DELETE")')
    # Where the connection allows writes, the page asks before running it
    page.page.select_option('#db_connection_id', '2')
    page.page.click('button:has-text("Test query")')
    page.page.wait_for_selector('#sqlWarningModal.show')
    page.page.click('#sqlWarningModal button:has-text("Cancel")')
    page.page.wait_for_selector('#sqlWarningModal', state='hidden')
    page.page.fill('#sampleEmailRecipients', 'me@example.com')
    page.page.press('#sampleEmailRecipients', 'Enter')
    page.page.wait_for_selector('#sampleEmailResult .alert')
    page.close()


def test_what_is_wrong_with_a_field_shows_below_it(server, browser):
    app, base = server
    page = Page(browser, base, '/queries/new')
    page.page.fill('#check_interval_value', '0')
    page.page.press('#check_interval_value', 'Tab')
    # The unit, in the same group and with nothing wrong, leaves the message of the number
    page.page.press('#check_interval_unit', 'Tab')
    assert page.page.inner_text('#check_interval_value-error') == 'Minimum value: 1'
    page.page.fill('#check_interval_value', '15')
    page.page.wait_for_selector('#check_interval_value-error', state='detached')
    page.page.fill('#name', 'ab')
    page.page.fill('#email_recipients', 'ops@example.com, ops')
    page.page.click('#queryForm button[type="submit"]')
    page.toast('Please fix the errors')
    assert page.page.inner_text('#name-error') == 'Minimum 3 characters'
    assert page.page.inner_text('#email_recipients-error') == 'Invalid email: ops'
    # Read with the field, after its help
    assert page.page.get_attribute('#name', 'aria-describedby') == 'nameHelp name-error'
    page.page.fill('#name', 'Orders')
    page.page.wait_for_selector('#name-error', state='detached')
    assert page.page.get_attribute('#name', 'aria-describedby') == 'nameHelp'
    monday = page.page.locator('.day-picker-btn').first
    monday.click()
    assert monday.get_attribute('aria-pressed') == 'false' and page.page.input_value('#schedule_days') == '2,3,4,5,6,7'
    page.close()


def test_the_routing_rules_of_a_query(server, browser):
    app, base = server
    page = Page(browser, base, '/queries/1/edit')
    page.page.wait_for_selector('#routingRulesContainer .routing-rule')
    page.page.evaluate("""() => {
        const check = routingManager.checkChannels;
        window.checks = 0;
        routingManager.checkChannels = function() { window.checks++; check.call(this); };
    }""")
    page.page.click('button[aria-label="Edit rule"]')
    page.page.wait_for_selector('#ruleModal.show')
    assert page.page.input_value('#ruleName') == 'Warehouse'
    page.page.click('#ruleModal button:has-text("Add")')
    assert page.page.locator('#conditionsContainer .condition-row').count() == 2
    # The fields the conditions suggest, once for all of them
    assert page.page.locator('datalist').count() == 1 and page.page.locator('#fieldsList option').count() > 0
    page.page.click('#conditionsContainer .condition-row >> nth=1 >> button[aria-label="Remove condition"]')
    assert page.page.locator('#conditionsContainer .condition-row').count() == 1
    page.page.fill('#ruleName', 'Warehouse north')
    page.page.click('#ruleModal button:has-text("Save rule")')
    page.page.wait_for_selector('#routingRulesContainer :text("Warehouse north")')
    # The rules were read again: a change of the form is still looked at once
    page.page.evaluate('window.checks = 0')
    page.page.select_option('#routing_no_match_action', 'skip')
    assert page.page.evaluate('window.checks') == 1
    page.page.click('button:has-text("Add rule")')
    page.page.wait_for_selector('#ruleModal.show')
    page.page.click('#ruleModal button:has-text("Cancel")')
    page.page.wait_for_selector('#ruleModal', state='hidden')
    page.page.click('button:has-text("Active errors")')
    page.page.wait_for_selector('#routingTestResults *')
    page.page.click('button:has-text("Test these values")')
    page.page.click('button[aria-label="Delete rule"]')
    page.page.wait_for_selector('#noRulesMessage', state='visible')
    with app.app_context():
        assert RoutingRule.query.count() == 0
    # Saving with no day ticked asks first
    page.page.evaluate("document.getElementById('schedule_days').value = ''")
    page.page.click('#queryForm button[type="submit"]')
    page.page.wait_for_selector('#noDaysModal.show')
    page.page.click('#noDaysModal [aria-label="Close"]')
    page.close()


def test_a_long_name_does_not_widen_the_page(server, browser):
    """On a phone, with ninety characters and no blank in each name, in an address and in the error of a source."""
    app, base = server
    name = 'BLOCKED_ORDERS_' * 6
    with app.app_context():
        channel = NotificationChannel(name=name, channel_type='slack', is_active=True)
        channel.set_config({'webhook_url': 'http://127.0.0.1:9/slack'})
        query = MonitoredQuery(name=name, description=name, tags=name, source_type='http', key_fields=name,
                               is_active=True, consecutive_failures=3, last_failure_message=name, routing_enabled=True)
        query.set_source_config({'url': f'http://127.0.0.1:9/{name}', 'method': 'GET'})
        query.notification_channels.append(channel)
        db.session.add(query)
        db.session.flush()
        db.session.add_all([
            RoutingRule(query_id=query.id, name=name, recipients=f'{name}@example.com', is_active=True),
            ErrorRecord(query_id=query.id, error_hash='long', error_data=json.dumps({name: name}))])
        db.session.commit()
        paths = ['/', '/queries', f'/queries/{query.id}', f'/queries/{query.id}/edit', '/errors', '/logs', '/stats',
                 '/settings', '/channels']
    page = Page(browser, base, '/')
    page.page.set_viewport_size({'width': 390, 'height': 800})
    wide = []
    for path in paths:
        page.page.goto(base + path)
        page.page.wait_for_load_state('networkidle')
        if page.page.evaluate('document.documentElement.scrollWidth') > 390:
            wide.append(path)
    page.close()
    assert wide == []
