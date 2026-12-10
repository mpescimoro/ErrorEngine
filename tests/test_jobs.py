"""
Run now and Test in the background: the request answers at once with a job, the result comes from
GET /api/jobs/<job>, in a thread of their own (on a database file, as in production).
"""
import threading
from unittest.mock import patch

import pytest

import jobs
from models import db
from tests.helpers import job_result, make_query


@pytest.fixture
def threaded(file_app):
    """The app on a database file, with Run now and Test in their own threads."""
    db.create_all()
    file_app.config['JOBS_INLINE'] = False
    return file_app


def test_run_now_answers_before_the_check_ends(threaded):
    client = threaded.test_client()
    query = make_query(email_recipients='')
    release, started = threading.Event(), threading.Event()

    def slow_check(checked, force=False):
        started.set()
        assert release.wait(10)
        return {'status': 'success', 'rows_returned': 0, 'new_errors': 0, 'query': checked.name,
                'thread': threading.current_thread().name}

    with patch('routes.api.monitor_service.check_query', side_effect=slow_check):
        response = client.post(f'/api/queries/{query.id}/run')
        assert response.status_code == 202 and started.wait(10)
        job = response.get_json()['job']
        assert client.get(f'/api/jobs/{job}').get_json() == {'status': 'running'}
        release.set()
        result = job_result(client, response)
    assert result['query'] == 'Orders' and result['thread'].startswith('job')


def test_a_second_run_while_one_goes_on_gets_the_same_job(threaded):
    """A script that repeats Run now does not pile up runs; the Test of the same query is another job."""
    client = threaded.test_client()
    query = make_query(email_recipients='')
    release, started = threading.Event(), threading.Event()
    calls = []

    def slow_check(checked, force=False):
        calls.append(checked.id)
        started.set()
        assert release.wait(10)
        return {'status': 'success'}

    with patch('routes.api.monitor_service.check_query', side_effect=slow_check), \
            patch('routes.api.test_query_source', return_value={'success': True}):
        first = client.post(f'/api/queries/{query.id}/run')
        assert started.wait(10)
        again = client.post(f'/api/queries/{query.id}/run')
        test = client.post(f'/api/queries/{query.id}/test')
        assert again.get_json()['job'] == first.get_json()['job'] != test.get_json()['job']
        release.set()
        assert job_result(client, first) == {'status': 'success'} and job_result(client, test) == {'success': True}
        # Once it has ended, a new run is a new job
        assert job_result(client, client.post(f'/api/queries/{query.id}/run')) == {'status': 'success'}
    assert calls == [query.id, query.id]


def test_a_job_that_breaks_says_why(threaded):
    client = threaded.test_client()
    query = make_query()
    with patch('routes.api.monitor_service.check_query', side_effect=RuntimeError('source gone')):
        job = client.post(f'/api/queries/{query.id}/run').get_json()['job']
        for _ in range(500):
            answer = client.get(f'/api/jobs/{job}').get_json()
            if answer['status'] != 'running':
                break
            threading.Event().wait(0.02)
    assert answer == {'status': 'failed', 'message': 'source gone'}


def test_a_job_that_breaks_is_in_the_log_and_one_that_works_is_not(app, caplog):
    import logging
    with caplog.at_level(logging.ERROR, logger='jobs'):
        jobs.start(lambda: 1 / 0)
        assert 'Background job failed: division by zero' in caplog.text
        caplog.clear()
        jobs.start(lambda: 'done')
    assert 'Background job failed' not in caplog.text


def test_unknown_and_forgotten_jobs(threaded, monkeypatch):
    client = threaded.test_client()
    response = client.get('/api/jobs/nope')
    assert response.status_code == 404
    assert 'unknown, or finished more than 10 minutes ago' in response.get_json()['message']
    query = make_query()
    with patch('routes.api.monitor_service.check_query', return_value={'status': 'success'}):
        first = client.post(f'/api/queries/{query.id}/run')
        job_result(client, first)
        # Another job started after the wait: the first one, finished, is forgotten
        monkeypatch.setattr(jobs, 'KEEP_SECONDS', -1)
        job_result(client, client.post(f'/api/queries/{query.id}/run'))
    assert client.get(f"/api/jobs/{first.get_json()['job']}").status_code == 404


def test_scripts_with_the_token_read_the_job(threaded):
    from werkzeug.security import generate_password_hash
    threaded.config.update(LOGIN_DISABLED=False, API_TOKEN='t' * 40,
                           LOGIN_PASSWORD_HASH=generate_password_hash('secret', method='pbkdf2:sha256:1000'))
    client = threaded.test_client()
    query = make_query()
    auth = {'Authorization': f"Bearer {'t' * 40}"}
    with patch('routes.api.monitor_service.check_query', return_value={'status': 'success'}):
        response = client.post(f'/api/queries/{query.id}/run', headers=auth)
        assert response.status_code == 202
        job = response.get_json()['job']
        for _ in range(500):
            answer = client.get(f'/api/jobs/{job}', headers=auth)
            if answer.get_json()['status'] != 'running':
                break
            threading.Event().wait(0.02)
    assert answer.status_code == 200 and answer.get_json() == {'status': 'done', 'result': {'status': 'success'}}
    assert client.get(f'/api/jobs/{job}').status_code == 401
