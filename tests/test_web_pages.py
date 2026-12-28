"""
Pages: dashboard order and counters, tag filter, query detail, deleting a query,
what a query form save keeps, empty values in the forms, Settings, statistics in local time.
"""
import json
import logging
import re
from datetime import timedelta
from functools import partial
from html.parser import HTMLParser
from pathlib import Path
from unittest.mock import patch

from errorengine import STATIC, TEMPLATES
from errorengine.models import (db, MonitoredQuery, ErrorRecord, EmailLog, DatabaseConnection, RoutingRule,
                                NotificationChannel)
from errorengine.utils import get_utc_now, get_local_now, local_day_start_utc, format_local
from errorengine.version import __version__
from tests import edges, helpers

make_query = partial(helpers.make_query, email_recipients='ops@x.it')

ROOT = Path(__file__).resolve().parent.parent


def add_errors(query, count, first_seen=None, resolved=False):
    for i in range(count):
        db.session.add(ErrorRecord(query_id=query.id, error_hash=f'{query.id}-{i}-{first_seen}',
                                   error_data=json.dumps({'ID': i}),
                                   first_seen_at=first_seen or get_utc_now(),
                                   resolved_at=get_utc_now() if resolved else None))
    db.session.commit()


class FormValues(HTMLParser):
    """Values a browser would submit for the form (inputs, textareas, selects)."""

    def __init__(self):
        super().__init__()
        self.values, self._textarea, self._select, self._option = {}, None, None, None

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        name = a.get('name')
        if tag == 'input' and name:
            kind = a.get('type', 'text')
            if kind in ('checkbox', 'radio'):
                if 'checked' in a:
                    self.values.setdefault(name, []).append(a.get('value', 'on'))
            elif kind not in ('submit', 'button'):
                self.values.setdefault(name, []).append(a.get('value', ''))
        elif tag == 'textarea' and name:
            self._textarea = name
            self.values.setdefault(name, []).append('')
        elif tag == 'select' and name:
            self._select = name
        elif tag == 'option' and self._select:
            if 'selected' in a or self._select not in self.values:
                self.values[self._select] = [a.get('value', '')]

    def handle_endtag(self, tag):
        if tag == 'textarea':
            self._textarea = None
        elif tag == 'select':
            self._select = None

    def handle_data(self, data):
        if self._textarea:
            self.values[self._textarea][-1] += data


# --- Dashboard ---

class TestDashboard:

    def test_problems_first(self, app, client):
        tomorrow = str(get_local_now().isoweekday() % 7 + 1)
        make_query('Gamma ok')
        add_errors(make_query('Alpha one error'), 1)
        add_errors(make_query('Beta three errors'), 3)
        make_query('Delta outside schedule', schedule_days=tomorrow)
        make_query('Epsilon inactive', is_active=False)
        make_query('Zeta failing', consecutive_failures=2, failing_since=get_utc_now(),
                   last_failure_message='no such table')

        html = client.get('/').get_data(as_text=True)
        order = ['Zeta failing', 'Beta three errors', 'Alpha one error', 'Gamma ok',
                 'Delta outside schedule', 'Epsilon inactive']
        positions = [html.index(name) for name in order]
        assert positions == sorted(positions)
        assert 'Failing since' in html

    def test_emails_sent_today_counts_sent_emails_from_local_midnight(self, app, client):
        app.config['TIMEZONE'] = 'Europe/Rome'
        query = make_query('Orders')
        midnight = local_day_start_utc()
        for minutes, status in ((20, 'sent'), (60, 'sent'), (-20, 'sent'), (30, 'failed')):
            db.session.add(EmailLog(query_id=query.id, sent_at=midnight + timedelta(minutes=minutes),
                                    recipients='ops@x.it', status=status))
        db.session.commit()

        html = client.get('/').get_data(as_text=True)
        card = html[html.index('Emails sent today'):]
        assert re.search(r'stat-value">\s*2\s*<', card)       # 00:20 and 01:00 local, not the failed one
        assert '1 failed' in card

    def test_switch_icons_instead_of_pause(self, app, client):
        make_query('On')
        make_query('Off', is_active=False)
        html = client.get('/').get_data(as_text=True)
        assert 'bi-toggle-on' in html and 'bi-toggle-off' in html
        assert 'bi-pause"' not in html


