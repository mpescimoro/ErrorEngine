"""
The scheduler. Every minute it finds the queries that are due and gives them to a pool of threads, so that a slow or
stuck source takes one thread and does not stop the others. A query that is still running is not started again. It also
sends again the notifications that failed, when their wait is over, without waiting for the next check. When a query is
due and is not being checked, whatever the reason, the pages, the health check and an alert say so.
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
_waiting = {}               # id: when it was given to the pool, until a thread takes it
_due_since = {}             # id: since when it is due, until one of its checks ends
_not_checked = {}           # id: why its last check did not start
_lock = threading.Lock()
# late_told: the queries that an alert has reported as not checked, at told_at; telling: an alert is being sent
_state = {'last_tick_at': None, 'max_workers': None, 'busy': False, 'late_told': set(), 'told_at': None,
          'telling': False}
# Longer than a round: many queries due in the same minute are not a sign of trouble
BUSY_AFTER = timedelta(minutes=1)
# Due for this long with no check running: its checks end without a trace, for example because the disk is full
LATE_AFTER = timedelta(minutes=5)
# After an alert, other queries can become late, each at its own time (the disk is still full): one more alert for all
# of them after this long, not one each
LATE_AGAIN = timedelta(hours=1)


def _get_executor(app) -> ThreadPoolExecutor:
    global _executor
    with _lock:
        if _executor is None:
            workers = app.config['SCHEDULER_MAX_WORKERS']
            _executor = ThreadPoolExecutor(max_workers=workers, thread_name_prefix='query')
            _state['max_workers'] = workers
        return _executor


def _run(work, app, query_id: int):
    """Runs work(query) in a thread of the pool, with an application context of its own."""
    with _lock:
        _waiting.pop(query_id, None)
    try:
        with app.app_context():
            query = db.session.get(MonitoredQuery, query_id)
            if query is not None and query.is_active:
                work(query)
    except Exception as e:
        logger.exception(f"Scheduler: exception in query {query_id}: {e}")
        with _lock:
            _not_checked[query_id] = first_line(e)
    finally:
        with _lock:
            _in_flight.discard(query_id)


def _check(query: MonitoredQuery):
    query_id, result = query.id, monitor_service.check_query(query)
    with _lock:
        if result['status'] == 'skipped':
            _not_checked[query_id] = result['error_message']
        else:
            _due_since.pop(query_id, None)
            _not_checked.pop(query_id, None)


def queries_with_due_retries() -> list:
    """
    The ids of the active queries with notifications to send again now, even outside their time window: the errors were
    found inside it.
    """
    rows = (
        db.session.query(ErrorRecord.query_id)
        .join(MonitoredQuery, MonitoredQuery.id == ErrorRecord.query_id)
        .filter(MonitoredQuery.is_active.is_(True), ErrorRecord.delivery_due())
        .distinct()
        .order_by(ErrorRecord.query_id)
        .all()
    )
    return [query_id for (query_id,) in rows]


def _hand_over(work, app, query_id: int) -> bool:
    """
    Gives work(query) to the pool; False when the query is still running, or waiting for a thread, since an earlier
    round.
    """
    executor = _get_executor(app)
    with _lock:
        if query_id in _in_flight:
            return False
        _in_flight.add(query_id)
        _waiting[query_id] = get_utc_now()
    executor.submit(_run, work, app, query_id)
    return True


def dispatch_due_queries(app) -> list:
    """
    Gives to the pool the queries that are due and, for the others, the deliveries to try again; returns the ids of the
    queries that are due.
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
        retries = queries_with_due_retries()
        _note_due([query_id for query_id, _ in due] + not_started)
        _say_when_busy()
        _say_when_late(app)

    for query_id, name in due:
        if _hand_over(_check, app, query_id):
            started.append(query_id)
        else:
            logger.warning(f"Scheduler: {name} is still running, or waiting for a thread, from the previous round: "
                           "skipped")
    for query_id in retries:   # not for those being checked: the check sends them
        _hand_over(monitor_service.deliver_pending, app, query_id)
    return started


