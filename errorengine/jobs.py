"""
Run now and Test in the background: a slow source keeps a thread of this pool, not one of the web server,
and the page asks for the result until it is there (GET /api/jobs/<id>).
"""
import logging
import secrets
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor

from flask import current_app

from errorengine.utils import redact_secrets

logger = logging.getLogger(__name__)

# Run now and Test at the same time; more wait their turn
WORKERS = 4
# A finished job is kept this long, for its page or script to read it
KEEP_SECONDS = 600

_executor = None
_jobs = {}      # id: {'future', 'finished_at'}
_running = {}   # key: id of the job not finished yet
# Reentrant: a job run right away (JOBS_INLINE) is finished while start() holds it
_lock = threading.RLock()


def start(work, *args, key=None) -> str:
    """
    Runs work(*args) with an application context of its own and returns the id of the job. While a job with the
    same key runs, another start gets that job: a script that repeats Run now does not pile them up. With
    JOBS_INLINE (the tests on the in-memory database, which a second thread cannot share) it runs right away.
    """
    app = current_app._get_current_object()
    with _lock:
        _forget_finished()
        if key in _running and not _jobs[_running[key]]['future'].done():
            return _running[key]
        job_id = secrets.token_urlsafe(16)
        job = {'future': None, 'finished_at': None}

        def finished(done: Future):
            with _lock:
                job['finished_at'] = time.monotonic()
                if _running.get(key) == job_id:
                    del _running[key]
            if done.exception() is not None:
                logger.error(f"Background job failed: {redact_secrets(str(done.exception()))}")

        if app.config.get('JOBS_INLINE'):
            future = Future()
            try:
                future.set_result(work(*args))
            except Exception as e:
                future.set_exception(e)
        else:
            def run():
                with app.app_context():
                    return work(*args)
            future = _pool().submit(run)
        job['future'] = future
        _jobs[job_id] = job
        if key is not None:
            _running[key] = job_id
        future.add_done_callback(finished)
    return job_id


def result(job_id: str):
    """{'status': 'running'}, {'status': 'done', 'result': ...} or {'status': 'failed', 'message'}; None if unknown."""
    with _lock:
        job = _jobs.get(job_id)
    if job is None:
        return None
    future = job['future']
    if not future.done():
        return {'status': 'running'}
    error = future.exception()
    if error is not None:
        return {'status': 'failed', 'message': redact_secrets(str(error))}
    return {'status': 'done', 'result': future.result()}


def _pool() -> ThreadPoolExecutor:
    global _executor
    with _lock:
        if _executor is None:
            _executor = ThreadPoolExecutor(max_workers=WORKERS, thread_name_prefix='job')
        return _executor


def _forget_finished():
    """Drops the jobs finished more than KEEP_SECONDS ago, read or not (with _lock held)."""
    now = time.monotonic()
    for job_id, job in list(_jobs.items()):
        if job['finished_at'] is not None and now - job['finished_at'] > KEEP_SECONDS:
            del _jobs[job_id]
