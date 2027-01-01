"""
What the pages show: Dashboard, the queries with their tags, the page of a query, the errors, the run log, Settings and
an address that does not exist. Also, when they update themselves.
"""
import json
import logging
import re
from datetime import timedelta
from logging.handlers import RotatingFileHandler

import pytest

from errorengine import STATIC, TEMPLATES
from errorengine.models import db, EmailLog, ErrorRecord, QueryLog
from errorengine.notifications.channels import CHANNEL_TYPES
from errorengine.pages.routes import web
from errorengine.sources.db_drivers import ALL_DRIVERS
from errorengine.utils import get_local_now, get_utc_now, local_day_start_utc
from errorengine.version import __version__
from tests import edges
from tests.helpers import make_channel, make_query


def add_errors(query, count, **fields):
    """Errors of a query, E-0 the newest."""
    db.session.add_all(ErrorRecord(**{'query_id': query.id, 'error_hash': f'{query.id}-{number}-{len(fields)}',
                                      'error_data': json.dumps({'ID': f'E-{number}'}),
                                      'first_seen_at': get_utc_now() - timedelta(minutes=number), **fields})
                       for number in range(count))
    db.session.commit()


def read(client, url, status=200) -> str:
    """The page, with every run of spaces as one."""
    answer = client.get(url)
    assert answer.status_code == status, url
    return ' '.join(answer.get_data(as_text=True).split())


def rows(html, kind='E') -> list:
    """The numbers of the rows in the table, not in the whole page: the random CSRF token can contain E-7 too."""
    table = html.split('<tbody', 1)[-1].split('</tbody>', 1)[0]
    return list(dict.fromkeys(int(number) for number in re.findall(rf'\b{kind}-(\d+)\b', table)))


class TestDashboard:

    def test_the_problems_come_first(self, app, client):
        not_today = str(get_local_now().isoweekday() % 7 + 1)
        make_query('Psi ok')
        add_errors(make_query('Alpha one error'), 1)
        add_errors(make_query('Beta three errors', schedule_days=not_today), 3)
        make_query('Omega outside schedule', schedule_days=not_today)
        make_query('Epsilon inactive', is_active=False)
        make_query('Zeta failing', consecutive_failures=2, last_failure_message='no such table')
        html = read(client, '/')
        shown = sorted(('Zeta failing', 'Beta three errors', 'Alpha one error', 'Psi ok', 'Omega outside schedule',
                        'Epsilon inactive'), key=html.index)
        assert shown == ['Zeta failing', 'Beta three errors', 'Alpha one error', 'Psi ok', 'Omega outside schedule',
                         'Epsilon inactive']
        states = re.findall(r'status-indicator status-(\w+)"(?: title="([^"]*)")?> <span class="status-dot"></span> '
                            r'([^<]+?) <', html)
        assert states == [('danger', 'no such table', 'Failing'), ('warning', '', 'Outside schedule'),
                          *[('active', '', 'Active')] * 2, ('warning', '', 'Outside schedule'),
                          ('inactive', '', 'Inactive')]
        assert re.findall(r'stat-label">(Queries|Active errors)</div> <div class="stat-value">(\d+)<', html) == [
            ('Queries', '6'), ('Active errors', '4')]

    def test_the_emails_of_today_from_local_midnight(self, app, client):
        app.config['TIMEZONE'] = 'Europe/Rome'
        for minutes, status in ((20, 'sent'), (60, 'sent'), (-20, 'sent'), (30, 'failed')):
            db.session.add(EmailLog(sent_at=local_day_start_utc() + timedelta(minutes=minutes), recipients='ops@x.it',
                                    status=status))
        card = read(client, '/').split('Emails sent today')[1]
        assert re.match(r'</div> <div class="stat-value"> ?2 ?<', card) and '1 failed' in card


def test_a_tag_finds_its_queries_only(app, client):
    make_query('Production', tags='erp, prod')
    make_query('Staging', tags='erp,preprod')
    html = read(client, '/queries?tag=prod')
    assert 'Production' in html and 'Staging' not in html
    assert re.findall(r'class="badge (badge-\w+)"> (\w+) </a>', html) == [
        *(('badge-secondary', tag) for tag in ('All', 'erp', 'preprod')), ('badge-primary', 'prod')]
    assert '/queries?tag=erp"' in read(client, '/queries/1') and '/queries?tag=prod"' in read(client, '/queries/1')
    make_query('Without')
    assert '/queries?tag=' not in read(client, '/queries/3')