# --- Queries list ---

def test_tag_filter_is_exact(app, client):
    make_query('Production orders', tags='erp,prod')
    make_query('Pre-production orders', tags='erp,preprod')
    html = client.get('/queries?tag=prod').get_data(as_text=True)
    assert 'Production orders' in html
    assert 'Pre-production orders' not in html
    assert 'Pre-production orders' in client.get('/queries?tag=preprod').get_data(as_text=True)


# --- Query detail ---

class TestQueryDetail:

    def test_real_number_of_active_errors(self, app, client):
        query = make_query('Movements')
        add_errors(query, 120)
        html = client.get(f'/queries/{query.id}').get_data(as_text=True)
        assert re.search(r'stat-label">Active errors</div>\s*<div class="stat-value">120<', html)
        assert 'View all 120 errors' in html
        assert html.count('data-action="error-resolve"') == 10     # the 10 most recent on the page

    def test_no_empty_tag_badge(self, app, client):
        for tags in ('', None):
            query = make_query(f'No tags {tags!r}', tags=tags)
            html = client.get(f'/queries/{query.id}').get_data(as_text=True)
            assert '/queries?tag=' not in html

    def test_tags_link_to_the_filter(self, app, client):
        query = make_query('Tagged', tags='erp, prod')
        html = client.get(f'/queries/{query.id}').get_data(as_text=True)
        assert '/queries?tag=erp' in html and '/queries?tag=prod' in html

    def test_failing_query_badge(self, app, client):
        query = make_query('Shipments', consecutive_failures=3, failing_since=get_utc_now())
        html = client.get(f'/queries/{query.id}').get_data(as_text=True)
        title = html[html.index('<h1'):html.index('</h1>')]
        assert 'Failing' in title and 'badge-success' not in title

    def test_a_query_that_cannot_read_its_source_is_not_all_clear(self, app, client):
        """The errors it would find are not in the pages: they do not say that there are none."""
        failing, working = make_query('Shipments', consecutive_failures=3), make_query('Orders')
        html = client.get(f'/queries/{failing.id}').get_data(as_text=True)
        assert 'No active errors, but the source cannot be read' in html and ' data-failing>' in html
        html = client.get(f'/queries/{working.id}').get_data(as_text=True)
        assert 'No active errors right now' in html and ' data-failing>' not in html

    def test_activate_button_has_a_label(self, app, client):
        query = make_query('Orders')
        html = client.get(f'/queries/{query.id}').get_data(as_text=True)
        assert re.search(r'data-action="query-toggle" data-query-id="\d+">\s*<i class="bi bi-pause-circle"></i>\s*Deactivate',
                         html)

    def test_paused_rules_are_marked(self, app, client):
        query = make_query('Routed', routing_enabled=True)
        db.session.add(RoutingRule(query_id=query.id, name='Paused rule', recipients='a@x.it', is_active=False))
        db.session.commit()
        html = client.get(f'/queries/{query.id}').get_data(as_text=True)
        assert 'Paused' in html and '0 conditions' in html and '1 rule<' in html


# --- Errors, with sources that cannot be read ---

def test_errors_name_the_queries_that_cannot_read_their_source(app, client):
    orders = make_query('Orders')
    html = client.get('/errors').get_data(as_text=True)
    assert 'Great! There are no errors to resolve right now.' in html and 'alert-warning' not in html
    names = [make_query(f'Failing {i}', consecutive_failures=1).name for i in range(7)]
    make_query('Off', consecutive_failures=3, is_active=False)
    html = client.get('/errors').get_data(as_text=True)
    assert 'Great!' not in html and 'No errors in the sources that could be read.' in html
    said = ' '.join(re.search(r'(?s)<div class="alert alert-warning">(.*?)</div>\s*</div>', html)[1].split())
    assert '7 queries cannot read their source, and the errors they would find are not here:' in said
    assert re.findall(r'<a href="/queries/\d+">([^<]+)</a>', said) == names[:5] and 'and 2 more' in said
    # With errors in the list too; of one query, only about that one
    add_errors(orders, 1)
    assert '7 queries cannot read' in client.get('/errors').get_data(as_text=True)
    assert 'cannot read' not in client.get(f'/errors?query_id={orders.id}').get_data(as_text=True)
    html = client.get('/errors?query_id=2').get_data(as_text=True)
    assert '1 query cannot read its source, and the errors it would find are not here:' in html


