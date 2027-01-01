"""
The API: what the pages ask for while they are open, and what a script can read and do with the token
(docs/api-reference.md).
"""
from bisect import bisect_right
from dataclasses import asdict
from datetime import datetime, timedelta
from types import SimpleNamespace

from flask import Blueprint, abort, jsonify, request

from errorengine import jobs, scheduler
from errorengine.auth import is_authenticated, signed_in_page
from errorengine.cleanup_service import cleanup_service
from errorengine.encryption import UnreadableSecret
from errorengine.form_secrets import database_server
from errorengine.models import (db, MonitoredQuery, ErrorRecord, RoutingRule, RoutingCondition, DatabaseConnection,
                                NotificationChannel)
from errorengine.monitor_service import monitor_service
from errorengine.notifications.email_service import email_service
from errorengine.notifications.notification_pause import (MAX_PAUSE_MINUTES, paused_until, pause_notifications,
                                                          resume_notifications)
from errorengine.notifications.notification_service import notification_service
from errorengine.notifications.routing_service import route_each
from errorengine.pages.routes.web import form_number, http_source_config, source_problems
from errorengine.pages.validators import emails_problem, routing_rule_problem
from errorengine.sources.data_sources import execute_query_source, test_query_source
from errorengine.sources.db_drivers import get_driver, driver_timeouts, DRIVER_LABELS
from errorengine.utils import (comma_list, format_local, get_local_now, get_utc_now, local_day_start_utc, local_to_utc,
                               redact_secrets)
from errorengine.version import __version__

api_bp = Blueprint('api', __name__, url_prefix='/api')


@api_bp.route('/queries', methods=['GET'])
def api_queries_list():
    queries = MonitoredQuery.query.all()
    return jsonify([{
        'id': q.id,
        'name': q.name,
        'description': q.description,
        'source_type': q.source_type,
        'is_active': q.is_active,
        'check_interval_minutes': q.check_interval_minutes,
        'last_check_at': q.last_check_at,
        'total_errors_found': q.total_errors_found,
        'routing_enabled': q.routing_enabled
    } for q in queries])


def started(job_id: str):
    """The answer to a Run now or a Test: the id of its job, whose result is at GET /api/jobs/<job>."""
    return jsonify({'job': job_id, 'status': 'running'}), 202


def run_saved_query(query_id: int) -> dict:
    query = db.session.get(MonitoredQuery, query_id)
    if query is None:
        return {'status': 'error', 'error_message': 'The query was deleted'}
    return monitor_service.check_query(query)


def test_saved_query(query_id: int) -> dict:
    query = db.session.get(MonitoredQuery, query_id)
    if query is None:
        return {'success': False, 'message': 'The query was deleted'}
    return test_query_source(query)


@api_bp.route('/queries/<int:query_id>/run', methods=['POST'])
def api_run_query(query_id):
    """Runs a query right away, in the background, even outside its days and hours."""
    db.get_or_404(MonitoredQuery, query_id)
    return started(jobs.start(run_saved_query, query_id, key=('run', query_id)))


@api_bp.route('/queries/<int:query_id>/test', methods=['POST'])
def api_test_query(query_id):
    """Tests a query in the background, without saving the results."""
    db.get_or_404(MonitoredQuery, query_id)
    return started(jobs.start(test_saved_query, query_id, key=('test', query_id)))


@api_bp.route('/jobs/<job_id>', methods=['GET'])
def api_job(job_id):
    """The result of a Run now or a Test: running, done with its result, or failed."""
    found = jobs.result(job_id)
    if found is None:
        minutes = jobs.KEEP_SECONDS // 60
        return jsonify({'status': 'unknown',
                        'message': f'No such job: unknown, or finished more than {minutes} minutes ago'}), 404
    return jsonify(found)


@api_bp.route('/queries/<int:query_id>/toggle', methods=['POST'])
def api_toggle_query(query_id):
    query = db.get_or_404(MonitoredQuery, query_id)
    query.is_active = not query.is_active
    db.session.commit()

    return jsonify({
        'id': query.id,
        'is_active': query.is_active
    })


@api_bp.route('/queries/<int:query_id>/status', methods=['GET'])
def api_query_status(query_id):
    return jsonify(monitor_service.get_query_status(db.get_or_404(MonitoredQuery, query_id)))