class TestQueryPage:

    def test_its_errors_and_runs(self, app, client):
        """The 10 latest errors and how many there are, and nothing of another query."""
        query, other = make_query(), make_query('Other')
        for of, number, runs in ((query, 120, 41), (other, 3, 57)):
            add_errors(of, number)
            add_errors(of, 1, state='ignored')
            db.session.add(QueryLog(query_id=of.id, status='success', rows_returned=runs))
        html = read(client, '/queries/1')
        assert 'stat-label">Active errors</div> <div class="stat-value">120<' in html and 'View all 120 errors' in html
        assert html.count('data-action="error-resolve"') == 10 and re.search(r'\b1 ignored', html)
        assert '>41<' in html and '>57<' not in html

    def test_one_that_cannot_read_its_source_is_not_all_clear(self, app, client):
        """The errors it would find are not in the pages."""
        make_query(consecutive_failures=3, routing_enabled=True, rules=[('a@x.it', [], {'is_active': False})])
        make_query('Working')
        html, working = read(client, '/queries/1'), read(client, '/queries/2')
        assert 'No active errors, but the source cannot be read' in html and 'No active errors right now' in working
        assert 'Failing' in html[html.index('<h1'):html.index('</h1>')] and ' data-failing>' not in working
        assert '1 rule<' in html and '0 conditions' in html and 'Paused' in html   # a rule that is turned off


class TestErrors:

    def test_the_queries_that_cannot_read_their_source_are_named(self, app, client):
        make_query()
        assert 'Great! There are no errors to resolve right now.' in read(client, '/errors')
        for number in range(7):
            make_query(f'Failing {number}', consecutive_failures=1)
        make_query('Off', consecutive_failures=3, is_active=False)
        html = read(client, '/errors')
        assert 'Great!' not in html and 'No errors in the sources that could be read.' in html
        said = html.split('<div class="alert alert-warning">')[1].split('</div> </div>')[0]
        assert '7 queries cannot read their source, and the errors they would find are not here:' in said
        assert re.findall(r'<a href="/queries/\d+">([^<]+)</a>', said) == [f'Failing {n}' for n in range(5)]
        assert 'and 2 more' in said and 'cannot read' not in read(client, '/errors?query_id=1')
        assert '1 query cannot read its source' in read(client, '/errors?query_id=2')

    def test_the_filter_has_the_queries_with_errors_and_the_one_chosen(self, app, client):
        for name, count in (('Alpha', 2), ('Beta', 0), ('Gamma', 1)):
            add_errors(make_query(name), count)
        for url, options in (('/errors', ['All queries (3)', 'Alpha (2)', 'Gamma (1)']),
                             ('/errors?query_id=2', ['All queries (3)', 'Alpha (2)', 'Beta (0)', 'Gamma (1)'])):
            select = read(client, url).split('<select name="query_id"')[1].split('</select>')[0]
            assert [text.strip() for text in re.findall(r'<option[^>]*>([^<]*)<', select)] == options

    @pytest.mark.parametrize('count, shown, more', [(0, 0, None), (3, 3, None), (4, 3, '+1 more'), (5, 3, '+2 more')])
    def test_who_was_notified(self, app, client, count, shown, more):
        """The first three, and the others with a click."""
        add_errors(make_query(), 1, notified_to=json.dumps([f'user{n}@x.it' for n in range(count)]))
        html = read(client, '/errors')
        visible, *hidden = html.split('<tbody')[1].split('expandable-content')
        assert len(re.findall(r'title="user\d@x.it"', visible)) == shown
        assert (more in visible and len(hidden) == 1) if more else not hidden
        assert ('No email address recorded' in html) is (count == 0)