# --- An address that does not open ---

def test_an_address_that_does_not_open_has_the_menu_to_go_on(app, client):
    for method, url, code, said in (('get', '/queries/99999', 404, 'This page does not exist.'),
                                    ('get', '/nothing-here', 404, 'This page does not exist.'),
                                    ('get', '/queries/1/delete', 405, 'The method is not allowed')):
        response = getattr(client, method)(url)
        html = response.get_data(as_text=True)
        assert response.status_code == code and said in html, url
        assert 'aria-label="Main menu"' in html and 'href="/errors"' in html, url
    assert 'POST' in response.headers['Allow']
    # A file of the pages that is not there: short, nobody opens it by hand
    assert 'Main menu' not in client.get('/static/none.css').get_data(as_text=True)


def test_a_failure_of_errorengine_opens_a_page_that_needs_nothing(app, client, monkeypatch):
    """What draws the menu may be what does not work, such as the database."""
    monkeypatch.setitem(app.config, 'PROPAGATE_EXCEPTIONS', False)
    with edges.scheduler_status(side_effect=OSError('disk full')):
        response = client.get('/settings')
    assert response.status_code == 500 and 'Main menu' not in response.get_data(as_text=True)


# --- Deleting a query ---

def test_delete_query_with_email_history(app, client):
    from sqlalchemy import event
    engine = db.engine

    @event.listens_for(engine, 'connect')
    def foreign_keys_on(dbapi_connection, record):
        dbapi_connection.execute('PRAGMA foreign_keys=ON')
    try:
        with engine.connect() as c:
            c.exec_driver_sql('PRAGMA foreign_keys=ON')
        query = make_query('Orders')
        db.session.add(EmailLog(query_id=query.id, recipients='ops@x.it', status='sent'))
        db.session.commit()
        db.session.execute(db.text('PRAGMA foreign_keys=ON'))
        response = client.post(f'/queries/{query.id}/delete')
        assert response.status_code == 302
        assert db.session.get(MonitoredQuery, query.id) is None
        log = EmailLog.query.one()
        assert log.query_id is None
    finally:
        event.remove(engine, 'connect', foreign_keys_on)


def test_a_deleted_channel_leaves_the_rules(app, client):
    """A later channel given the same number would be named by the rules otherwise."""
    old, kept = helpers.make_channel('Old room'), helpers.make_channel('Kept room')
    query = make_query('Orders', routing_enabled=True)
    query.routing_default_channel_ids = f'{old.id},{kept.id}'
    rule = RoutingRule(query_id=query.id, recipients='', channel_ids=f'{old.id},{kept.id}')
    db.session.add(rule)
    db.session.commit()
    assert client.post(f'/channels/{old.id}/delete').status_code == 302
    db.session.refresh(rule)
    assert rule.get_channel_ids() == [kept.id] and query.get_default_channel_ids() == [kept.id]


def test_every_type_of_channel_has_its_icon_and_color(app, client):
    """
    From _channel.html, on every page: the query form had no icon for Slack. The color is the one of the
    declaration, from the sheet /channel-types.css, which has a class for each type.
    """
    from errorengine.pages.routes.web import CHANNEL_TYPES
    for kind in CHANNEL_TYPES:
        helpers.make_channel(f'{kind} room', kind)
    query_form = client.get('/queries/new').get_data(as_text=True)
    shown = re.findall(r'<i class="bi (bi-[a-z-]+) kind-icon kind-(\w+)"></i>\s*<span[^>]*>(\w+) room</span>', query_form)
    assert sorted(kind for _, kind, room in shown if kind == room) == sorted(CHANNEL_TYPES)
    assert len({icon for icon, _, _ in shown}) == len(CHANNEL_TYPES)
    badges = re.findall(r'<span class="badge kind-badge kind-(\w+)"><i class="bi (bi-[a-z-]+)">',
                        client.get('/channels').get_data(as_text=True))
    assert sorted(badges) == sorted((kind, icon) for icon, kind, _ in shown)
    with client.get('/channel-types.css') as sheet:
        assert sheet.status_code == 200 and sheet.mimetype == 'text/css'
        rules = re.findall(r'^\.kind-(\w+) \{ --kind-color: ([^;]+); --kind-tint: ([^;]+); \}$',
                           sheet.get_data(as_text=True), re.M)
    assert {name: (color, tint) for name, color, tint in rules} == \
        {kind.name: (kind.color, kind.tint) for kind in CHANNEL_TYPES.values()}
    assert len({color for _, color, _ in rules}) == len(CHANNEL_TYPES)


