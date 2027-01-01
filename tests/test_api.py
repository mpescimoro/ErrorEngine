"""
The API of the pages and of the scripts: queries, routing rules, errors, connections, the next check, the health check,
what is refused, the form of the dates.
"""
import re
from datetime import datetime, timedelta, timezone

import pytest

from errorengine import scheduler
from errorengine.models import db, DatabaseConnection, ErrorRecord, MonitoredQuery
from errorengine.sources.db_drivers.base import DatabaseDriver
from errorengine.utils import get_utc_now, utc_iso
from errorengine.version import __version__
from tests import edges
from tests.helpers import active_errors, check, fixed_clock, job_result, make_channel, make_connection, make_query

ROWS = [{'ID': 1, 'SEVERITY': 'CRITICAL'}, {'ID': 2, 'SEVERITY': 'INFO'}]


def test_turning_a_query_on_and_off(app, client):
    query = make_query()
    for active in (False, True):
        assert client.post(f'/api/queries/{query.id}/toggle').get_json() == {'id': query.id, 'is_active': active}
        db.session.expire_all()
        assert query.is_active is active


class TestRoutingRules:
    RULE = {'name': 'Large', 'condition_logic': 'OR', 'recipients': 'boss@example.com', 'channel_ids': [1],
            'priority': 7, 'stop_on_match': True, 'is_active': False,
            'conditions': [{'field_name': 'AMOUNT', 'operator': 'gt', 'value': '1000', 'case_sensitive': True}]}

    def test_a_rule_comes_back_as_it_was_sent(self, app, client):
        """Created, changed and deleted, while the other rule stays. From another query it is not there."""
        query = make_query(channels=[make_channel('Hook')], rules=[('a@x.it', [('ID', '1')])])
        rules = f'/api/queries/{query.id}/routing/rules'
        changed = {**self.RULE, 'name': 'Empty', 'recipients': '', 'is_active': True, 'priority': 0, 'conditions': [
            {'field_name': 'STATUS', 'operator': 'is_empty', 'value': '', 'case_sensitive': False}]}

        def saved():
            """The rule without the ids, and the channels that a rule can name."""
            db.session.expire_all()
            answer = client.get(rules).get_json()
            rule = next((rule for rule in answer['rules'] if rule['name'] != 'Rule 0'), None)
            assert len(answer['rules']) == 1 + bool(rule) and answer['channels'] == [
                {'id': 1, 'name': 'Hook', 'is_active': True}]
            return rule and {**{name: rule[name] for name in self.RULE}, 'conditions': [
                {name: value for name, value in condition.items() if name != 'id'} for condition in rule['conditions']]}
        rule_id = client.post(rules, json=self.RULE).get_json()['rule_id']
        assert saved() == self.RULE
        assert client.put(f'{rules}/{rule_id}', json=changed).get_json()['message'] == 'Rule saved'
        assert saved() == changed
        elsewhere = f"/api/queries/{make_query('Other').id}/routing/rules/{rule_id}"
        assert client.put(elsewhere, json=changed).status_code == client.delete(elsewhere).status_code == 404
        assert client.delete(f'{rules}/{rule_id}').get_json() == {'success': True, 'message': 'Rule deleted'}
        assert saved() is None

    @pytest.mark.parametrize('changes, says', [
        ({'recipients': 'not-an-email'}, 'Invalid email format'),
        ({'priority': 5000}, 'Priority must be between 0 and 1000'),
        # The channel does not belong to the query
        ({'recipients': '', 'channel_ids': [1]}, 'at least one recipient or channel')])
    def test_refused(self, app, client, changes, says):
        make_channel('Hook')
        rules = f'/api/queries/{make_query().id}/routing/rules'
        answer = client.post(rules, json={**self.RULE, **changes})
        assert answer.status_code == 400 and says in answer.get_json()['message']
        assert client.get(rules).get_json()['rules'] == []

    def test_who_would_get_some_errors(self, app, client):
        """For the errors sent, or for the active ones of the query, without those ignored."""
        query = make_query(routing_enabled=True, routing_default_recipients='ops@x.it',
                           rules=[('boss@x.it', [('SEVERITY', 'CRITICAL')])])
        url = f'/api/queries/{query.id}/routing/test'
        for body in ({'json': {'errors': 'CRITICAL'}}, {'json': ROWS}, {'data': 'errors=CRITICAL'}):
            answer = client.post(url, **body)
            assert answer.status_code == 400 and '{"errors": [' in answer.get_json()['message']
        assert client.post(url).get_json() == {'success': True, 'errors': [], 'message': 'No errors to test'}

        def routes(**body):
            return [(route['error'], route['rules'], route['recipients'])
                    for route in client.post(url, **body).get_json()['errors']]
        found = [(ROWS[0], ['Rule 0'], ['boss@x.it']), (ROWS[1], [], ['ops@x.it'])]
        assert routes(json={'errors': ROWS}) == found
        check(query, *ROWS)
        active_errors(query)[1].state = 'ignored'
        assert routes() == found[:1]


