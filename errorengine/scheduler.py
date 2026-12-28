"""
Every minute the job picks the queries to run and hands them to a thread
pool: a slow or stuck source takes a single thread and does not stop the others.
A query that is still running is not started a second time. Notifications that
failed are sent again when their wait is over, without waiting for the next check.
A query that is due and is not checked, whatever the reason, is said: in the pages,
in the health check, and with an alert.
"""
import logging
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

from flask_apscheduler import APScheduler

from errorengine.cleanup_service import cleanup_service
from errorengine.models import db, MonitoredQuery, ErrorRecord
from errorengine.monitor_service import ALREADY_RUNNING, monitor_service
from errorengine.utils import first_line, get_utc_now

logger = logging.getLogger(__name__)
scheduler = APScheduler()

_executor = None
_in_flight = set()          # ids of the queries currently running
_waiting = {}               # id: when it was handed to the pool, until a thread takes it
_due_since = {}             # id: when it was found due, until a check of it ends
_not_checked = {}           # id: why its last check did not start
_lock = threading.Lock()
# late_told: the queries that an alert has said are not checked, told_at when; telling: an alert is on its way
_state = {'last_tick_at': None, 'max_workers': None, 'busy': False, 'late_told': set(), 'told_at': None,
          'telling': False}
# Longer than a round: a burst of queries due in the same minute is not a sign of trouble
BUSY_AFTER = timedelta(minutes=1)
# Due for this long and not being checked: its checks end without a trace, as when the disk is full
LATE_AFTER = timedelta(minutes=5)
# When more queries become late after an alert, as each at its own time with a full disk: one more alert, not one each
LATE_AGAIN = timedelta(hours=1)


def _get_executor(app) -> ThreadPoolExecutor:
    global _executor
    with _lock:
        if _executor is None:
            workers = app.config['SCHEDULER_MAX_WORKERS']
            _executor = ThreadPoolExecutor(max_workers=workers, thread_name_prefix='query')
            _state['max_workers'] = workers
        return _executor


def _taken(query_id: int):
    """A thread of the pool has taken the query: it no longer waits."""
    with _lock:
        _waiting.pop(query_id, None)


def _run_query(app, query_id: int):
    """Runs a query in its own thread, with its own application context."""
    _taken(query_id)
    try:
        with app.app_context():
            query = db.session.get(MonitoredQuery, query_id)
            if query is None or not query.is_active:
                return
            # force: it was inside its time window when it came due, and may have waited for a thread since
            result = monitor_service.check_query(query, force=True)
            with _lock:
                if result['status'] == 'skipped':
                    _not_checked[query_id] = result['error_message']
                else:
                    _due_since.pop(query_id, None)
                    _not_checked.pop(query_id, None)
            if result['status'] == 'skipped':
                logger.debug(f"Scheduler: {result['query_name']} skipped - {result['error_message']}")
            elif result['status'] == 'error':
                logger.error(f"Scheduler: error in {result['query_name']} - {result['error_message']}")
    except Exception as e:
        logger.exception(f"Scheduler: exception in query {query_id}: {e}")
        with _lock:
            _not_checked[query_id] = first_line(e)
    finally:
        with _lock:
            _in_flight.discard(query_id)


def _deliver_pending(app, query_id: int):
    """Sends again the notifications of a query whose wait is over, in its own thread."""
    _taken(query_id)
    try:
        with app.app_context():
            query = db.session.get(MonitoredQuery, query_id)
            if query is not None and query.is_active:
                monitor_service.deliver_pending(query)
    except Exception as e:
        logger.exception(f"Scheduler: pending notifications of query {query_id}: {e}")
    finally:
        with _lock:
            _in_flight.discard(query_id)