def test_default_channels_are_channels_of_the_query(app, client):
    """Saved with the form; one taken off the query in the same save stops being a default one."""
    a, b = helpers.make_channel('A room'), helpers.make_channel('B room')
    query = make_query('Orders', routing_enabled=True)
    query.notification_channels = [a, b]
    db.session.commit()
    html = client.get(f'/queries/{query.id}/edit').get_data(as_text=True)
    assert 'name="routing_default_channels"' in html and 'Default recipients and channels' in html
    save_form(client, query, notification_channels=[str(a.id)], routing_default_channels=[str(a.id), str(b.id), 'x'])
    db.session.refresh(query)
    assert query.get_default_channel_ids() == [a.id]
    # None ticked: the browser sends nothing for them, the hidden routing_section says the section was there
    assert 'name="routing_section"' in html
    save_form(client, query, routing_default_channels=[])
    db.session.refresh(query)
    assert query.get_default_channel_ids() == []


# --- Query form: a save keeps what the form does not change ---

def save_form(client, query, **changes):
    """Submits the edit form as a browser would, with these changes; returns the page shown after."""
    if query.source_type != 'http' and query.db_connection_id is None:
        query.db_connection_id = helpers.make_connection().id   # a query on a database needs one
        db.session.commit()
    form = FormValues()
    form.feed(client.get(f'/queries/{query.id}/edit').get_data(as_text=True))
    form.values.update({name: value if isinstance(value, list) else [value] for name, value in changes.items()})
    return client.post(f'/queries/{query.id}/edit', data=form.values, follow_redirects=True)


class TestQueryFormSave:

    def test_a_database_error_stays_in_the_log(self, app, client, caplog):
        from sqlalchemy.exc import IntegrityError
        query = make_query('Orders', db_connection_id=helpers.make_connection().id)
        error = IntegrityError('UPDATE monitored_queries SET name=?', ('s3cret',), Exception('constraint failed'))
        with patch.object(db.session, 'commit', side_effect=error), caplog.at_level(logging.ERROR):
            html = save_form(client, query, name='Renamed').get_data(as_text=True)
        assert 'Error while updating the query: the details are in the log' in html
        assert 's3cret' not in html and 'UPDATE monitored_queries' not in html
        assert 'UPDATE monitored_queries' in caplog.text

    def test_disabled_connection_and_channel_are_kept(self, app, client):
        connection = DatabaseConnection(name='AS400 prod', db_type='sqlite', database=':memory:', is_active=False)
        channel = NotificationChannel(name='Teams IT', channel_type='teams', config='{}', is_active=False)
        db.session.add_all([connection, channel])
        db.session.commit()
        query = make_query('Orders', db_connection_id=connection.id)
        query.notification_channels.append(channel)
        db.session.commit()

        html = client.get(f'/queries/{query.id}/edit').get_data(as_text=True)
        assert 'AS400 prod (SQLite, disabled)' in html and 'Teams IT (disabled)' in html
        save_form(client, query)
        db.session.refresh(query)
        assert query.db_connection_id == connection.id
        assert [c.name for c in query.notification_channels] == ['Teams IT']

    def test_routing_aggregation(self, app, client):
        query = make_query('Orders', routing_aggregation='per_error')
        save_form(client, query)
        db.session.refresh(query)
        assert query.routing_aggregation == 'per_error'
        save_form(client, query, routing_aggregation='per_recipient')
        db.session.refresh(query)
        assert query.routing_aggregation == 'per_recipient'

    def test_http_settings_the_form_does_not_show_are_kept(self, app, client):
        query = make_query('API', source_type='http')
        config = {'url': 'https://api.x.it/errors', 'method': 'GET', 'auth_type': 'api_key', 'auth_token': 'k',
                  'api_key_name': 'X-Token', 'headers': {'Accept': 'application/json'}, 'response_path': 'items',
                  'timeout': 10}
        query.set_source_config(config)
        db.session.commit()
        html = client.get(f'/queries/{query.id}/edit').get_data(as_text=True)
        assert 'X-Token' in html and 'application/json' in html
        save_form(client, query)
        db.session.refresh(query)
        assert query.get_source_config() == config

    def test_http_headers_must_be_a_json_object(self, app, client):
        query = make_query('API', source_type='http')
        query.set_source_config({'url': 'https://api.x.it/errors'})
        db.session.commit()
        html = save_form(client, query, source_headers='{not json').get_data(as_text=True)
        # Our own check: its words on screen, unlike a database error (only in the log)
        assert 'Headers must be a JSON object' in html
        db.session.refresh(query)
        assert not query.get_source_config().get('headers')

    def test_switching_to_http_leaves_the_connection(self, app, client):
        connection = DatabaseConnection(name='ERP', db_type='sqlite', database=':memory:')
        db.session.add(connection)
        db.session.commit()
        query = make_query('Orders', db_connection_id=connection.id)
        save_form(client, query, source_type='http', source_url='https://api.x.it/errors')
        db.session.refresh(query)
        assert query.source_type == 'http' and query.db_connection_id is None

    def test_unknown_subject_placeholders_are_pointed_out(self, app, client):
        query = make_query('Orders')
        html = save_form(client, query, email_subject='Errors in {query}').get_data(as_text=True)
        assert '{query}' in html and 'sent as written' in html
        db.session.refresh(query)
        assert query.email_subject == 'Errors in {query}'