def query_names(query_ids) -> list:
    """The names of these queries, in order."""
    return sorted(query.name for query in MonitoredQuery.query.filter(MonitoredQuery.id.in_(query_ids)))


def _note_due(query_ids: list):
    """Records since when each query is due. One that is no longer due has been checked, or changed."""
    now = get_utc_now()
    with _lock:
        for query_id in set(_due_since) - set(query_ids):
            del _due_since[query_id]
            _not_checked.pop(query_id, None)
        for query_id in query_ids:
            _due_since.setdefault(query_id, now)


def late_queries() -> list:
    """
    The ids of the queries that are due and are not being checked: for LATE_AFTER or, if a check is running or waiting
    for a thread, for longer than a check can take.
    """
    now, longest = get_utc_now(), monitor_service.longest_check()
    with _lock:
        return sorted(query_id for query_id, since in _due_since.items()
                      if now - since > (longest if query_id in _in_flight
                                        or _not_checked.get(query_id) == ALREADY_RUNNING else LATE_AFTER))


def live_summary() -> dict:
    """What the pages watch to update themselves: the active errors, and whether some queries are not being checked."""
    summary = ErrorRecord.active_summary()
    if late_queries():
        summary['signature'] += '-late'
    return summary


def _say_when_late(app):
    """
    Sends the alert that some queries are not being checked and, later, that all of them are. It does so from a thread
    of its own, because those of the pool may all be busy. If it cannot be sent (a pause, an email server that does not
    answer), the next round tries again.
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
    Logs, once, that a query has waited for a thread for longer than a round, and which queries hold the threads: these
    are the ones to look at (a source can hang for up to DB_QUERY_TIMEOUT_SECONDS).
    """
    busy = get_scheduler_status()['busy']
    if busy and not _state['busy']:
        with _lock:
            running = _in_flight - set(_waiting)
        logger.warning(f"Scheduler: all {_state['max_workers']} threads busy for more than a minute, queries are "
                       f"waiting; running: {', '.join(query_names(running)) or '-'}. Check these queries or raise "
                       "SCHEDULER_MAX_WORKERS")
    elif _state['busy'] and not busy:
        logger.info("Scheduler: threads free again, no query waiting")
    _state['busy'] = busy


def release_locks(app):
    """
    Unlocks the queries left locked by a check that was cut short, because ErrorEngine stopped while it ran. At startup
    nothing is running yet, as there is a single process.
    """
    with app.app_context():
        for query in MonitoredQuery.query.filter(MonitoredQuery.locked_at.isnot(None)):
            query.locked_at = None
            logger.warning(f"Scheduler: unlocked {query.name}, left locked by a check cut short")
        db.session.commit()


def get_scheduler_status() -> dict:
    """The real state of the scheduler, for the health check and the Settings page."""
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
    """Starts the scheduler with its two jobs: the queries, every minute, and the cleanup, every night."""
    scheduler.init_app(app)

    @scheduler.task('interval', id='check_queries', minutes=1, misfire_grace_time=60)
    def check_due_queries():
        dispatch_due_queries(app)

    @scheduler.task('cron', id='cleanup_old_records', hour=3, minute=0, misfire_grace_time=3600)
    def cleanup_old_records():
        with app.app_context():
            cleanup_service.run_full_cleanup()

    # Otherwise those queries would wait about a quarter of an hour for their locks to expire
    release_locks(app)
    scheduler.start()
    _get_executor(app)
    logger.info(
        f"Scheduler started (check_queries every 1 min on {_state['max_workers']} threads, cleanup at 03:00)"
    )


def shutdown():
    """Stops the scheduler and waits for the queries still running, which have time limits."""
    global _executor
    if scheduler.running:
        scheduler.shutdown()
    with _lock:
        executor, _executor = _executor, None
    if executor is not None:
        executor.shutdown()