@api_bp.route('/queries/<int:query_id>/fields', methods=['GET'])
def api_query_fields(query_id):
    """The fields of the query, for the routing conditions."""
    return jsonify({'fields': monitor_service.get_query_available_fields(query_id)})


# --- Routing rules ---

@api_bp.route('/queries/<int:query_id>/routing/rules', methods=['GET'])
def api_get_routing_rules(query_id):
    query = db.get_or_404(MonitoredQuery, query_id)

    return jsonify({
        'routing_enabled': query.routing_enabled,
        'routing_default_recipients': query.routing_default_recipients,
        'routing_aggregation': query.routing_aggregation,
        'routing_no_match_action': query.routing_no_match_action,
        # The channels that a rule can name
        'channels': [{'id': c.id, 'name': c.name, 'is_active': c.is_active} for c in query.notification_channels],
        'rules': [{
            'id': rule.id,
            'name': rule.name,
            'condition_logic': rule.condition_logic,
            'recipients': rule.recipients,
            'channel_ids': rule.get_channel_ids(),
            'priority': rule.priority,
            'stop_on_match': rule.stop_on_match,
            'is_active': rule.is_active,
            'conditions': [{
                'id': c.id,
                'field_name': c.field_name,
                'operator': c.operator,
                'value': c.value,
                'case_sensitive': c.case_sensitive
            } for c in rule.conditions]
        } for rule in query.routing_rules]
    })


def save_rule(rule: RoutingRule, query: MonitoredQuery):
    """Saves the rule as the page sends it, whether it is new or already there."""
    data = request.get_json()
    own = {channel.id for channel in query.notification_channels}
    data['channel_ids'] = [channel_id for channel_id in data['channel_ids'] if channel_id in own]
    problem = routing_rule_problem(data)
    if problem:
        return jsonify({'success': False, 'message': problem}), 400
    for field in ('name', 'condition_logic', 'recipients', 'priority', 'stop_on_match', 'is_active'):
        setattr(rule, field, data[field])
    rule.channel_ids = ','.join(map(str, data['channel_ids']))
    rule.conditions = [RoutingCondition(field_name=condition['field_name'].strip(), operator=condition['operator'],
                                        value=condition['value'].strip(), case_sensitive=condition['case_sensitive'])
                       for condition in data['conditions']]
    db.session.add(rule)
    db.session.commit()
    return jsonify({'success': True, 'rule_id': rule.id, 'message': 'Rule saved'})


@api_bp.route('/queries/<int:query_id>/routing/rules', methods=['POST'])
def api_create_routing_rule(query_id):
    return save_rule(RoutingRule(query_id=query_id), db.get_or_404(MonitoredQuery, query_id))


@api_bp.route('/queries/<int:query_id>/routing/rules/<int:rule_id>', methods=['PUT'])
def api_update_routing_rule(query_id, rule_id):
    rule = RoutingRule.query.filter_by(id=rule_id, query_id=query_id).first_or_404()
    return save_rule(rule, rule.monitored_query)


@api_bp.route('/queries/<int:query_id>/routing/rules/<int:rule_id>', methods=['DELETE'])
def api_delete_routing_rule(query_id, rule_id):
    rule = RoutingRule.query.filter_by(id=rule_id, query_id=query_id).first_or_404()

    db.session.delete(rule)
    db.session.commit()
    return jsonify({'success': True, 'message': 'Rule deleted'})


@api_bp.route('/queries/<int:query_id>/routing/test', methods=['POST'])
def api_test_routing(query_id):
    """Where the routing rules send the errors given, or the active ones."""
    query = db.get_or_404(MonitoredQuery, query_id)
    data = request.get_json(silent=True) if request.get_data() else {}
    test_errors = data.get('errors', []) if isinstance(data, dict) else None
    if not (isinstance(test_errors, list) and all(isinstance(error, dict) for error in test_errors)):
        return jsonify({'success': False, 'message': 'The body is JSON: {"errors": [{"FIELD": "value", ...}, ...]}, '
                                                     'or nothing for the active errors of the query'}), 400

    if not test_errors:
        active = ErrorRecord.query.filter(ErrorRecord.query_id == query_id, ErrorRecord.active())
        test_errors = [error.get_error_data() for error in active.limit(10)]
    # For each error: the rules it matches, its recipients and its channels
    answer = {'success': True, 'errors': route_each(query, test_errors)}
    if not test_errors:
        answer['message'] = 'No errors to test'
    return jsonify(answer)