def test_form_texts_say_what_happens(app, client):
    query = make_query('Orders')
    html = client.get(f'/queries/{query.id}/edit').get_data(as_text=True)
    assert 'every error goes to the default recipients and channels, or to nobody' in html   # routing without rules
    assert 'never more often than the query runs' in html                       # reminders at the checks
    assert 'Changing them keeps the open errors' in html                        # key fields edited
    assert 'Changing them' not in client.get('/queries/new').get_data(as_text=True)


def test_routing_fields_come_from_the_last_errors_without_running_the_query(app, client):
    query = make_query('Orders')
    error = ErrorRecord(query_id=query.id, error_hash='h')
    error.set_error_data({'ID': 7, 'TEAM': 'IT'})
    db.session.add(error)
    db.session.commit()
    with edges.source() as source, \
            edges.database_open() as connect:
        fields = client.get(f'/api/queries/{query.id}/fields').get_json()['fields']
    assert not source.called and not connect.called
    assert [f['name'] for f in fields] == ['ID', 'TEAM']
    assert fields[0]['type'] == 'number' and fields[1]['sample'] == 'IT'


# --- Forms: an empty value must not come back as the text "None" ---

class TestEmptyValues:

    def test_query_form_round_trip_keeps_empty_values_empty(self, app, client):
        connection = DatabaseConnection(name='ERP', db_type='sqlite', database=':memory:')
        db.session.add(connection)
        db.session.commit()
        query = make_query('Orders', db_connection_id=connection.id, description=None, email_template=None,
                           routing_default_recipients=None, schedule_days=None)

        html = client.get(f'/queries/{query.id}/edit').get_data(as_text=True)
        assert 'value="None"' not in html and '>None</textarea>' not in html

        form = FormValues()
        form.feed(html)
        response = client.post(f'/queries/{query.id}/edit', data=form.values)
        assert response.status_code == 302
        db.session.refresh(query)
        for field in ('description', 'email_template', 'routing_default_recipients'):
            assert getattr(query, field) in (None, ''), field
        # No days stored means every day: the form shows them all and saves them all
        assert query.schedule_days == '1,2,3,4,5,6,7'

    def test_connection_pages_do_not_show_none(self, app, client):
        connection = DatabaseConnection(name='Local file', db_type='sqlite', database='/data/erp.db')
        db.session.add(connection)
        db.session.commit()
        assert 'value="None"' not in client.get(f'/connections/{connection.id}/edit').get_data(as_text=True)
        assert '>None<' not in client.get('/connections').get_data(as_text=True)


# --- Settings ---

