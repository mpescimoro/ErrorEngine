"""
Run now and Test in the background: the request answers at once with a job, and GET /api/jobs/<job> gives its result.
On a database file and with threads, as in production.
"""
import threading
import time

import pytest

from errorengine import jobs
from errorengine.models import db
from tests import edges
from tests.helpers import job_result, make_query


@pytest.fixture
def client(file_app):
    return file_app.test_client()


def test_a_run_answers_before_its_end_and_is_not_started_twice(client):
    """A script that repeats Run now does not pile up runs. The Test of the same query is another job."""
    run, release = f'/api/queries/{make_query().id}/run', threading.Event()

    def slow(query):
        assert release.wait(10)
        return {'status': 'success', 'query': query.name}
    with edges.checks(side_effect=slow) as checks, edges.source_test(return_value={'success': True}):
        first, again, test = client.post(run), client.post(run), client.post('/api/queries/1/test')
        assert first.status_code == 202
        assert first.get_json()['job'] == again.get_json()['job'] != test.get_json()['job']
        assert client.get(f"/api/jobs/{first.get_json()['job']}").get_json() == {'status': 'running'}
        release.set()
        assert job_result(client, first) == {'status': 'success', 'query': 'Orders'}
        assert job_result(client, test) == {'success': True} and checks.call_count == 1
        # It has ended: the next one is another job
        assert job_result(client, client.post(run)) and checks.call_count == 2


def test_a_job_that_breaks_says_why_in_its_answer_and_in_the_log(client, caplog):
    make_query()
    with edges.checks(side_effect=RuntimeError('no such column')):
        job = client.post('/api/queries/1/run').get_json()['job']
        deadline = time.monotonic() + 10
        while 'Background job failed: no such column' not in caplog.text:
            assert time.monotonic() < deadline
            time.sleep(0.01)
    assert client.get(f'/api/jobs/{job}').get_json() == {'status': 'failed', 'message': 'no such column'}


def test_a_finished_job_is_kept_for_some_minutes(client, monkeypatch):
    make_query()
    with edges.checks(return_value={}):
        first = client.post('/api/queries/1/run')
        job_result(client, first)
        for kept, status in ((600, 200), (-1, 404)):
            monkeypatch.setattr(jobs, 'KEEP_SECONDS', kept)
            job_result(client, client.post('/api/queries/1/run'))
            assert client.get(f"/api/jobs/{first.get_json()['job']}").status_code == status


def test_scripts_with_the_token(file_app, client):
    file_app.config.update(LOGIN_DISABLED=False, API_TOKEN='t' * 40, LOGIN_PASSWORD_HASH='set')
    make_query()
    client.environ_base['HTTP_AUTHORIZATION'] = f"Bearer {'t' * 40}"
    with edges.checks(return_value={'status': 'success'}):
        answer = client.post('/api/queries/1/run')
        assert job_result(client, answer) == {'status': 'success'}
    del client.environ_base['HTTP_AUTHORIZATION']
    assert client.get(f"/api/jobs/{answer.get_json()['job']}").status_code == 401


def test_what_was_deleted_before_its_turn(client):
    """With more than four jobs, the others wait for a thread."""
    query = make_query()
    release = threading.Event()
    for number in range(jobs.WORKERS):
        jobs.start(release.wait, 10, key=number)
    run, test = client.post('/api/queries/1/run'), client.post('/api/queries/1/test')
    db.session.delete(query)
    db.session.commit()
    release.set()
    assert job_result(client, run) == {'status': 'error', 'error_message': 'The query was deleted'}
    assert job_result(client, test) == {'success': False, 'message': 'The query was deleted'}