def queries_with_due_retries(exclude=()) -> list:
    """
    Active queries with notifications to send again now (also outside their time window:
    the errors were found inside it). Their ids, without those in exclude.
    """
    rows = (
        db.session.query(ErrorRecord.query_id)
        .join(MonitoredQuery, MonitoredQuery.id == ErrorRecord.query_id)
        .filter(MonitoredQuery.is_active.is_(True), ErrorRecord.delivery_due())
        .distinct()
        .order_by(ErrorRecord.query_id)
        .all()
    )
    return [query_id for (query_id,) in rows if query_id not in exclude]


def _hand_over(job, app, query_id: int) -> bool:
    """Gives a query to the pool; False when it is still running, or waiting for a thread, from the round before."""
    executor = _get_executor(app)
    with _lock:
        if query_id in _in_flight:
            return False
        _in_flight.add(query_id)
        _waiting[query_id] = get_utc_now()
    executor.submit(job, app, query_id)
    return True


def dispatch_due_queries(app) -> list:
    """
    Starts in the pool the queries that are due, and the deliveries to retry of the
    others; returns the ids of the queries started.
    """
    started = []
    with app.app_context():
        _state['last_tick_at'] = get_utc_now()
        due, not_started = [], []
        for query in MonitoredQuery.query.filter_by(is_active=True).all():
            if query.connection_disabled():
                continue
            try:
                should_run, reason = query.should_run_now()
            except Exception as e:
                logger.error(f"Scheduler: schedule calculation failed for {query.name}: {e}")
                not_started.append(query.id)
                continue
            if should_run:
                logger.debug(f"Scheduler: starting check {query.name} ({reason})")
                due.append((query.id, query.name))
            else:
                logger.debug(f"Scheduler: {query.name} not due - {reason}")
        # A check sends the pending notifications itself
        retries = queries_with_due_retries(exclude={query_id for query_id, _ in due})
        _note_due([query_id for query_id, _ in due] + not_started)
        _say_when_busy()
        _say_when_late(app)

    for query_id, name in due:
        if _hand_over(_run_query, app, query_id):
            started.append(query_id)
        else:
            logger.warning(f"Scheduler: {name} is still running, or waiting for a thread, from the previous round: "
                           "skipped")
    for query_id in retries:
        _hand_over(_deliver_pending, app, query_id)
    return started


def query_names(query_ids) -> list:
    """The names of these queries, in order."""
    return sorted(query.name for query in MonitoredQuery.query.filter(MonitoredQuery.id.in_(query_ids)))


def _note_due(query_ids: list):
    """Since when each query is due; one that is due no more has been checked, or changed."""
    now = get_utc_now()
    with _lock:
        for query_id in set(_due_since) - set(query_ids):
            del _due_since[query_id]
            _not_checked.pop(query_id, None)
        for query_id in query_ids:
            _due_since.setdefault(query_id, now)


def late_queries() -> list:
    """
    The ids of the queries that are due and are not checked: for LATE_AFTER, or for longer than a check can take while
    one is running or waits for a thread.
    """
    now, longest = get_utc_now(), monitor_service.longest_check()
    with _lock:
        return sorted(query_id for query_id, since in _due_since.items()
                      if now - since > (longest if query_id in _in_flight
                                        or _not_checked.get(query_id) == ALREADY_RUNNING else LATE_AFTER))


def live_summary() -> dict:
    """What the pages refresh on: the active errors, and whether some queries are not being checked."""
    summary = ErrorRecord.active_summary()
    if late_queries():
        summary['signature'] += '-late'
    return summary


def _say_when_late(app):
    """
    The alert that some queries are not checked and, later, that all are: from a thread of its own, as those of the
    pool may all be taken. Not sent (a pause, an email server that does not answer), it is tried again at the next
    round.
    """
    late, told = set(late_queries()), _state['late_told']
    if late:
        due = late - told and (not told or get_utc_now() - _state['told_at'] >= LATE_AGAIN)
    else:
        due = bool(told)
    if _state['telling'] or not due:
        return
    with _lock:
        reasons = {query_id: _not_checked[query_id] for query_id in late if query_id in _not_checked}
    if late:
        logger.error(f"Scheduler: due and not checked: {', '.join(query_names(late))}")
    else:
        logger.info("Scheduler: every query is checked again")

    def tell():
        try:
            with app.app_context():
                if monitor_service.tell_late(late, reasons):
                    _state.update(late_told=late, told_at=get_utc_now())
        except Exception as e:
            logger.error(f"Scheduler: the alert about the queries not checked was not sent: {e}")
        finally:
            _state['telling'] = False

    _state['telling'] = True
    threading.Thread(target=tell, name='late-alert', daemon=True).start()