def test_settings_show_version_and_internal_database(app, client, monkeypatch):
    html = client.get('/settings').get_data(as_text=True)
    assert f'v{__version__}' in html
    assert re.search(r'Internal database</td>\s*<td>\s*SQLite', html)
    assert 'Every day at 03:00 (server time)' in html   # the clock of the server, not TIMEZONE
    # Optional: only when it is set
    assert 'Links in the notifications' not in html
    monkeypatch.setitem(app.config, 'URL', 'https://errors.example.com')
    assert 'https://errors.example.com' in client.get('/settings').get_data(as_text=True)


def test_the_pages_say_what_a_driver_needs(app, client, monkeypatch):
    """Of three: one ready, one not installed, one that needs more than what pip installs."""
    from errorengine.pages.routes import web
    from errorengine.sources.db_drivers import ALL_DRIVERS
    monkeypatch.setattr(ALL_DRIVERS['oracle'], 'library', 'not_installed_here')
    monkeypatch.setattr(ALL_DRIVERS['ibmi'], 'needs', classmethod(lambda cls: ['Java 11 or later', 'lib/jt400.jar']))
    monkeypatch.setattr(web, 'ALL_DRIVERS', {name: ALL_DRIVERS[name] for name in ('sqlite', 'oracle', 'ibmi')})
    oracle = r'<strong>Oracle</strong> needs oracledb==[\d.]+:\s*<a href="[^"]+/docs/configuration\.md#database-drivers"'
    ibmi = (r'<strong>IBM i \(AS/400\)</strong> needs Java 11 or later, lib/jt400\.jar:\s*'
            r'<a href="[^"]+/docs/ibmi-driver\.md"')
    drivers = client.get('/settings').get_data(as_text=True).split('id="drivers"', 1)[1].split('<!--', 1)[0]
    assert re.findall(r'badge-success">([^<]+)<', drivers) == ['SQLite']
    assert re.search(oracle, drivers) and re.search(ibmi, drivers)
    form = client.get('/connections/new').get_data(as_text=True)
    assert re.findall(r'data-needs-of="(\w+)"', form) == ['oracle', 'ibmi']
    assert re.search(oracle, form) and re.search(ibmi, form)


def test_a_connection_keeps_its_type_without_its_driver(app, client, monkeypatch):
    """Not offered, its type became the first of the list, and the first save changed it."""
    from errorengine.sources import db_drivers
    monkeypatch.setattr(db_drivers.ALL_DRIVERS['oracle'], 'library', 'not_installed_here')
    monkeypatch.delitem(db_drivers.DRIVERS, 'oracle', raising=False)
    connection = DatabaseConnection(name='Orders', db_type='oracle', host='erp.local', database='X3')
    db.session.add(connection)
    db.session.commit()
    form = FormValues()
    form.feed(client.get(f'/connections/{connection.id}/edit').get_data(as_text=True))
    assert form.values['db_type'] == ['oracle']
    client.post(f'/connections/{connection.id}/edit', data=dict(form.values, name=['Orders of X3']))
    db.session.refresh(connection)
    assert (connection.name, connection.db_type) == ('Orders of X3', 'oracle')
    assert 'Oracle' in client.get('/connections').get_data(as_text=True)


# --- Statistics in local time ---

class TestStatisticsLocalTime:

    def test_timeline_ends_today_and_uses_local_days(self, app, client):
        app.config['TIMEZONE'] = 'Europe/Rome'
        query = make_query('Orders')
        add_errors(query, 2, first_seen=local_day_start_utc() + timedelta(minutes=20))   # 00:20 local
        add_errors(query, 1, first_seen=local_day_start_utc(3) + timedelta(hours=12))

        timeline = client.get('/api/stats/timeline?days=7').get_json()
        assert len(timeline) == 7
        today = str(get_local_now().date())
        assert timeline[-1] == {'date': today, 'label': get_local_now().strftime('%d/%m'), 'count': 2}
        assert timeline[-4]['count'] == 1
        assert sum(day['count'] for day in timeline) == 3

    def test_errors_today_from_local_midnight(self, app, client):
        app.config['TIMEZONE'] = 'Europe/Rome'
        query = make_query('Orders')
        add_errors(query, 1, first_seen=local_day_start_utc() + timedelta(minutes=20))
        add_errors(query, 1, first_seen=local_day_start_utc() - timedelta(minutes=20))
        assert client.get('/api/stats/overview').get_json()['errors_today'] == 1

    def test_last_error_in_local_time(self, app, client):
        app.config['TIMEZONE'] = 'Europe/Rome'
        query = make_query('Orders')
        first_seen = get_utc_now().replace(microsecond=0) - timedelta(hours=2)
        add_errors(query, 1, first_seen=first_seen)
        row = client.get('/api/stats/all-queries?days=30').get_json()[0]
        assert row['last_error'] == format_local(first_seen, '%d/%m/%y %H:%M')
        assert row['last_error'] != first_seen.strftime('%d/%m/%y %H:%M')     # Rome is never UTC