def test_an_error_keeps_the_order_of_its_columns(app, client):
    """The query puts the most important ones first, and the test of the rules shows only three."""
    check(make_query(key_fields='ORDER_NO'), {'ORDER_NO': 7, 'CUSTOMER': 'Rossi', 'AMOUNT': 12})
    assert list(client.get('/api/errors').get_json()[0]['error_data']) == ['ORDER_NO', 'CUSTOMER', 'AMOUNT']


def test_an_error_resolved_by_hand(app, client):
    """Resolved again, it keeps its first time, from which the cleanup counts."""
    query = make_query()
    check(query, *ROWS)
    error = active_errors(query)[0]
    answers = [client.post(f'/api/errors/{error.id}/resolve').get_json() for _ in range(2)]
    db.session.expire_all()
    assert answers == [{'id': error.id, 'resolved_at': utc_iso(error.resolved_at)}] * 2
    assert client.get('/api/errors?state=closed').status_code == 400


class TestConnections:

    def test_the_form_with_the_password_left_empty_tests_what_is_typed(self, app, client, monkeypatch):
        """The saved password goes only to the server it was saved for."""
        seen = []
        monkeypatch.setattr(DatabaseDriver, 'test_connection', lambda self, *given: seen.append(given) or {
            'status': 'ok', 'message': 'Connection successful'})
        db.session.add(DatabaseConnection(name='PG', db_type='postgres', host='db.x.it', port=5432, database='erp',
                                          username='reader', password='saved-secret'))
        db.session.commit()
        typed = {'db_type': 'postgres', 'host': 'DB.x.it ', 'port': '5432', 'database': 'test', 'username': 'auditor'}
        for moved in ({'host': 'elsewhere.x.it'}, {'port': '5433'}, {'database': 'erp?https_proxy=elsewhere'}):
            assert client.post('/api/connections/1/test', json={**typed, **moved}).get_json() == {
                'status': 'error', 'message': 'Password: the server changed, type it again'}
        assert client.post('/api/connections/1/test', json=typed).get_json()['status'] == 'ok'
        client.post('/api/connections/1/test')   # as a script asks: the saved connection
        client.post('/api/connections/test', json={**typed, 'password': 'typed'})
        assert seen == [('DB.x.it', 5432, 'test', 'auditor', 'saved-secret'),
                        ('db.x.it', 5432, 'erp', 'reader', 'saved-secret'),
                        ('DB.x.it', 5432, 'test', 'auditor', 'typed')]

    @pytest.mark.parametrize('key_fields, errors', [('id', 3), ('CODE', 2), ('CODE, ID', 3), ('', None),
                                                    ('ID, NO', None)])
    def test_the_test_of_the_sql_says_how_many_errors_its_rows_are(self, app, client, key_fields, errors):
        make_connection()
        sql = "SELECT 1 AS ID, 'a' AS CODE UNION SELECT 2, 'a' UNION SELECT 3, 'b'"
        answer = client.post('/api/connections/1/test-query', json={'sql': sql, 'key_fields': key_fields})
        result = job_result(client, answer)
        assert (result['columns'], result['row_count'], result['errors']) == (['ID', 'CODE'], 3, errors)
        assert client.post('/api/connections/1/test-query', json={}).status_code == 400

    def test_the_test_of_a_query_records_nothing(self, app, client):
        query = make_query(db_connection_id=make_connection().id, sql_query='SELECT 1 AS ID')
        assert job_result(client, client.post(f'/api/queries/{query.id}/test')) == {
            'success': True, 'message': 'Valid query, 1 row returned',
            'details': {'columns': ['ID'], 'row_count': 1, 'sample_rows': [{'ID': 1}]}}
        query.sql_query = 'SELECT 1 AS ID FROM missing'
        db.session.commit()
        assert job_result(client, client.post(f'/api/queries/{query.id}/test')) == {
            'success': False, 'message': 'no such table: missing'}
        assert ErrorRecord.query.count() == 0 and query.last_check_at is None

    def test_those_turned_off_are_not_offered(self, app, client):
        connection, channel = make_connection(), make_channel('Hook')
        for active, count in ((True, 1), (False, 0)):
            connection.is_active = channel.is_active = active
            db.session.commit()
            assert [len(client.get(f'/api/{kind}').get_json()) for kind in ('connections', 'channels')] == [count] * 2