# --- Errors ---

# The states that a page or a script can give to an error; null makes it an open error again
ERROR_STATES = ('ignored', 'assigned')


@api_bp.route('/errors', methods=['GET'])
def api_errors_list():
    """The active errors, without the ignored ones (?state=ignored lists those, ?state=assigned the assigned ones)."""
    query_id = request.args.get('query_id', type=int)
    state = request.args.get('state') or None
    if state not in (None, *ERROR_STATES):
        abort(400, 'state: ignored or assigned')
    return jsonify(monitor_service.get_active_errors(query_id, state=state))


@api_bp.route('/errors/summary', methods=['GET'])
def api_errors_summary():
    """A summary of the active errors, for the pages that update themselves."""
    return jsonify(scheduler.live_summary())


@api_bp.route('/errors/<int:error_id>/resolve', methods=['POST'])
def api_resolve_error(error_id):
    """Marks an error as resolved by hand."""
    error = db.get_or_404(ErrorRecord, error_id)
    # Already resolved: it keeps its time, from which the cleanup counts the days
    if error.resolved_at is None:
        error.resolved_at = get_utc_now()
        db.session.commit()

    return jsonify({
        'id': error.id,
        'resolved_at': error.resolved_at
    })


@api_bp.route('/errors/<int:error_id>/state', methods=['POST'])
def api_error_state(error_id):
    """Ignores an error, assigns it to someone or opens it again: {"state": ..., "assigned_to": "name"}."""
    error = db.get_or_404(ErrorRecord, error_id)
    data = request.get_json(silent=True)
    if not isinstance(data, dict) or 'state' not in data or data['state'] not in (*ERROR_STATES, None):
        abort(400, 'state: ignored, assigned or null')
    if error.resolved_at is not None:
        abort(400, 'The error is resolved: it has no state to change')
    name = data.get('assigned_to')
    if data['state'] == 'assigned' and not (isinstance(name, str) and 0 < len(name.strip()) <= 100):
        abort(400, 'assigned_to: the name of who is working on it, up to 100 characters')
    error.state = data['state']
    error.assigned_to = name.strip() if data['state'] == 'assigned' else None
    error.state_changed_at = get_utc_now()
    db.session.commit()
    return jsonify({'id': error.id, 'state': error.state, 'assigned_to': error.assigned_to,
                    'state_changed_at': error.state_changed_at})


# --- Pause of the notifications, for planned work ---

def pause_answer():
    until = paused_until()
    return jsonify({'paused': until is not None, 'until': until})


@api_bp.route('/notifications/pause', methods=['GET'])
def api_get_pause():
    """Whether the notifications are paused, and until when."""
    return pause_answer()


@api_bp.route('/notifications/pause', methods=['POST'])
def api_pause_notifications():
    """Pauses the notifications, or changes the end of the pause: {"minutes": N}, from now."""
    data = request.get_json(silent=True)
    minutes = data.get('minutes') if isinstance(data, dict) else None
    if isinstance(minutes, bool) or not isinstance(minutes, int) or not 1 <= minutes <= MAX_PAUSE_MINUTES:
        abort(400, f'minutes: a whole number from 1 to {MAX_PAUSE_MINUTES} (3 days)')
    pause_notifications(minutes)
    return pause_answer()


@api_bp.route('/notifications/pause', methods=['DELETE'])
def api_resume_notifications():
    """Ends the pause now: what it held goes out at the next round of the scheduler, within a minute."""
    resume_notifications()
    return pause_answer()


# --- Database connections ---

@api_bp.route('/connections', methods=['GET'])
def api_connections_list():
    connections = DatabaseConnection.query.filter_by(is_active=True).all()
    return jsonify([{
        'id': c.id,
        'name': c.name,
        'db_type': c.db_type,
        'db_label': DRIVER_LABELS.get(c.db_type, c.db_type),
        'host': c.host,
        'port': c.port,
        'database': c.database,
        'is_active': c.is_active
    } for c in connections])


