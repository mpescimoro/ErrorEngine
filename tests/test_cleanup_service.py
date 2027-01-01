"""The cleanup: by retention every night, or everything by hand; the active errors are never deleted."""
from datetime import timedelta
from unittest.mock import MagicMock

import pytest

from errorengine import scheduler
from errorengine.cleanup_service import cleanup_service
from errorengine.models import db, EmailLog, ErrorRecord, QueryLog
from errorengine.utils import get_utc_now
from tests import edges
from tests.helpers import make_query


@pytest.fixture(autouse=True)
def records(app):
    """
    Of each kind, one record of an hour ago and one of 100 days ago, and an active error. The tests keep them for a day.
    """
    query = make_query()
    for number, when in enumerate((get_utc_now() - timedelta(hours=1), get_utc_now() - timedelta(days=100), None)):
        db.session.add(ErrorRecord(query_id=query.id, error_hash=f'h{number}', error_data='{}', resolved_at=when))
        if when:
            db.session.add(QueryLog(query_id=query.id, status='success', executed_at=when))
            db.session.add(EmailLog(query_id=query.id, recipients='ops@x.it', sent_at=when))
    db.session.commit()


def left():
    db.session.rollback()   # only what was saved
    counts = cleanup_service.get_stats()['counts']
    return counts['query_logs'], counts['email_logs'], counts['resolved_errors'], counts['active_errors']


def test_every_night_what_is_older_than_its_retention(app, monkeypatch, caplog):
    """Each kind on its own: one that fails does not stop the others."""
    jobs = MagicMock(running=False)
    monkeypatch.setattr(scheduler, 'scheduler', jobs)
    scheduler.init_scheduler(app)
    assert jobs.task.call_args.kwargs == {'id': 'cleanup_old_records', 'hour': 3, 'minute': 0,
                                          'misfire_grace_time': 3600}
    nightly = jobs.task.return_value.call_args.args[0]
    with edges.full_disk('DELETE FROM email_logs'):
        nightly()
    assert left() == (1, 2, 1, 1) and 'Cleanup of the email logs: (sqlite3.OperationalError)' in caplog.text
    nightly()
    assert left() == (1, 1, 1, 1)


def test_by_hand_all_or_nothing(app, client, monkeypatch):
    monkeypatch.setitem(app.config, 'PROPAGATE_EXCEPTIONS', False)
    with edges.full_disk('DELETE FROM email_logs'):
        assert client.post('/api/cleanup/run').status_code == 500
    assert left() == (2, 2, 2, 1)
    assert client.post('/api/cleanup/run').get_json()['result'] == {
        'query_logs_deleted': 2, 'email_logs_deleted': 2, 'resolved_errors_deleted': 2}
    assert left() == (0, 0, 0, 1)