def test_the_next_check_is_the_first_of_the_queries_that_run(app, client):
    app.config['TIMEZONE'] = 'UTC'
    now = datetime(2026, 11, 16, 9, 2)
    disabled = make_connection()
    disabled.is_active = False
    for name, minutes in (('Hourly', 60), ('Often', 5), ('Off', 1)):
        make_query(name, last_check_at=now, check_interval_minutes=minutes, is_active=name != 'Off')
    make_query('Without its connection', last_check_at=now, check_interval_minutes=1, db_connection=disabled)
    with fixed_clock(now):
        assert client.get('/api/scheduler/next').get_json() == {
            'has_scheduled': True, 'query_id': 2, 'query_name': 'Often', 'seconds_remaining': 180,
            'next_check_at': '2026-11-16T09:05:00Z'}
        MonitoredQuery.query.update({'is_active': False})
        assert client.get('/api/scheduler/next').get_json()['has_scheduled'] is False


def test_the_health_check_says_what_does_not_work(app, client):
    def health(minutes):
        status = dict(scheduler.get_scheduler_status(), enabled=True, running=True,
                      last_tick_at=minutes and get_utc_now() - timedelta(minutes=minutes))
        with edges.scheduler_status(return_value=status):
            answer = client.get('/api/health')
        checks = answer.get_json()['checks']
        return answer.status_code, answer.get_json()['status'], checks['scheduler'], checks['database']
    assert client.get('/api/health').get_json()['version'] == __version__
    assert health(2) == health(None) == (200, 'healthy', 'ok', 'ok')   # None: just started, no round yet
    assert health(4) == (503, 'unhealthy', 'stalled', 'ok')
    with edges.full_disk('SELECT'):
        assert health(2) == (503, 'unhealthy', 'ok', 'error')


