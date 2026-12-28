"""
Web routes — HTML pages and form handling.
"""
import json
import logging
from datetime import datetime, time

from flask import Blueprint, Response, render_template, request, redirect, url_for, flash
from sqlalchemy import inspect

from errorengine.form_secrets import (ENCRYPTED_TYPED, database_server, encrypted_text, headers_from_form,
                                      masked_headers, password_in, server_of)
from errorengine.models import (db, MonitoredQuery, ErrorRecord, QueryLog, EmailLog, DatabaseConnection,
                                NotificationChannel, RoutingRule, DEFAULT_SUBJECT, SOURCE_CLEAR)
from errorengine.notifications.channels import CHANNEL_TYPES
from errorengine.notifications.email_service import email_service, subject_warning
from errorengine.notifications.notification_pause import paused_until
from errorengine.notifications.routing_service import get_operators_list
from errorengine.pages.validators import validate_email_list
from errorengine.sources.db_drivers import ALL_DRIVERS, DRIVER_LABELS, write_keyword
from errorengine.utils import comma_list, counted, get_configured_timezone, local_day_start_utc, server_log_info
from errorengine.version import __version__

logger = logging.getLogger(__name__)
main_bp = Blueprint('main', __name__)


# --- Data for every template ---

@main_bp.app_context_processor
def inject_global_data():
    from errorengine.scheduler import late_queries, live_summary, query_names
    summary, late = live_summary(), late_queries()
    zone = get_configured_timezone()
    return {
        'error_count': summary['active'],
        'errors_signature': summary['signature'],
        'pause_until': paused_until(),
        'late_names': query_names(late) if late else [],
        # The dates and the schedules of the pages: the clock of the menu shows the same time
        'time_zone': zone.key,
        'utc_offset': int(datetime.now(zone).utcoffset().total_seconds() // 60),
    }


# --- Helpers ---

def form_again(problems: list, render, item):
    """The form as sent, with what is wrong with it: nothing is saved, and nothing typed is lost."""
    for problem in problems:
        flash(problem, 'danger')
    page = render(item, request.form)
    db.session.rollback()
    return page


def parse_time(time_str):
    if not time_str:
        return None
    try:
        parts = time_str.split(':')
        return time(int(parts[0]), int(parts[1]))
    except (ValueError, IndexError):
        return None


def form_choices(query=None) -> tuple:
    """
    Connections and channels offered by the query form: the active ones, plus those the
    query uses even when disabled (a form that does not show them would drop them).
    """
    connections = DatabaseConnection.query.filter_by(is_active=True).all()
    channels = NotificationChannel.query.filter_by(is_active=True).all()
    if query is not None:
        if query.db_connection is not None and query.db_connection not in connections:
            connections.append(query.db_connection)
        channels += [c for c in query.notification_channels if c not in channels]
    return connections, channels


def holds_text(value) -> bool:
    """Whether a saved setting outside the fields in clear holds a text, that is a secret."""
    if isinstance(value, str):
        return value != ''
    if isinstance(value, dict):
        value = list(value.values())
    return isinstance(value, list) and any(holds_text(item) for item in value)


def http_source_config(form, saved: dict, problems: list) -> dict:
    """
    HTTP settings from the query form, over the saved ones (as saved, secrets encrypted): a setting the
    form does not show (e.g. a timeout) stays as it is. The saved token and header values are not in the
    form: left so they stay, for the same server only; Authentication None removes the token.
    """
    saved = saved or {}
    config = dict(saved)
    for key, field in (('url', 'source_url'), ('method', 'source_method'),
                       ('response_path', 'source_response_path'), ('auth_type', 'source_auth_type'),
                       ('auth_username', 'source_auth_username'), ('api_key_name', 'source_api_key_name'),
                       ('api_key_in', 'source_api_key_in')):
        if field in form:
            config[key] = form.get(field, '').strip()
    for optional in ('api_key_in', 'auth_username'):   # in a header, the default; for Basic only
        if not config.get(optional):
            config.pop(optional, None)
    moved = server_of(config.get('url')) != server_of(saved.get('url'))
    if moved:
        # The saved secrets go only to the server they were typed for: for another one, typed again
        config = {field: value for field, value in config.items() if field in SOURCE_CLEAR or not holds_text(value)}
    if 'source_auth_type' in form and not config['auth_type']:
        config['auth_token'] = ''
    elif encrypted_text(form.get('source_auth_token')):
        problems.append(f'Token, key or password: {ENCRYPTED_TYPED}')
    elif form.get('source_auth_token'):
        config['auth_token'] = form['source_auth_token'].strip()
    elif moved and saved.get('auth_token'):
        problems.append('Token, key or password: the URL is on another server, type it again')
    if 'source_headers' in form:
        saved_headers = saved.get('headers') if isinstance(saved.get('headers'), dict) else {}
        config['headers'] = headers_from_form(form.get('source_headers', '').strip(), {} if moved else saved_headers,
                                              problems, '{"Accept": "application/json"}',
                                              elsewhere=saved_headers if moved else ())
    return config


# What the lists of the query form offer: anything else comes from a script, not from the page
FORM_CHOICES = {'source_type': ('database', 'http'), 'source_method': ('GET', 'POST'),
                'source_auth_type': ('', 'bearer', 'api_key', 'basic'), 'source_api_key_in': ('', 'query'),
                'check_interval_unit': ('minutes', 'hours'), 'routing_aggregation': ('per_recipient', 'per_error'),
                'routing_no_match_action': ('send_default', 'skip')}


def wrong_choices(form) -> list:
    return [f'{field}: not one of the choices of the form'
            for field, choices in FORM_CHOICES.items() if field in form and form[field] not in choices]


def form_time(form, field: str, label: str, problems: list):
    """A time of the form; in another shape (8.30) a problem, not a time left out without a word."""
    text = (form.get(field) or '').strip()
    value = parse_time(text)
    if text and value is None:
        problems.append(f'{label}: hours and minutes, such as 08:30')
    return value


def form_recipients(form, field: str, label: str, problems: list) -> str:
    """Comma-separated addresses, checked as the page checks them."""
    text = form.get(field, '')
    valid, error, _ = validate_email_list(text)
    if not valid:
        problems.append(f'{label}: {error}')
    return text


def form_number(text, lowest: int = None, highest: int = None):
    """A whole number typed in a form, within the limits if given; None otherwise."""
    text = (text or '').strip()
    if not text.lstrip('-').isdigit():
        return None
    value = int(text)
    return value if (lowest is None or value >= lowest) and (highest is None or value <= highest) else None


def statement_that_writes(query) -> tuple:
    """
    (keyword, connection) when the query reads a database with a statement that can change data, as the database
    of its connection reads it (without one, as any database could).
    """
    if query.source_type == 'http':
        return None, None
    connection = db.session.get(DatabaseConnection, query.db_connection_id) if query.db_connection_id else None
    keyword = connection.write_keyword(query.sql_query) if connection else write_keyword(query.sql_query)
    return (keyword, connection) if keyword else (None, None)


def source_problems(query) -> list:
    """What is missing or wrong in where the rows of a query come from: without it, it would find no errors."""
    if query.source_type == 'http':
        url = (query.stored_source_config().get('url') or '').strip()
        if not url.lower().startswith(('http://', 'https://')):
            return ['URL: an address that starts with http:// or https://']
        if password_in(url):
            return ['URL: without user name and password, which would be saved and shown in clear: choose Basic in '
                    'Authentication and type them there']
        return []
    problems = []
    if query.db_connection_id is None:
        problems.append('Database connection: choose one')
    if not (query.sql_query or '').strip():
        problems.append('SQL query: required')
    return problems


def query_problems(query, write_confirmed: bool) -> list:
    """
    What keeps a query from being saved, whatever set its fields: its rules, apart from reading the form (as
    validate_routing_rule for a routing rule). A statement that can change data also needs write_confirmed.
    """
    problems = []
    if not query.name:
        problems.append('Name: required')
    elif MonitoredQuery.query.filter(MonitoredQuery.name == query.name, MonitoredQuery.id != query.id).first():
        problems.append(f'Name: another query is already called {query.name}')
    problems += source_problems(query)
    if not query.get_key_fields_list():
        problems.append('Key fields: at least one column name')
    if not 1 <= (query.resolve_after_checks or 0) <= 100:
        problems.append('Resolved after: a whole number of checks, from 1 to 100')
    # One that divides the day: every day has the same times, from First run at
    if (query.check_interval_minutes or 0) < 1 or 1440 % query.check_interval_minutes:
        problems.append('Interval: it must divide the day, such as 5, 10, 15, 20, 30 or 45 minutes, '
                        'or 1, 2, 3, 4, 6, 8, 12 or 24 hours')
    if not all(day in ('1', '2', '3', '4', '5', '6', '7') for day in comma_list(query.schedule_days)):
        problems.append('Days: numbers from 1 (Monday) to 7 (Sunday)')
    first, start, end = query.schedule_reference_time, query.schedule_start_time, query.schedule_end_time
    # After the end of a window that does not cross midnight, no day would ever reach its first check
    if first and end and not (start and start > end) and first > end:
        problems.append('First run at: before the end of the time window, or the query would never run')
    if (query.reminder_interval_minutes or 0) < 1 or (query.reminder_max_count or 0) < 1:
        problems.append('Reminders: whole numbers from 1')
    keyword, connection = statement_that_writes(query)
    if keyword and connection is None:
        problems.append(f'The query contains {keyword}, which can change data: choose a connection that allows it')
    elif keyword and not connection.allow_writes:
        problems.append(connection.write_refusal(query.sql_query))
    elif keyword and not write_confirmed:
        problems.append(f'The query contains {keyword}, which can change data: confirm it below the query to save it')
    return problems


def query_from_form(query, form) -> list:
    """
    The fields of the query form on the query, as typed; returns what is wrong with them. With anything
    wrong the caller saves nothing and shows the form again as sent, so nothing typed is lost.
    """
    problems = wrong_choices(form)
    saved_config = query.stored_source_config()
    query.name = form.get('name', '').strip()
    query.description = form.get('description', '')
    query.source_type = form.get('source_type', 'database')
    # An HTTP query has no database connection: a leftover one would hide the HTTP source
    connection_id = form.get('db_connection_id', '')
    query.db_connection_id = int(connection_id) if connection_id.isdigit() and query.source_type != 'http' else None
    query.sql_query = form.get('sql_query', '')
    query.key_fields = form.get('key_fields', '')
    query.resolve_after_checks = form_number(form.get('resolve_after_checks', '1'))
    query.is_active = form.get('is_active') == 'on'
    # Changed in its form: a query whose source was failing is read again at the next round
    query.failure_retry_at = None
    if query.source_type == 'http':
        query.set_source_config(http_source_config(form, saved_config, problems))

    query.email_subject = form.get('email_subject', query.email_subject)
    query.email_recipients = form_recipients(form, 'email_recipients', 'Recipients', problems)
    query.email_template = form.get('email_template', '')

    # Not a number: 0, which query_problems refuses; None would break the page that shows the form again
    interval = form_number(form.get('check_interval_value', '15')) or 0
    query.check_interval_minutes = interval * 60 if form.get('check_interval_unit') == 'hours' else interval
    query.schedule_start_time = form_time(form, 'schedule_start_time', 'From', problems)
    query.schedule_end_time = form_time(form, 'schedule_end_time', 'To', problems)
    query.schedule_days = form.get('schedule_days', '')
    query.schedule_reference_time = form_time(form, 'schedule_reference_time', 'First run at', problems)
    query.reminder_enabled = form.get('reminder_enabled') == 'on'
    query.reminder_interval_minutes = form_number(form.get('reminder_interval_minutes', '60'))
    query.reminder_max_count = form_number(form.get('reminder_max_count', '5'))

    # Basic routing, only in the form of a saved query (the rules are managed through the API): routing_section
    # says its section was in the form
    query.routing_enabled = form.get('routing_enabled') == 'on'
    routing = 'routing_section' in form
    if routing:
        query.routing_default_recipients = form_recipients(form, 'routing_default_recipients',
                                                           'Default recipients', problems)
    for field in ('routing_aggregation', 'routing_no_match_action'):
        if field in form:
            setattr(query, field, form[field])

    channel_ids = [int(i) for i in form.getlist('notification_channels') if i.isdigit()]
    query.notification_channels = NotificationChannel.query.filter(
        NotificationChannel.id.in_(channel_ids)).all() if channel_ids else []
    if routing:
        # Only channels of the query: one taken off the query stops being a default one too
        own = {channel.id for channel in query.notification_channels}
        query.routing_default_channel_ids = ','.join(
            i for i in dict.fromkeys(form.getlist('routing_default_channels')) if i.isdigit() and int(i) in own)
    query.tags = form.get('tags', '')
    return problems + query_problems(query, write_confirmed=form.get('confirm_write') == 'on')


def secret_hint(typed: bool, saved: bool):
    """What a secret field says next to its name: typed in a form that came back, it is to be typed again."""
    return 'typed' if typed else 'saved' if saved else None


def render_query_form(query, form=None):
    """
    The query form: empty for a new query, or the query as saved or as just typed (form). Not the saved token
    and header values: whether a token is saved, and the header names.
    """
    keyword, connection = statement_that_writes(query) if query is not None else (None, None)
    connections, channels = form_choices(query)
    editing = query is not None and inspect(query).persistent
    source_config = query.stored_source_config() if query is not None else {}
    # As in the database: the object holds what was just typed
    text = db.session.query(MonitoredQuery.source_config).filter_by(id=query.id).scalar() if editing else None
    saved = json.loads(text) if text else {}
    same_server = form is None or server_of(form.get('source_url')) == server_of(saved.get('url'))
    headers = form.get('source_headers', '') if form is not None else masked_headers(saved.get('headers'))
    return render_template('query_form.html', query=query, editing=editing, source_config=source_config,
                           token_hint=secret_hint(form is not None and bool(form.get('source_auth_token')),
                                                  bool(saved.get('auth_token')) and same_server),
                           headers=headers,
                           # The confirmation, where the connection allows the statement: asked at every save
                           write_keyword=keyword if connection is not None and connection.allow_writes else None,
                           operators=get_operators_list(), connections=connections, channels=channels,
                           default_subject=DEFAULT_SUBJECT,
                           email_on=email_service.is_enabled())


def report_failure(action: str, error: Exception):
    """
    A query not saved or not deleted. Our own checks (ValueError) say on screen what to fix;
    anything else, such as a database error with its SQL and values, goes only in the log.
    """
    db.session.rollback()
    if isinstance(error, ValueError):
        flash(f'Error while {action}: {error}', 'danger')
    else:
        logger.error(f"Query form: error while {action}", exc_info=error)
        flash(f'Error while {action} the query: the details are in the log', 'danger')


def warn_about_the_subject(query):
    """Placeholders that do not exist are sent as written: say so when saving."""
    warning = subject_warning(query.email_subject)
    if warning:
        flash(warning, 'warning')


# Rows in a page of the errors list and of the run log
PER_PAGE = 50


def channel_names() -> dict:
    """{id: name} of every channel: read once for a page, not once per error."""
    return dict(db.session.query(NotificationChannel.id, NotificationChannel.name))


def active_error_counts(state=None) -> dict:
    """Active errors per query, {query_id: count}, with a single query: the ignored ones apart, or those in state."""
    in_view = ErrorRecord.state == state if state else ErrorRecord.listed()
    return dict(
        db.session.query(ErrorRecord.query_id, db.func.count(ErrorRecord.id))
        .filter(ErrorRecord.resolved_at.is_(None), in_view)
        .group_by(ErrorRecord.query_id)
        .all()
    )


def one_page(query):
    """The page of the list asked for with ?page=, kept between the first and the last that exist."""
    asked = max(request.args.get('page', 1, type=int), 1)
    page = query.paginate(page=asked, per_page=PER_PAGE, error_out=False)
    if page.pages and asked > page.pages:
        page = query.paginate(page=page.pages, per_page=PER_PAGE, error_out=False)
    return page


@main_bp.app_template_global()
def page_url(number: int) -> str:
    """The address of another page of the same list, with the filters of this one."""
    args = request.args.to_dict()
    args['page'] = number
    return url_for(request.endpoint, **args)


@main_bp.app_template_global()
def query_state(query) -> tuple:
    """Whether a query runs, as its badge says it: the state, which gives the color, the word, and why if known."""
    if not query.is_active:
        return 'inactive', 'Inactive', ''
    if query.connection_disabled():
        return 'inactive', 'Connection disabled', (f'The database connection {query.db_connection.name} is disabled: '
                                                   'the query does not run')
    if query.consecutive_failures:
        return 'danger', 'Failing', query.last_failure_message or ''
    return ('active', 'Active', '') if query.is_in_schedule() else ('warning', 'Outside schedule', '')


def failing_queries() -> list:
    """The queries that cannot read their source: the pages do not show the errors they would find."""
    return [query for query in MonitoredQuery.query.filter(MonitoredQuery.consecutive_failures > 0)
            .order_by(MonitoredQuery.name) if query.is_failing()]


def problems_first(queries, error_counts: dict) -> list:
    """
    Dashboard order: failing queries, then those with active errors (most first),
    then the ones working, outside their schedule and inactive; by name within each group.
    """
    def key(q):
        errors = error_counts.get(q.id, 0)
        running = q.is_active and not q.connection_disabled()
        if q.is_failing():
            group = 0
        elif errors:
            group = 1
        elif running and q.is_in_schedule():
            group = 2
        elif running:
            group = 3
        else:
            group = 4
        return group, -errors, q.name.lower()
    return sorted(queries, key=key)


# --- Pages ---

@main_bp.route('/')
def dashboard():
    """Main dashboard with an overview of the queries."""
    error_counts = active_error_counts()
    queries = problems_first(MonitoredQuery.query.all(), error_counts)

    # Emails of the local day (from midnight in the configured time zone)
    emails_today = dict(
        db.session.query(EmailLog.status, db.func.count(EmailLog.id))
        .filter(EmailLog.sent_at >= local_day_start_utc())
        .group_by(EmailLog.status)
        .all()
    )

    stats = {
        'total_queries': len(queries),
        'active_queries': sum(1 for q in queries if q.is_active),
        'total_active_errors': sum(error_counts.values()),
        'undelivered_errors': ErrorRecord.query.filter(ErrorRecord.active(),
                                                       ErrorRecord.undeliverable.isnot(None)).count(),
        'emails_sent_today': emails_today.get('sent', 0),
        'emails_failed_today': emails_today.get('failed', 0),
    }

    return render_template('dashboard.html', queries=queries, stats=stats, error_counts=error_counts)


@main_bp.route('/queries')
def queries_list():
    tag_filter = request.args.get('tag', '').strip()
    all_queries = MonitoredQuery.query.order_by(MonitoredQuery.name).all()

    # Exact tag: "prod" does not match "preprod"
    if tag_filter:
        queries = [q for q in all_queries
                   if tag_filter.lower() in (t.lower() for t in q.get_tags_list())]
    else:
        queries = all_queries

    # All the unique tags, for the filter
    all_tags = set()
    for q in all_queries:
        all_tags.update(q.get_tags_list())

    return render_template('queries_list.html',
                          queries=queries,
                          all_tags=sorted(all_tags),
                          current_tag=tag_filter,
                          error_counts=active_error_counts())


@main_bp.route('/queries/new', methods=['GET', 'POST'])
def query_create():
    if request.method == 'GET':
        return render_query_form(None)
    query = MonitoredQuery(email_subject=DEFAULT_SUBJECT)
    # Not in the session yet: the channels ticked would try to save it along with them
    with db.session.no_autoflush:
        problems = query_from_form(query, request.form)
        if problems:
            return form_again(problems, render_query_form, query)
    try:
        db.session.add(query)
        db.session.commit()
        flash(f'Query "{query.name}" created!', 'success')
        warn_about_the_subject(query)
        return redirect(url_for('main.query_detail', query_id=query.id))
    except Exception as e:
        report_failure('creating', e)
        return render_query_form(query, request.form)


@main_bp.route('/queries/<int:query_id>')
def query_detail(query_id):
    query = db.get_or_404(MonitoredQuery, query_id)

    # Active errors: the real count, the 10 most recent on the page (the rest on the Errors page);
    # the ignored ones only counted, with a link to their view
    active = ErrorRecord.query.filter(ErrorRecord.query_id == query_id, ErrorRecord.active())
    active_error_count = active.count()
    ignored_count = ErrorRecord.query.filter_by(query_id=query_id, resolved_at=None, state='ignored').count()
    active_errors = active.order_by(ErrorRecord.first_seen_at.desc()).limit(10).all()
    undelivered_count = active.filter(ErrorRecord.undeliverable.isnot(None)).count()

    recent_logs = QueryLog.query.filter_by(
        query_id=query_id
    ).order_by(QueryLog.executed_at.desc()).limit(20).all()

    return render_template(
        'query_detail.html',
        query=query,
        active_errors=active_errors,
        active_error_count=active_error_count,
        ignored_count=ignored_count,
        undelivered_count=undelivered_count,
        channel_names=channel_names(),
        recent_logs=recent_logs
    )


@main_bp.route('/queries/<int:query_id>/edit', methods=['GET', 'POST'])
def query_edit(query_id):
    query = db.get_or_404(MonitoredQuery, query_id)
    if request.method == 'GET':
        return render_query_form(query)
    key_fields = [field.upper() for field in query.get_key_fields_list()]
    # Nothing reaches the database before the commit: with problems, the page shows what was typed,
    # then it is dropped
    with db.session.no_autoflush:
        problems = query_from_form(query, request.form)
        if problems:
            return form_again(problems, render_query_form, query)
    try:
        merged = 0
        if [field.upper() for field in query.get_key_fields_list()] != key_fields:
            merged = ErrorRecord.carry_open_errors(query)
        db.session.commit()
        flash('Query updated!', 'success')
        if merged:
            flash(f"With the new key fields {merged} open {'error is' if merged == 1 else 'errors are'} the same "
                  f"as an older one: resolved", 'info')
        warn_about_the_subject(query)
        return redirect(url_for('main.query_detail', query_id=query.id))
    except Exception as e:
        report_failure('updating', e)
        return render_query_form(query, request.form)


@main_bp.route('/queries/<int:query_id>/delete', methods=['POST'])
def query_delete(query_id):
    query = db.get_or_404(MonitoredQuery, query_id)
    name = query.name

    try:
        # The email log stays, without the link to the deleted query (a database that
        # enforces foreign keys would otherwise refuse the deletion)
        EmailLog.query.filter_by(query_id=query.id).update({'query_id': None})
        db.session.delete(query)
        db.session.commit()
        flash(f'Query "{name}" deleted.', 'success')
    except Exception as e:
        report_failure('deleting', e)

    return redirect(url_for('main.queries_list'))


@main_bp.route('/errors')
def errors_list():
    query_id = request.args.get('query_id', type=int)
    # The errors assigned to someone, or the ignored ones, which the list leaves out
    state = request.args.get('state', '')
    if state not in ('assigned', 'ignored'):
        state = ''
    # Nothing is sent for the ignored ones: their view has no filter on the notifications
    delivery = request.args.get('delivery', '') if state != 'ignored' else ''

    errors_query = ErrorRecord.query.filter_by(resolved_at=None)
    errors_query = errors_query.filter_by(state=state) if state else errors_query.filter(ErrorRecord.listed())
    if query_id:
        errors_query = errors_query.filter_by(query_id=query_id)

    # Notifications still being retried, and those given up: they stay among the active errors
    pending = ErrorRecord.notify_pending.is_(True)
    failed = ErrorRecord.undeliverable.isnot(None)
    delivery_counts = {'pending': errors_query.filter(pending).count(), 'failed': errors_query.filter(failed).count()}
    if delivery in ('pending', 'failed'):
        errors_query = errors_query.filter(pending if delivery == 'pending' else failed)

    page = one_page(errors_query.order_by(ErrorRecord.first_seen_at.desc(), ErrorRecord.id.desc()))

    # Errors per query in this view, {query_id: number of errors}, and how many in each view, of the query chosen
    error_counts = active_error_counts(state or None)
    state_counts = {}
    for name in ('', 'assigned', 'ignored'):
        counts = error_counts if name == state else active_error_counts(name or None)
        state_counts[name] = counts.get(query_id, 0) if query_id else sum(counts.values())

    # The filter lists only queries with active errors. The selected one stays
    # in the list even if its errors have all been resolved in the meantime.
    filter_ids = set(error_counts)
    if query_id:
        filter_ids.add(query_id)
    queries = (
        MonitoredQuery.query.filter(MonitoredQuery.id.in_(filter_ids))
        .order_by(MonitoredQuery.name).all()
    ) if filter_ids else []

    failing = [query for query in failing_queries() if query_id in (None, query.id)]
    return render_template('errors_list.html', errors=page.items, pagination=page, queries=queries, failing=failing,
                          selected_query_id=query_id, error_counts=error_counts,
                          total_errors=sum(error_counts.values()),
                          delivery_counts=delivery_counts, selected_delivery=delivery,
                          state_counts=state_counts, selected_state=state,
                          channel_names=channel_names())


@main_bp.route('/logs')
def logs_list():
    query_id = request.args.get('query_id', type=int)

    logs_query = QueryLog.query
    if query_id:
        logs_query = logs_query.filter_by(query_id=query_id)

    page = one_page(logs_query.order_by(QueryLog.executed_at.desc(), QueryLog.id.desc()))
    queries = MonitoredQuery.query.order_by(MonitoredQuery.name).all()

    return render_template('logs_list.html', logs=page.items, pagination=page, queries=queries,
                          selected_query_id=query_id)


@main_bp.route('/stats')
def stats_page():
    """Statistics page; ?query_id= opens the chart on that query."""
    queries = MonitoredQuery.query.order_by(db.func.lower(MonitoredQuery.name)).all()
    return render_template('stats.html', queries=queries,
                           selected_query_id=request.args.get('query_id', type=int))


@main_bp.route('/settings')
def settings():
    """Settings page."""
    from errorengine.scheduler import get_scheduler_status

    # Internal database actually in use (never user names or passwords)
    url = db.engine.url
    engine_names = {'sqlite': 'SQLite', 'postgresql': 'PostgreSQL', 'mysql': 'MySQL',
                    'mariadb': 'MariaDB', 'mssql': 'SQL Server', 'oracle': 'Oracle'}
    database = {
        'engine': engine_names.get(db.engine.dialect.name, db.engine.dialect.name),
        'location': url.database if db.engine.dialect.name == 'sqlite'
                    else '/'.join(part for part in (url.host, url.database) if part),
    }
    return render_template('settings.html', scheduler_status=get_scheduler_status(),
                           failing_queries=failing_queries(), version=__version__,
                           database=database, server_log=server_log_info(),
                           email_status=email_service.status(),
                           drivers=[(driver, driver.needs()) for driver in ALL_DRIVERS.values()])


# --- Database connections ---

@main_bp.route('/connections')
def connections_list():
    connections = DatabaseConnection.query.order_by(DatabaseConnection.name).all()
    return render_template('connections_list.html', connections=connections)


def connection_from_form(conn, form) -> list:
    """The fields of the connection form on the connection, as typed; returns what is wrong with them."""
    problems = []
    saved_server = database_server(conn.host, conn.port)
    conn.name = form.get('name', '').strip()
    if not conn.name:
        problems.append('Name: required')
    conn.db_type = form.get('db_type', '')
    if conn.db_type not in DRIVER_LABELS:
        problems.append('Type: one of those in the list')
    conn.host = form.get('host')
    port = form.get('port', '').strip()
    if not port:
        conn.port = None
    elif form_number(port, 1, 65535):
        conn.port = int(port)
    else:
        problems.append('Port: a number from 1 to 65535, or empty for the usual one')
    conn.database = form.get('database')
    conn.username = form.get('username')
    # Editing, an empty password keeps the saved one, for the same server only
    if encrypted_text(form.get('password')):
        problems.append(f'Password: {ENCRYPTED_TYPED}')
    elif form.get('password'):
        conn.password = form['password']
    elif conn._password and database_server(conn.host, conn.port) != saved_server:
        problems.append('Password: the server changed, type it again')
    conn.is_active = form.get('is_active') == 'on'
    conn.allow_writes = form.get('allow_writes') == 'on'
    return problems


def render_connection_form(conn, form=None):
    """The connection form: empty, or the connection as saved or as just typed (form); never its password."""
    editing = conn is not None and inspect(conn).persistent
    saved = None
    if editing:
        # As in the database: the object holds what was just typed
        saved = db.session.query(DatabaseConnection.host, DatabaseConnection.port,
                                 DatabaseConnection._password).filter_by(id=conn.id).one()
    keeps = (saved is not None and bool(saved[2])
             and database_server(saved[0], saved[1]) == database_server(conn.host, conn.port))
    return render_template('connection_form.html', connection=conn, editing=editing, drivers=ALL_DRIVERS,
                           needs={db_type: driver.needs() for db_type, driver in ALL_DRIVERS.items()},
                           password_hint=secret_hint(form is not None and bool(form.get('password')), keeps))


@main_bp.route('/connections/new', methods=['GET', 'POST'])
def connection_create():
    if request.method == 'GET':
        return render_connection_form(None)
    conn = DatabaseConnection()
    problems = connection_from_form(conn, request.form)
    if problems:
        return form_again(problems, render_connection_form, conn)
    db.session.add(conn)
    db.session.commit()
    flash('Connection created!', 'success')
    return redirect(url_for('main.connections_list'))


@main_bp.route('/connections/<int:conn_id>/edit', methods=['GET', 'POST'])
def connection_edit(conn_id):
    conn = db.get_or_404(DatabaseConnection, conn_id)
    if request.method == 'GET':
        return render_connection_form(conn)
    with db.session.no_autoflush:
        problems = connection_from_form(conn, request.form)
        if problems:
            return form_again(problems, render_connection_form, conn)
    db.session.commit()
    flash('Connection updated!', 'success')
    return redirect(url_for('main.connections_list'))


@main_bp.route('/connections/<int:conn_id>/delete', methods=['POST'])
def connection_delete(conn_id):
    conn = db.get_or_404(DatabaseConnection, conn_id)

    used_by = conn.queries.count()
    if used_by:
        flash(f"Cannot delete: the connection is used by {counted(used_by, 'query', 'queries')}.", 'danger')
        return redirect(url_for('main.connections_list'))

    db.session.delete(conn)
    db.session.commit()
    flash('Connection deleted.', 'success')
    return redirect(url_for('main.connections_list'))


# --- Notification channels ---

@main_bp.route('/channels')
def channels_list():
    channels = NotificationChannel.query.order_by(NotificationChannel.name).all()
    return render_template('channels_list.html', channels=channels)


@main_bp.route('/channel-types.css')
def channel_types_css():
    """The color and the tint of each type of channel, from its declaration: a class kind-<type> per type, so that
    the pages need no style attribute (the CSP refuses those) and a new type stays one file."""
    rules = ''.join(f'.kind-{kind.name} {{ --kind-color: {kind.color}; --kind-tint: {kind.tint}; }}\n'
                    for kind in CHANNEL_TYPES.values())
    return Response(rules, mimetype='text/css')


def channel_from_form(channel, form) -> list:
    """
    The fields of the channel form on the channel, as typed; returns what is wrong with them. Its type reads its
    own fields: the saved addresses, token and header values are not in the form, left empty they stay, (saved)
    keeps a header for the same server only.
    """
    problems = []
    # The saved secrets count for the same type only
    kept = channel.stored_config() if channel.config and channel.channel_type == form.get('channel_type') else {}
    channel.name = form.get('name', '').strip()
    if not channel.name:
        problems.append('Name: required')
    channel.channel_type = form.get('channel_type', '')
    channel.is_active = form.get('is_active') == 'on'
    kind = CHANNEL_TYPES.get(channel.channel_type)
    if kind is None:
        config = {}
        problems.append('Type: one of those in the list')
    else:
        config = kind.read_form(form, kept, problems)
    channel.set_config(config)
    return problems


def render_channel_form(channel, form=None):
    """
    The channel form: empty, or the channel as saved or as just typed (form). The fields of each type as it
    declares them; not the saved addresses, token and header values: which of them are saved, and the header names.
    """
    editing = channel is not None and inspect(channel).persistent
    stored = channel.stored_config() if channel is not None and channel.config else {}
    saved_type, saved = None, {}
    if editing:
        # As in the database: the object holds what was just typed
        saved_type, text = db.session.query(NotificationChannel.channel_type,
                                            NotificationChannel.config).filter_by(id=channel.id).one()
        saved = json.loads(text) if text else {}
    values, hints = {}, {}
    for kind in CHANNEL_TYPES.values():
        for field in kind.fields:
            name = f'{kind.name}_{field.name}'
            if field.input == 'headers':
                values[name] = (form.get(name, '') if form is not None
                                else masked_headers(saved.get(field.name)) if saved_type == kind.name else '')
            elif field.secret:
                hints[name] = secret_hint(form is not None and bool(form.get(name, '').strip()),
                                          saved_type == kind.name and bool(saved.get(field.name)))
            else:
                same = channel is not None and channel.channel_type == kind.name
                values[name] = stored.get(field.name, field.default) if same else field.default
    return render_template('channel_form.html', channel=channel, editing=editing, values=values, hints=hints)


@main_bp.route('/channels/new', methods=['GET', 'POST'])
def channel_create():
    if request.method == 'GET':
        return render_channel_form(None)
    channel = NotificationChannel()
    problems = channel_from_form(channel, request.form)
    if problems:
        return form_again(problems, render_channel_form, channel)
    db.session.add(channel)
    db.session.commit()
    flash('Channel created!', 'success')
    return redirect(url_for('main.channels_list'))


@main_bp.route('/channels/<int:channel_id>/edit', methods=['GET', 'POST'])
def channel_edit(channel_id):
    channel = db.get_or_404(NotificationChannel, channel_id)
    if request.method == 'GET':
        return render_channel_form(channel)
    with db.session.no_autoflush:
        problems = channel_from_form(channel, request.form)
        if problems:
            return form_again(problems, render_channel_form, channel)
    db.session.commit()
    flash('Channel updated!', 'success')
    return redirect(url_for('main.channels_list'))


@main_bp.route('/channels/<int:channel_id>/delete', methods=['POST'])
def channel_delete(channel_id):
    channel = db.get_or_404(NotificationChannel, channel_id)
    if channel.queries:
        flash(f"Cannot delete: the channel is used by {counted(len(channel.queries), 'query', 'queries')}.", 'danger')
        return redirect(url_for('main.channels_list'))

    # A rule or a query naming it would name a later channel given the same number
    for rule in RoutingRule.query.filter(RoutingRule.channel_ids.contains(str(channel.id))):
        rule.channel_ids = ','.join(str(i) for i in rule.get_channel_ids() if i != channel.id)
    for query in MonitoredQuery.query.filter(MonitoredQuery.routing_default_channel_ids.contains(str(channel.id))):
        query.routing_default_channel_ids = ','.join(str(i) for i in query.get_default_channel_ids() if i != channel.id)
    db.session.delete(channel)
    db.session.commit()
    flash('Channel deleted.', 'success')
    return redirect(url_for('main.channels_list'))