def test_typed_connection(data: dict, password):
    """Tests a connection as typed in the form, with this password."""
    host, database, username = (str(data.get(field) or '').strip() for field in ('host', 'database', 'username'))
    try:
        driver = get_driver(data.get('db_type'), **driver_timeouts())
        port = int(data.get('port') or driver.default_port or 0)
        return jsonify(driver.test_connection(host, port, database, username, password))
    except Exception as e:
        return jsonify({'status': 'error', 'message': redact_secrets(str(e))})


@api_bp.route('/connections/<int:conn_id>/test', methods=['POST'])
def api_connection_test(conn_id):
    """
    Tests a saved connection. When its form leaves the password empty, tests the fields as typed with the saved
    password, which goes only to the server it was saved for, as when the form is saved.
    """
    conn = db.get_or_404(DatabaseConnection, conn_id)
    # The API token tests only what is saved: typed servers, users and files need the session of a page
    # (docs/api-reference.md)
    typed = request.get_json(silent=True) if signed_in_page() else None
    if not isinstance(typed, dict) or not typed:
        return jsonify(conn.test_connection())
    if database_server(str(typed.get('host') or ''), form_number(typed.get('port')),
                       str(typed.get('database') or '')) != database_server(conn.host, conn.port, conn.database):
        return jsonify({'status': 'error', 'message': 'Password: the server changed, type it again'})
    try:
        password = conn.password
    except UnreadableSecret as e:
        return jsonify({'status': 'error', 'message': str(e)})
    return test_typed_connection(typed, password)


@api_bp.route('/connections/test', methods=['POST'])
def api_connection_test_new():
    """Tests a connection that is not saved yet."""
    data = request.get_json(silent=True) or {}
    return test_typed_connection(data, data.get('password'))


@api_bp.route('/connections/<int:conn_id>/test-query', methods=['POST'])
def api_connection_test_query(conn_id):
    """Tests a query on a connection."""
    conn = db.get_or_404(DatabaseConnection, conn_id)
    data = request.get_json() or {}
    sql = data.get('sql')

    if not sql:
        return jsonify({'valid': False, 'error': 'SQL query required'}), 400

    # The test runs the statement for real. One that can change data needs a connection that allows it, and a
    # confirmation (the page asks for it when it gets 'confirm')
    refusal = conn.write_refusal(sql)
    if refusal:
        return jsonify({'valid': False, 'error': refusal})
    keyword = conn.write_keyword(sql)
    if keyword and data.get('confirm_write') is not True:
        return jsonify({'valid': False, 'confirm': keyword,
                        'error': f'The query contains {keyword}, which can change data: confirm it to test it'})
    key_fields = str(data.get('key_fields') or '')
    return started(jobs.start(test_sql, conn_id, sql, key_fields, key=('sql', conn_id, sql, key_fields)))


def test_sql(conn_id: int, sql: str, key_fields: str) -> dict:
    """Runs the statement of the query form on its connection."""
    conn = db.session.get(DatabaseConnection, conn_id)
    if conn is None:
        return {'valid': False, 'error': 'The connection was deleted'}
    return rows_found(lambda: conn.execute_query(sql), key_fields)


def rows_found(read, key_fields: str) -> dict:
    """
    What a source typed in the query form returns: the columns, the first rows, and how many errors the rows are with
    these key fields (None when the key fields are not among the columns).
    """
    try:
        columns, rows = read()
    except Exception as e:
        return {'valid': False, 'error': redact_secrets(str(e))}
    fields = comma_list(key_fields)
    known = {str(column).upper() for column in columns}
    errors = (len({ErrorRecord.calculate_hash(row, fields) for row in rows})
              if fields and all(field.upper() in known for field in fields) else None)
    return {'valid': True, 'columns': columns, 'row_count': len(rows), 'errors': errors, 'sample_rows': rows[:5],
            'error': None}


@api_bp.route('/sources/test', methods=['POST'])
def api_source_test():
    """
    Tests an HTTP source as typed in the query form. When the query is already saved, the secrets that the form left as
    they were go only to the server they were saved for, as when the form is saved.
    """
    form = {name: str(value) for name, value in (request.get_json() or {}).items() if value is not None}
    query_id = form_number(form.get('query_id'))
    query = db.session.get(MonitoredQuery, query_id) if query_id else None
    typed, problems = MonitoredQuery(name=query.name if query else '', source_type='http'), []
    typed.set_source_config(http_source_config(form, query.stored_source_config() if query else {}, problems))
    problems += source_problems(typed)
    if problems:
        return jsonify({'valid': False, 'error': '. '.join(problems)})
    return started(jobs.start(test_typed_source, typed.name, typed.source_config, form.get('key_fields', ''),
                              key=('source', hash(frozenset(form.items())))))