class TestAnswers:

    def test_a_failure_is_json_under_api_and_a_page_elsewhere(self, app, client, monkeypatch):
        for method, path, status, name in (
                ('GET', 'nothing-here', 404, 'not_found'), ('DELETE', 'queries', 405, 'method_not_allowed'),
                ('GET', 'stats/timeline?days=0', 400, 'bad_request'),
                ('GET', 'stats/overview?days=366', 400, 'bad_request'),
                *((method, path, 404, 'not_found') for method, path in (
                    ('GET', 'queries/9/status'), ('POST', 'queries/9/run'), ('POST', 'queries/9/test'),
                    ('GET', 'queries/9/routing/rules'), ('GET', 'stats/by-query?query_id=9'),
                    ('POST', 'errors/9/resolve'), ('POST', 'errors/9/state'), ('POST', 'connections/9/test'),
                    ('POST', 'channels/9/test')))):
            answer = client.open(f'/api/{path}', method=method)
            assert (answer.status_code, answer.get_json()['error']) == (status, name), path
        page = client.get('/queries/9')
        assert page.status_code == 404 and page.get_json(silent=True) is None
        # An error of ErrorEngine itself: the details are only in the log
        monkeypatch.setitem(app.config, 'PROPAGATE_EXCEPTIONS', False)
        with edges.errors_per_day(side_effect=ZeroDivisionError):
            answer = client.get('/api/stats/timeline')
        assert answer.status_code == 500 and answer.get_json()['error'] == 'internal_server_error'
        assert 'ZeroDivisionError' not in answer.get_data(as_text=True)

    def test_every_date_is_in_utc_and_says_so(self, app, client):
        """In the answer of every GET: 2026-11-13T17:00:00Z, as in the webhooks."""
        app.config['TIMEZONE'] = 'Asia/Tokyo'
        query = make_query(email_recipients='ops@x.it')
        check(query, *ROWS)
        client.post('/api/notifications/pause', json={'minutes': 5})
        dates = {}

        def read(value, name=''):
            if isinstance(value, (dict, list)):
                for key, item in (value.items() if isinstance(value, dict) else ((name, item) for item in value)):
                    read(item, key)
            elif isinstance(value, str) and re.search(r'\d:\d\d', value):
                dates[name] = value
        for rule in app.url_map.iter_rules():
            # all-queries: dates in the form that its page shows
            if rule.rule.startswith('/api/') and 'GET' in rule.methods and rule.arguments <= {'query_id'} \
                    and rule.endpoint != 'api.api_stats_all_queries':
                read(client.get(rule.rule.replace('<int:query_id>', '1')).get_json())
        assert {'last_check_at', 'executed_at', 'first_seen_at', 'email_sent_at', 'next_check_at', 'timestamp', 'until',
                'notifications_paused_until'} <= set(dates)
        for name, text in dates.items():
            assert re.fullmatch(r'\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ', text), (name, text)
            # In UTC: local time would be 9 hours ahead here
            assert datetime.fromisoformat(text) - datetime.now(timezone.utc) < timedelta(hours=1), name

    def test_the_names_that_scripts_read_stay(self, app, client):
        """The names in docs/api-reference.md."""
        make_connection()
        make_channel('Hook')
        check(make_query(), *ROWS)
        answers = {path: client.get(f'/api/{path}').get_json() for path in (
            'errors', 'queries', 'queries/1/status', 'connections', 'channels', 'stats/overview', 'stats/timeline',
            'health')}
        answers = {path: answer[0] if isinstance(answer, list) else answer for path, answer in answers.items()}
        answers.update(checks=answers['health']['checks'], last_execution=answers['queries/1/status']['last_execution'])
        assert {path: ' '.join(sorted(answer)) for path, answer in answers.items()} == {
            'errors': 'assigned_to email_sent email_sent_at error_data error_hash first_seen_at id last_reminder_at '
                      'last_seen_at occurrence_count query_id query_name reminder_count state',
            'queries': 'check_interval_minutes description id is_active last_check_at name routing_enabled source_type '
                       'total_errors_found',
            'queries/1/status': 'active_errors is_active is_in_schedule last_check_at last_error_at last_execution '
                                'name pending_reminders query_id routing_enabled routing_rules_count source_type '
                                'total_emails_sent total_errors_found',
            'last_execution': 'executed_at execution_time_ms rows_returned status',
            'connections': 'database db_label db_type host id is_active name port', 'channels': 'channel_type id name',
            'stats/overview': 'avg_resolution_hours errors_active errors_today errors_week trend_direction '
                              'trend_percent',
            'stats/timeline': 'count date label',
            'health': 'checks notifications_paused_until status timestamp version',
            'checks': 'connections_configured database last_scheduler_run queries_failing queries_late queries_running '
                      'queries_waiting scheduler'}


def test_the_test_email(app, client):
    for recipient in ('', 'not-an-address', 'a@x.it, b@x.it'):
        assert client.post('/api/test/email', json={'recipient': recipient}).status_code == 400
    with edges.smtp_ssl() as server:
        server.return_value.sendmail.return_value = {}
        assert client.post('/api/test/email', json={'recipient': ' ops@x.it '}).get_json()['success'] is True
    assert server.return_value.sendmail.call_args.args[1] == ['ops@x.it']
