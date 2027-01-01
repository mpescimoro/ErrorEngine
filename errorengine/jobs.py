"""
Runs in the background what Run now and the tests ask for: a slow source keeps a thread of this pool busy, not one of
the web server. The page asks for the result until it is there (GET /api/jobs/<id>).
"""
import logging
import secrets
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor

from flask import current_app

from errorengine.utils import redact_secrets

logger = logging.getLogger(__name__)

# Jobs that run at the same time; the others wait their turn
WORKERS = 4
# How long a finished job is kept, for its page or script to read it
KEEP_SECONDS = 600

_pool = ThreadPoolExecutor(max_workers=WORKERS, thread_name_prefix='job')
_jobs = {}      # id: {'key', 'future', 'finished_at'}
_lock = threading.Lock()


def start(work, *args, key) -> str:
    """
    Runs work(*args) in an application context of its own and returns the id of the job. While a job with the same key
    is running, returns the id of that one: a script that repeats Run now does not pile them up.
    """
    app = current_app._get_current_object()
    job = {'key': key, 'finished_at': None}

    def run():
        with app.app_context():
            return work(*args)

    def finished(future: Future):
        job['finished_at'] = time.monotonic()
        if future.exception() is not None:
            logger.error(f"Background job failed: {redact_secrets(str(future.exception()))}")

    with _lock:
        for job_id, other in list(_jobs.items()):
            if other['key'] == key and not other['future'].done():
                return job_id
            if other['finished_at'] is not None and time.monotonic() - other['finished_at'] > KEEP_SECONDS:
                del _jobs[job_id]
        job_id = secrets.token_urlsafe(16)
        job['future'] = _pool.submit(run)
        _jobs[job_id] = job
    job['future'].add_done_callback(finished)
    return job_id


def result(job_id: str):
    """{'status': 'running'}, {'status': 'done', 'result': ...} or {'status': 'failed', 'message'}; None if unknown."""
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