def test_typed_source(name: str, source_config: str, key_fields: str) -> dict:
    """Reads the HTTP source with these settings, whose secrets are encrypted."""
    query = MonitoredQuery(name=name, source_type='http', source_config=source_config)
    return rows_found(lambda: execute_query_source(query), key_fields)


# --- Notification channels ---

@api_bp.route('/channels', methods=['GET'])
def api_channels_list():
    channels = NotificationChannel.query.filter_by(is_active=True).all()
    return jsonify([{
        'id': c.id,
        'name': c.name,
        'channel_type': c.channel_type
    } for c in channels])


@api_bp.route('/channels/<int:channel_id>/test', methods=['POST'])
def api_channel_test(channel_id):
    channel = db.get_or_404(NotificationChannel, channel_id)
    return jsonify(asdict(notification_service.test_channel(channel)))


# --- Statistics ---

def days_asked(default: int) -> int:
    """?days=, from 1 to 365: more would only slow the server down (700,000 days took 4.8 s and 650 MB)."""
    days = request.args.get('days', default, type=int)
    if not 1 <= days <= 365:
        abort(400, 'days: from 1 to 365')
    return days


@api_bp.route('/stats/overview', methods=['GET'])
def api_stats_overview():
    """The figures of the Statistics page, for every query or for one (?query_id=)."""
    days = days_asked(7)
    query_id = request.args.get('query_id', type=int)

    def count_errors(*conditions):
        """How many errors meet the conditions, of the query asked for or of all of them."""
        found = db.session.query(db.func.count(ErrorRecord.id)).filter(*conditions)
        return (found.filter(ErrorRecord.query_id == query_id) if query_id else found).scalar()

    period_start = get_utc_now() - timedelta(days=days)
    in_period = count_errors(ErrorRecord.first_seen_at >= period_start)
    in_the_one_before = count_errors(ErrorRecord.first_seen_at >= period_start - timedelta(days=days),
                                     ErrorRecord.first_seen_at < period_start)
    if in_the_one_before:
        trend_percent = round((in_period - in_the_one_before) / in_the_one_before * 100)
    else:
        trend_percent = 100 if in_period else 0

    # For the errors resolved in the last 30 days, computed by the database (julianday, in days): reading them one by
    # one took seconds with some months of errors
    average_days = db.session.query(
        db.func.avg(db.func.julianday(ErrorRecord.resolved_at) - db.func.julianday(ErrorRecord.first_seen_at))
    ).filter(ErrorRecord.resolved_at >= get_utc_now() - timedelta(days=30),
             *([ErrorRecord.query_id == query_id] if query_id else [])).scalar()

    return jsonify({
        'errors_today': count_errors(ErrorRecord.first_seen_at >= local_day_start_utc()),   # from local midnight
        'errors_week': in_period,
        'errors_active': count_errors(ErrorRecord.active()),
        'trend_percent': trend_percent,
        'trend_direction': 'up' if trend_percent > 0 else 'down' if trend_percent < 0 else 'stable',
        'avg_resolution_hours': round((average_days or 0) * 24, 1)
    })


@api_bp.route('/stats/timeline', methods=['GET'])
def api_stats_timeline():
    """Errors per day, for the chart: the last N local days, today included; ?query_id= for one query."""
    days = days_asked(14)
    counts = errors_per_local_day(days, request.args.get('query_id', type=int))
    today = get_local_now().date()
    dates = [today - timedelta(days=days_ago) for days_ago in range(days - 1, -1, -1)]
    return jsonify([{'date': str(date), 'label': date.strftime('%d/%m'), 'count': counts.get(str(date), 0)}
                    for date in dates])


# SQLite's strftime('%s') counts the seconds from this moment, in UTC
EPOCH = datetime(1970, 1, 1)


