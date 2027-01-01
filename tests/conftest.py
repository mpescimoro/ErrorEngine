"""
The fixtures that the tests share: the app on a database in memory, or in a file for the tests with threads, and its
client.
"""
from concurrent.futures import Future

import pytest

from errorengine import jobs, scheduler
from errorengine.models import db
from errorengine.monitor_service import monitor_service
from tests.helpers import another_start


class RightAway:
    """Takes the place of the threads of Run now and Test: a job runs at once."""

    @staticmethod
    def submit(work):
        future = Future()
        try:
            future.set_result(work())
        except Exception as e:
            future.set_exception(e)
        return future


@pytest.fixture
def app(monkeypatch):
    """The app on a database in memory, new for each test. A second thread cannot use it."""
    monkeypatch.setattr(jobs, '_pool', RightAway)
    with another_start() as app:
        yield app


@pytest.fixture
def file_app(tmp_path):
    """
    The app on a database file, where each thread gets its own connection, as in production. The database in memory has
    a single connection for all the threads, and sqlite3 fails when two of them use it at once.
    """
    with another_start(SQLALCHEMY_DATABASE_URI=f"sqlite:///{(tmp_path / 'errorengine.db').as_posix()}") as app:
        yield app


@pytest.fixture
def client(app):
    """
    A client of the app. What a request has not saved is lost when it ends, as on the server: in the tests the session
    would go on.
    """
    app.teardown_request(lambda error: db.session.rollback())
    return app.test_client()


@pytest.fixture(autouse=True)
def nothing_remembered():
    """
    Every test starts with nothing of what the checks and the scheduler remember by the id of a query, which starts
    again from 1.
    """
    monitor_service.__init__()
    for known in (scheduler._in_flight, scheduler._waiting, scheduler._due_since, scheduler._not_checked):
        known.clear()
    scheduler._state.update(busy=False, late_told=set(), telling=False)


@pytest.fixture
def scheduler_pool():
    """A new pool of threads for the scheduler, shut down at the end."""
    scheduler._executor = None
    yield
    scheduler.shutdown()