def _say_when_busy():
    """
    In the log, once, when a query has waited longer than a round for a thread: which queries hold
    the threads, the ones to look at (a source that hangs up to DB_QUERY_TIMEOUT_SECONDS).
    """
    with _lock:
        oldest = min(_waiting.values(), default=None)
        running = _in_flight - set(_waiting)
    busy = oldest is not None and get_utc_now() - oldest > BUSY_AFTER
    if busy and not _state['busy']:
        logger.warning(f"Scheduler: all {_state['max_workers']} threads busy for more than a minute, queries are "
                       f"waiting; running: {', '.join(query_names(running)) or '-'}. Check these queries or raise "
                       "SCHEDULER_MAX_WORKERS")
    elif _state['busy'] and not busy:
        logger.info("Scheduler: threads free again, no query waiting")
    _state['busy'] = busy


def release_locks(app) -> int:
    """
    Unlocks the queries left locked by a check cut short (ErrorEngine stopped while it ran):
    at startup nothing runs yet in this single process. Returns how many.
    """
    with app.app_context():
        stuck = MonitoredQuery.query.filter(MonitoredQuery.locked_at.isnot(None)).all()
        for query in stuck:
            query.locked_at = None
        db.session.commit()
        if stuck:
            logger.warning(f"Scheduler: unlocked {', '.join(q.name for q in stuck)}, "
                           "left locked by a check cut short")
    return len(stuck)


def get_scheduler_status() -> dict:
    """Actual scheduler state, for the health check and the Settings page."""
    with _lock:
        in_flight = len(_in_flight)
        oldest = min(_waiting.values(), default=None)
        waiting = len(_waiting)
    return {
        'enabled': scheduler.app is not None,
        'running': bool(scheduler.app is not None and scheduler.running),
        'last_tick_at': _state['last_tick_at'],
        'in_flight': in_flight,
        'waiting': waiting,
        'busy': oldest is not None and get_utc_now() - oldest > BUSY_AFTER,
        'max_workers': _state['max_workers'],
    }


def init_scheduler(app):
    """Starts the scheduler with its two jobs: the queries to check, every minute, and the cleanup, every night."""
    if scheduler.running:
        logger.info("Scheduler: already running, skip")
        return

    scheduler.init_app(app)

    @scheduler.task('interval', id='check_queries', minutes=1, misfire_grace_time=60)
    def check_due_queries():
        """
        Every minute starts the queries that are due (the time window is
        checked by MonitorService) without waiting for them to finish.
        """
        dispatch_due_queries(app)

    @scheduler.task('cron', id='cleanup_old_records', hour=3, minute=0, misfire_grace_time=3600)
    def cleanup_old_records():
        with app.app_context():
            try:
                result = cleanup_service.run_full_cleanup()
                logger.info(f"Scheduled cleanup done: {result}")
            except Exception as e:
                logger.error(f"Scheduler: cleanup error: {e}")

    # Otherwise those queries would wait about a quarter of an hour for their locks to expire
    release_locks(app)
    scheduler.start()
    _get_executor(app)
    logger.info(
        f"Scheduler started (check_queries every 1 min on {_state['max_workers']} threads, cleanup at 03:00)"
    )


def shutdown(wait: bool = True):
    """Stops the scheduler and waits for running queries (bounded by their timeouts)."""
    global _executor
    if scheduler.running:
        scheduler.shutdown(wait=wait)
    with _lock:
        executor, _executor = _executor, None
    if executor is not None:
        executor.shutdown(wait=wait)