def errors_per_local_day(days: int, query_id: int = None) -> dict:
    """
    Errors first seen in each of the last `days` local days, today included: {'YYYY-MM-DD': count}, only the days with
    errors. The days follow the configured time zone, not UTC. The database counts the errors by quarter of an hour,
    because in every time zone midnight is at a quarter of a UTC hour, and each quarter goes to the day of the last
    local midnight before it. Converting every error here took seconds with some months of errors.
    """
    midnights = [local_day_start_utc(days_ago) for days_ago in range(days - 1, -1, -1)]   # oldest first
    today = get_local_now().date()
    quarter = db.func.cast(db.func.strftime('%s', ErrorRecord.first_seen_at), db.Integer) // 900
    found = db.session.query(quarter, db.func.count(ErrorRecord.id)).filter(ErrorRecord.first_seen_at >= midnights[0])
    if query_id:
        found = found.filter(ErrorRecord.query_id == query_id)
    counts = {}
    for number, count in found.group_by(quarter):
        days_ago = days - bisect_right(midnights, EPOCH + timedelta(minutes=15 * number))
        day = str(today - timedelta(days=days_ago))
        counts[day] = counts.get(day, 0) + count
    return counts


@api_bp.route('/stats/by-query', methods=['GET'])
def api_stats_by_query():
    """The errors of a query in the last days, for its page: how many, and how many are still active."""
    query_id = request.args.get('query_id', type=int)
    days = days_asked(30)

    if not query_id:
        return jsonify({'error': 'query_id required'}), 400

    db.get_or_404(MonitoredQuery, query_id)
    of_query = ErrorRecord.query.filter_by(query_id=query_id)
    return jsonify({
        'total_errors': of_query.filter(ErrorRecord.first_seen_at >= get_utc_now() - timedelta(days=days)).count(),
        'active_errors': of_query.filter(ErrorRecord.active()).count()
    })


@api_bp.route('/stats/all-queries', methods=['GET'])
def api_stats_all_queries():
    """The queries with errors in the last days, for Statistics."""
    days = days_asked(30)
    start_date = get_utc_now() - timedelta(days=days)

    results = db.session.query(
        MonitoredQuery.id,
        MonitoredQuery.name,
        MonitoredQuery.tags,
        db.func.count(ErrorRecord.id).label('error_count'),
        db.func.sum(db.case((ErrorRecord.active(), 1), else_=0)).label('active_count'),
        db.func.max(ErrorRecord.first_seen_at).label('last_error')
    ).join(ErrorRecord).filter(ErrorRecord.first_seen_at >= start_date).group_by(MonitoredQuery.id).order_by(
        db.func.count(ErrorRecord.id).desc()
    ).all()

    return jsonify([{
        'id': r.id,
        'name': r.name,
        'tags': r.tags or '',
        'error_count': r.error_count,
        'active_count': r.active_count,
        'last_error': format_local(r.last_error, '%d/%m/%y %H:%M')
    } for r in results])


# --- Test email and sample email ---

@api_bp.route('/test/email', methods=['POST'])
def api_test_email():
    data = request.get_json(silent=True) or {}
    recipient = str(data.get('recipient') or '').strip()
    problem = emails_problem([recipient]) if recipient else 'Recipient required'
    if problem:
        return jsonify({'success': False, 'message': problem}), 400
    return jsonify(email_service.test_email(recipient))


def sample_rows(data: dict, query_id) -> tuple:
    """
    Rows for the sample email, as (columns, rows, where they come from): those of Test query, or the latest errors of
    the query, or one made-up row with the key fields.
    """
    rows = [row for row in (data.get('rows') or []) if isinstance(row, dict)][:5]
    if rows:
        columns = [str(c) for c in (data.get('columns') or [])] or list(dict.fromkeys(k for r in rows for k in r))
        return columns, rows, 'the rows of Test query'
    if query_id:
        records = ErrorRecord.query.filter_by(query_id=query_id).order_by(ErrorRecord.id.desc()).limit(5).all()
        rows = [record.get_error_data() for record in reversed(records)]
        if rows:
            return list(dict.fromkeys(k for r in rows for k in r)), rows, 'the latest errors of the query'
    fields = comma_list(str(data.get('key_fields') or '')) or ['ID']
    return fields, [{field: 'sample' for field in fields}], 'a made-up row (Test query gives real ones)'