class TestStatisticsOfOneQuery:
    """The numbers and the chart of one query: chosen on the page, or opened from the query page."""

    def test_numbers_of_one_query(self, app, client):
        orders, stock = make_query('Orders'), make_query('Stock')
        add_errors(orders, 2)
        add_errors(stock, 3)
        add_errors(stock, 1, first_seen=get_utc_now() - timedelta(hours=30), resolved=True)
        one = client.get(f'/api/stats/timeline?days=7&query_id={orders.id}').get_json()
        every = client.get('/api/stats/timeline?days=7').get_json()
        assert sum(day['count'] for day in one) == 2 and sum(day['count'] for day in every) == 6
        orders_numbers = client.get(f'/api/stats/overview?days=7&query_id={orders.id}').get_json()
        assert (orders_numbers['errors_today'], orders_numbers['errors_week'], orders_numbers['errors_active']) == (2, 2, 2)
        assert orders_numbers['avg_resolution_hours'] == 0
        assert [q['name'] for q in orders_numbers['top_queries']] == ['Orders']
        stock_numbers = client.get(f'/api/stats/overview?days=7&query_id={stock.id}').get_json()
        assert (stock_numbers['errors_week'], stock_numbers['errors_active']) == (4, 3)
        assert stock_numbers['avg_resolution_hours'] > 0
        assert client.get('/api/stats/overview?days=7').get_json()['errors_week'] == 6

    def test_the_page_opens_on_the_query_asked_and_the_query_page_asks(self, app, client):
        orders, stock = make_query('Orders'), make_query('Stock')
        html = client.get(f'/stats?query_id={stock.id}').get_data(as_text=True)
        assert re.search(r'<option value="">All queries</option>', html)
        assert re.search(rf'<option value="{orders.id}"\s*>Orders</option>', html)
        assert re.search(rf'<option value="{stock.id}"\s+selected>Stock</option>', html)
        html = client.get(f'/queries/{stock.id}').get_data(as_text=True)
        assert f'id="queryStatsContainer" data-query-id="{stock.id}"' in html


# --- Scripts and styles, checked in their source ---

class TestSourceChecks:

    def test_routing_rule_keeps_its_state(self):
        js = (STATIC / 'js' / 'app.js').read_text(encoding='utf-8')
        assert "is_active: document.getElementById('ruleIsActive').checked" in js
        assert 'is_active: true,' not in js
        form = (TEMPLATES / 'query_form.html').read_text(encoding='utf-8')
        assert 'id="ruleIsActive"' in form and 'max="1000"' in form

    def test_every_action_of_the_pages_is_defined(self):
        """A data-action or data-change names an action of static/js, and each action is used: a misspelled one
        would do nothing, without a word."""
        scripts = [path.read_text(encoding='utf-8') for path in (STATIC / 'js').rglob('*.js')]
        common = (STATIC / 'js' / 'app.js').read_text(encoding='utf-8')
        common = common[common.index('const actions = {'):]
        defined = set(re.findall(r"^    '([a-z-]+)':", common[:common.index('\n};')], re.M))
        defined |= {name for text in scripts for name in re.findall(r"^actions\['([a-z-]+)'\] =", text, re.M)}
        pages = [path.read_text(encoding='utf-8') for path in TEMPLATES.rglob('*.html')]
        used = {name for text in pages + scripts for name in re.findall(r'data-(?:action|change)="([^"]+)"', text)}
        assert len(defined) > 30 and used == defined

    def test_css_rules(self):
        css = (STATIC / 'css' / 'app.css').read_text(encoding='utf-8')
        assert '.btn-warning {' in css
        assert '.table th.text-right' in css
        assert '.form-switch .form-check-input:checked::after' in css
        header = css[css.index('.card-header {'):]
        assert 'space-between' not in header[:header.index('}')]