@pytest.mark.parametrize('page', ['/errors', '/logs'])
def test_the_lists_come_in_pages_of_fifty(app, client, page):
    """The newest first, with the filters in the links to the other pages."""
    for query in (make_query(), make_query('Other')):
        add_errors(query, 120, notify_pending=True)
        db.session.add_all(QueryLog(query_id=query.id, status='error', error_message=f'E-{number}.',
                                    executed_at=get_utc_now() - timedelta(minutes=number)) for number in range(120))
    filters = f'{page}?query_id=1&delivery=pending'
    for number, shown in ((1, range(50)), (3, range(100, 120)), (99, range(100, 120)), (0, range(50))):
        html = read(client, f'{filters}&page={number}')
        assert rows(html) == list(shown) and f'Page {min(number, 3) or 1} of 3' in html
    link = re.search(r'href="([^"]*page=2[^"]*)"', html)[1].replace('&amp;', '&')
    assert 'query_id=1' in link and 'delivery=pending' in link
    ErrorRecord.query.filter(ErrorRecord.id > 50).delete()
    QueryLog.query.filter(QueryLog.id > 50).delete()
    assert 'Page 1 of' not in read(client, page)


def test_what_the_pages_refresh_on(app, client):
    """A new error, a resolved one or an ignored one. Not one seen again, which happens at every check."""
    def signature():
        db.session.commit()
        return client.get('/api/errors/summary').get_json()['signature']
    query = make_query()
    seen = [signature()]
    add_errors(query, 2)
    seen.append(signature())
    error = ErrorRecord.query.first()
    error.occurrence_count, error.last_seen_at = 9, get_utc_now()
    assert signature() == seen[-1]
    error.resolved_at = get_utc_now()
    seen.append(signature())
    ErrorRecord.query.filter_by(resolved_at=None).one().state = 'ignored'
    seen.append(signature())
    assert len(set(seen)) == 4
    for page, reloads in (('/', True), ('/errors', True), ('/settings', False)):
        body = re.search(r'<body[^>]*>', read(client, page))[0]
        assert f'data-errors-signature="{seen[-1]}"' in body and ('data-live-reload="true"' in body) is reloads


class TestAddressesThatDoNotOpen:

    def test_the_page_has_the_menu_to_go_on(self, app, client):
        for url, status, said in (('/nothing-here', 404, 'This page does not exist.'),
                                  ('/queries/1/delete', 405, 'The method is not allowed')):
            html = read(client, url, status)
            assert said in html and 'aria-label="Main menu"' in html
        # A file that does not exist: nobody opens it by hand
        assert 'Main menu' not in read(client, '/static/none.css', 404)

    def test_the_page_of_a_mistake_of_errorengine_needs_nothing(self, app, client, monkeypatch):
        """What draws the menu may be what does not work, such as the database."""
        monkeypatch.setitem(app.config, 'PROPAGATE_EXCEPTIONS', False)
        with edges.scheduler_status(side_effect=OSError('disk full')):
            html = read(client, '/settings', 500)
        assert 'Main menu' not in html and 'disk full' not in html


def test_the_email_log_stays_when_its_query_goes(app, client):
    """Without the id of the query, which the next one can get."""
    for query in (make_query(), make_query('Other')):
        db.session.add(EmailLog(query_id=query.id, recipients='ops@x.it', status='sent'))
    db.session.commit()
    client.post('/queries/1/delete')
    db.session.expire_all()
    assert [log.query_id for log in EmailLog.query.order_by(EmailLog.id)] == [None, 2]


def test_every_type_of_channel_has_its_icon_and_color(app, client):
    """The colors are those that each type declares, in a sheet: the policy of the pages refuses style attributes."""
    for kind in CHANNEL_TYPES:
        make_channel(f'{kind} room', kind)
    shown = re.findall(r'class="bi (bi-[a-z-]+) kind-icon kind-(\w+)"', read(client, '/queries/new'))
    assert {*shown} == {(kind.icon, kind.name) for kind in CHANNEL_TYPES.values()}
    sheet = client.get('/channel-types.css')
    assert sheet.mimetype == 'text/css'
    assert sheet.get_data(as_text=True).splitlines() == [
        f'.kind-{kind.name} {{ --kind-color: {kind.color}; --kind-tint: {kind.tint}; }}'
        for kind in CHANNEL_TYPES.values()]