@api_bp.route('/test/sample-email', methods=['POST'])
def api_sample_email():
    """Sends the notification email of the query form, as it is now, saved or not, to the addresses given."""
    data = request.get_json(silent=True) or {}
    recipients = comma_list(str(data.get('recipients') or ''))
    problem = emails_problem(recipients) if recipients else 'Enter an email address'
    if problem:
        return jsonify({'success': False, 'message': problem}), 400
    query_id = form_number(data.get('query_id'))
    query = SimpleNamespace(id=query_id, name=str(data.get('name') or 'Query'),
                            description=str(data.get('description') or ''),
                            email_subject=str(data.get('email_subject') or ''),
                            email_template=str(data.get('email_template') or ''))
    columns, rows, origin = sample_rows(data, query_id)
    result = email_service.send_sample(query, rows, columns, recipients)
    if result['success']:
        result['message'] += f' with {origin}'
    return jsonify(result)


# --- Cleanup and health check ---

@api_bp.route('/cleanup/run', methods=['POST'])
def api_run_cleanup():
    """Deletes all the logs and the resolved errors, whatever their retention."""
    return jsonify({'success': True, 'message': 'Cleanup done', 'result': cleanup_service.run_manual_cleanup()})


@api_bp.route('/cleanup/stats', methods=['GET'])
def api_cleanup_stats():
    return jsonify(cleanup_service.get_stats())


@api_bp.route('/health', methods=['GET'])
def api_health():
    """
    Health check for external monitoring. 503 if the internal database does not answer, the scheduler is stopped (no
    round for more than 3 minutes) or some queries are due and not being checked ('late'). Otherwise 200, with status
    'degraded' when some queries cannot read their source, or 'busy' when a query has waited more than a minute for a
    free thread (ErrorEngine works, but slowly).
    """
    db_ok = True
    try:
        MonitoredQuery.query.limit(1).all()
    except Exception:
        db_ok = False

    # It must be running, and have done a round recently
    sched, late = scheduler.get_scheduler_status(), scheduler.late_queries()
    if not sched['enabled']:
        scheduler_check = 'disabled'
    elif not sched['running']:
        scheduler_check = 'stopped'
    elif sched['last_tick_at'] and get_utc_now() - sched['last_tick_at'] > timedelta(minutes=3):
        scheduler_check = 'stalled'
    elif late:
        scheduler_check = 'late'
    elif sched['busy']:
        scheduler_check = 'busy'
    else:
        scheduler_check = 'ok'
    scheduler_ok = scheduler_check in ('ok', 'busy', 'disabled')

    # Active queries that cannot read their source
    failing = sum(1 for q in MonitoredQuery.query.filter(MonitoredQuery.consecutive_failures > 0)
                  if q.is_failing()) if db_ok else 0

    if not (db_ok and scheduler_ok):
        status = 'unhealthy'
    elif failing:
        status = 'degraded'
    elif scheduler_check == 'busy':
        status = 'busy'
    else:
        status = 'healthy'

    body = {
        'status': status,
        'checks': {
            'database': 'ok' if db_ok else 'error',
            'scheduler': scheduler_check,
        },
        'timestamp': get_utc_now()
    }
    # The details are only for signed-in users and for the API token. Everyone else gets the state, and nothing that
    # describes the installation
    if is_authenticated():
        body['version'] = __version__
        body['checks'].update({
            'last_scheduler_run': sched['last_tick_at'],
            'queries_failing': failing,
            'queries_running': sched['in_flight'] - sched['waiting'],
            'queries_waiting': sched['waiting'],
            'queries_late': len(late),
            'connections_configured': DatabaseConnection.query.filter_by(is_active=True).count() if db_ok else 0
        })
        body['notifications_paused_until'] = paused_until() if db_ok else None
    return jsonify(body), 200 if (db_ok and scheduler_ok) else 503


@api_bp.route('/scheduler/next', methods=['GET'])
def api_scheduler_next():
    """The next query to run, for the dashboard."""
    # In UTC: in the hour that comes twice, local times do not say which comes first
    runs = [(local_to_utc(next_run), query) for query in MonitoredQuery.query.filter_by(is_active=True)
            if not query.connection_disabled() and (next_run := query.get_next_run_time()) is not None]
    if not runs:
        return jsonify({'has_scheduled': False, 'message': 'No active queries'})
    next_run, query = min(runs, key=lambda run: run[0])
    return jsonify({
        'has_scheduled': True,
        'query_id': query.id,
        'query_name': query.name,
        'seconds_remaining': max(0, int((next_run - get_utc_now()).total_seconds())),
        'next_check_at': next_run
    })