def test_the_fields_for_the_rules_come_from_the_last_error(app, client):
    """Without running the query, which can be slow and reads production data."""
    query, other, new = make_query(), make_query('Other'), make_query('New')
    add_errors(query, 1, error_data='{"OLD": 1}')
    add_errors(query, 1, error_data='{"ID": 7, "TEAM": null}', error_hash='last')
    add_errors(other, 1)
    with edges.source() as source:
        assert [client.get(f'/api/queries/{of.id}/fields').get_json() for of in (query, new)] == [
            {'fields': ['ID', 'TEAM']}, {'fields': []}]
    assert not source.called


def test_statistics_open_on_the_query_asked(app, client):
    make_query()
    make_query('Stock')
    options = re.findall(r'<option value="(\d*)"( selected)? ?>([^<]+)</option>', read(client, '/stats?query_id=2'))
    assert [option for option in options if 'days' not in option[2]] == [
        ('', '', 'All queries'), ('1', '', 'Orders'), ('2', ' selected', 'Stock')]
    assert 'id="queryStatsContainer" data-query-id="2"' in read(client, '/queries/2')


class TestSettings:

    def test_the_version_the_database_and_the_links(self, app, client):
        html = read(client, '/settings')
        assert f'v{__version__}' in html
        assert re.search(r'Internal database</td> <td> ?SQLite ?<div[^>]*>:memory:<', html)
        assert 'Links in the notifications' not in html   # optional: only when it is set
        app.config['URL'] = 'https://errors.example.com'
        assert 'https://errors.example.com' in read(client, '/settings')

    def test_what_a_driver_needs(self, app, client, monkeypatch):
        """Three of them: one ready, one not installed, one that needs more than pip installs."""
        monkeypatch.setattr(ALL_DRIVERS['oracle'], 'library', 'not_installed_here')
        monkeypatch.setattr(ALL_DRIVERS['ibmi'], 'needs', lambda: ['Java 11 or later', 'lib/jt400.jar'])
        monkeypatch.setattr(web, 'ALL_DRIVERS', {name: ALL_DRIVERS[name] for name in ('sqlite', 'oracle', 'ibmi')})
        drivers, form = read(client, '/settings').split('id="drivers"')[1], read(client, '/connections/new')
        assert re.findall(r'badge-success">([^<]+)<', drivers.split('<!--')[0]) == ['SQLite']
        assert re.findall(r'data-needs-of="(\w+)"', form) == ['oracle', 'ibmi']
        for html in (drivers, form):
            assert re.search(r'<strong>Oracle</strong> needs oracledb==[\d.]+: <a href="[^"]+/configuration\.md#', html)
            assert re.search(r'<strong>IBM i \(AS/400\)</strong> needs Java 11 or later, lib/jt400\.jar: '
                             r'<a href="[^"]+/docs/ibmi-driver\.md"', html)

    def test_the_log_file(self, app, client, tmp_path):
        """With its rotated copies; the development server and the tests have none."""
        assert 'Console only: the log file is written when ErrorEngine runs with serve.py' in read(client, '/settings')
        handler = RotatingFileHandler(tmp_path / 'errorengine.log', maxBytes=10 * 1024 ** 2, backupCount=5)
        for name, size in (('errorengine.log', 1000), ('errorengine.log.1', 2000), ('errorengine.log.2', 3000),
                           ('other.log', 9)):
            (tmp_path / name).write_bytes(b'x' * size)
        logging.getLogger().addHandler(handler)
        try:
            html = read(client, '/settings')
        finally:
            logging.getLogger().removeHandler(handler)
            handler.close()
        assert '5.9 KB' in html and '3 files · new file every 10 MB, the last 5 kept' in html
        assert str(tmp_path / 'errorengine.log') in html


def test_every_action_of_the_pages_is_defined():
    """A misspelled data-action would do nothing, and say nothing."""
    scripts = ''.join(path.read_text(encoding='utf-8') for path in (STATIC / 'js').rglob('*.js'))
    pages = ''.join(path.read_text(encoding='utf-8') for path in TEMPLATES.rglob('*.html'))
    common = scripts.split('const actions = {')[1].split('\n};')[0]
    defined = {*re.findall(r"^    '([a-z-]+)':", common, re.M),
               *re.findall(r"^actions\['([a-z-]+)'\] =", scripts, re.M)}
    assert len(defined) > 30 and {*re.findall(r'data-(?:action|change)="([^"]+)"', pages + scripts)} == defined
