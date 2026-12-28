"""
HTTP sources: the credentials from the form, the JSON path to the rows, rows that are not objects, answers that do
not end, are too large or are not quite JSON.
"""
import base64
import gzip
import time
from unittest.mock import MagicMock

import pytest
import requests

from errorengine.models import db, ErrorRecord
from errorengine.sources.data_sources import HttpSource
from tests import edges
from tests.helpers import make_connection, make_query


def read(answer, **config):
    """The columns and the rows of this answer."""
    with edges.http_request(return_value=answer):
        return HttpSource().execute({'url': 'https://api.x.com/items', **config})


def test_api_key_from_the_form_is_sent(app):
    with edges.http_request(return_value=edges.answer([{'ID': 1}])) as req:
        HttpSource().execute({'url': 'https://api.x.com/items', 'auth_type': 'api_key', 'auth_token': 'K-123'})
    assert req.call_args.kwargs['headers']['X-API-Key'] == 'K-123'


def test_api_key_in_the_query_string_is_a_parameter(app):
    """Encoded by requests, and not part of the URL that the form shows."""
    with edges.http_request(return_value=edges.answer([{'ID': 1}])) as req:
        HttpSource().execute({'url': 'https://api.x.com/items?page=1', 'auth_type': 'api_key',
                                  'auth_token': 'K&1 2', 'api_key_name': 'key', 'api_key_in': 'query'})
    sent = req.call_args.kwargs
    assert (sent['url'], sent['params']) == ('https://api.x.com/items?page=1', {'key': 'K&1 2'})
    assert 'key' not in sent['headers'] and 'X-API-Key' not in sent['headers']
    prepared = requests.Request('GET', sent['url'], params=sent['params']).prepare()
    assert prepared.url == 'https://api.x.com/items?page=1&key=K%261+2'


def test_rows_that_are_not_objects_are_a_source_failure(app):
    for body in (['A-1', 'A-2'], [{'ID': 1}, 2]):
        with edges.http_request(return_value=edges.answer(body)):
            with pytest.raises(ValueError, match='not objects with fields'):
                HttpSource().execute({'url': 'https://api.x.com/items'})


def test_a_single_object_is_a_source_failure_not_one_error(app):
    # {"status": "ok"} would be an error that never resolves
    with edges.http_request(return_value=edges.answer({'status': 'ok'})):
        with pytest.raises(ValueError, match='an object, not a list of rows: set the JSON path'):
            HttpSource().execute({'url': 'https://api.x.com/health'})


def test_the_columns_are_the_fields_of_every_row(app):
    body = [{'ID': 1, 'STATE': 'late'}, {'ID': 2, 'STATE': 'late', 'NOTE': 'only here'}]
    with edges.http_request(return_value=edges.answer(body)):
        columns, rows = HttpSource().execute({'url': 'https://api.x.com/items'})
    assert columns == ['ID', 'STATE', 'NOTE'] and rows == body


class TestJsonPath:

    def test_missing_step_is_a_source_failure(self, app):
        with edges.http_request(return_value=edges.answer({'status': 'error', 'message': 'rate limit exceeded'})):
            with pytest.raises(ValueError, match="'data' not found"):
                HttpSource().execute({'url': 'https://api.x.com', 'response_path': 'data.items'})

    def test_list_index_in_the_path(self, app):
        body = {'data': [{'rows': [{'ID': 1}, {'ID': 2}]}]}
        with edges.http_request(return_value=edges.answer(body)):
            columns, rows = HttpSource().execute({'url': 'https://api.x.com', 'response_path': 'data.0.rows'})
        assert [r['ID'] for r in rows] == [1, 2]

    def test_error_body_does_not_resolve_the_real_errors(self, app):
        query = make_query(source_type='http', email_recipients='ops@x.it')
        query.set_source_config({'url': 'https://api.x.com', 'response_path': 'data.items'})
        db.session.commit()
        from errorengine.monitor_service import monitor_service
        good = {'data': {'items': [{'ID': 1}, {'ID': 2}]}}
        bad = {'status': 'error', 'message': 'rate limit exceeded'}
        with edges.emails(return_value={'success': True}) as send:
            with edges.http_request(return_value=edges.answer(good)):
                monitor_service.check_query(query, force=True)
            with edges.http_request(return_value=edges.answer(bad)):
                result = monitor_service.check_query(query, force=True)
            with edges.http_request(return_value=edges.answer(good)):
                monitor_service.check_query(query, force=True)
        assert result['status'] == 'error'
        assert ErrorRecord.query.filter_by(query_id=query.id).count() == 2
        assert ErrorRecord.query.filter(ErrorRecord.resolved_at.isnot(None)).count() == 0
        assert send.call_count == 1


def test_http_query_with_a_leftover_connection_reads_http(app):
    """Queries switched to HTTP before 2.4 kept their database connection: HTTP wins."""
    from errorengine.sources.data_sources import execute_query_source
    from errorengine.models import DatabaseConnection
    connection = DatabaseConnection(name='ERP', db_type='sqlite', database=':memory:')
    db.session.add(connection)
    db.session.flush()
    query = make_query(source_type='http', db_connection_id=connection.id)
    query.set_source_config({'url': 'https://api.x.it/errors'})
    db.session.commit()
    with edges.http_request(return_value=edges.answer([{'ID': 1}])) as get, \
            edges.database_query() as sql:
        columns, rows = execute_query_source(query)
    assert get.called and not sql.called
    # Rows as a database gives them: no binary column, as JSON has none
    assert (columns, rows, rows[0].binary) == (['ID'], [{'ID': 1}], ())


def test_bearer_token_from_the_form_is_sent(app):
    """In the request, not in the settings: they stay as saved."""
    config = {'url': 'https://api.x.com/items', 'auth_type': 'bearer', 'auth_token': 'T-1',
              'headers': {'Accept': 'application/json'}}
    with edges.http_request(return_value=edges.answer([{'ID': 1}])) as req:
        HttpSource().execute(config)
    assert req.call_args.kwargs['headers'] == {'Accept': 'application/json', 'Authorization': 'Bearer T-1'}
    assert config['headers'] == {'Accept': 'application/json'}


def test_user_and_password_from_the_form_are_sent(app):
    """In UTF-8: requests alone would refuse a letter that latin-1 does not have."""
    config = {'url': 'https://api.x.com/items', 'auth_type': 'basic', 'auth_username': 'maría',
              'auth_token': 'pąss:1'}
    with edges.http_request(return_value=edges.answer([{'ID': 1}])) as req:
        HttpSource().execute(config)
    sent = req.call_args.kwargs
    prepared = requests.Request('GET', sent['url'], auth=sent['auth']).prepare()
    scheme, value = prepared.headers['Authorization'].split()
    assert (scheme, base64.b64decode(value).decode()) == ('Basic', 'maría:pąss:1')


@pytest.mark.parametrize('config, header, value', [
    ({'auth_type': 'bearer'}, 'Authorization', 'Bearer T-123456'),
    ({'auth_type': 'api_key', 'api_key_name': 'X-Key'}, 'X-Key', 'T-123456')])
def test_a_token_pasted_with_spaces_around(app, config, header, value):
    """No server takes them, and requests refuses a header that starts with one."""
    with edges.http_request(return_value=edges.answer([{'ID': 1}])) as req:
        HttpSource().execute({'url': 'https://api.x.com/items', 'auth_token': ' T-123456\n', **config})
    assert req.call_args.kwargs['headers'][header] == value


def test_what_goes_wrong_does_not_say_the_secrets(app):
    config = {'url': 'https://api.x.com/items', 'auth_type': 'bearer', 'auth_token': 'token-1234',
              'headers': {'X-Key': 'key 5678'}}
    for error in ("Invalid header value 'Bearer token-1234'", "Invalid header value 'key\\n5678'"):
        with edges.http_request(side_effect=requests.exceptions.InvalidHeader(error)), \
                pytest.raises(RuntimeError, match='HTTP error: Invalid header value') as failed:
            HttpSource().execute(config)
        assert '1234' not in str(failed.value) and '5678' not in str(failed.value)
    with pytest.raises(RuntimeError, match='it starts with No such token') as failed:
        read(edges.answer(b'No such token: token-1234'), **config)
    assert '1234' not in str(failed.value)


class TestTheAnswer:

    def test_one_that_never_ends_stops_at_the_time_limit_of_a_query(self, app):
        """A byte now and then: no wait is as long as HTTP_TIMEOUT_SECONDS."""
        app.config['DB_QUERY_TIMEOUT_SECONDS'] = 1
        answer = edges.answer()
        answer.raw = MagicMock(read1=lambda size, decode_content: time.sleep(0.05) or b' ')
        started = time.monotonic()
        with pytest.raises(RuntimeError, match='has not ended in 1 second, the most DB_QUERY_TIMEOUT_SECONDS allows'):
            read(answer)
        assert time.monotonic() - started < 5 and answer.raw.close.called

    def test_one_too_large_is_not_read_whole(self, app):
        """The size is the one of the text: a few KB, compressed, may be some GB."""
        app.config['HTTP_MAX_MB'] = 1
        body = b'[{"ID": 1}' + b' ' * 3 * 1024 ** 2 + b']'

        def packed():
            return edges.answer(gzip.compress(body), Content_Encoding='gzip')
        answer = packed()
        with pytest.raises(RuntimeError, match='larger than 1 MB, the most HTTP_MAX_MB allows'):
            read(answer)
        assert answer.raw.closed
        for enough in (4, 0):   # 0: no limit
            app.config['HTTP_MAX_MB'] = enough
            assert read(packed()) == (['ID'], [{'ID': 1}])

    def test_one_cut_halfway(self, app):
        answer = edges.answer(gzip.compress(b'[{"ID": 1}]')[:-12] + b'x' * 12, Content_Encoding='gzip')
        with pytest.raises(RuntimeError, match='^HTTP error: '):
            read(answer)

    @pytest.mark.parametrize('body, said', [
        (b'<html>\n  <title>Sign in</title>', 'The answer is not JSON: it starts with <html> <title>Sign in</title>'),
        (b'', 'The answer is empty, not JSON')])
    def test_one_that_is_not_json(self, app, body, said):
        with pytest.raises(RuntimeError) as failed:
            read(edges.answer(body))
        assert str(failed.value) == said

    def test_what_json_does_not_have(self, app):
        """Written by some programs all the same: as text, so that they can be saved, sent and compared."""
        body = b'[{"A": NaN, "B": -Infinity, "C": "cut \\ud83d", "D": "\\ud83d\\ude00", "E": 0.5}]'
        assert read(edges.answer(body))[1] == [{'A': 'nan', 'B': '-inf', 'C': 'cut ?', 'D': '\U0001f600', 'E': 0.5}]

    @pytest.mark.parametrize('body, declared', [
        ('[{"A": "però"}]'.encode('utf-8-sig'), 'application/json'),   # with a byte order mark, as from Excel or .NET
        ('[{"A": "però"}]'.encode('utf-8-sig'), 'application/json; charset=utf-8'),
        ('[{"A": "però"}]'.encode('latin-1'), 'application/json; charset=iso-8859-1'),
        ('[{"A": "però"}]'.encode(), 'text/html'), ('[{"A": "però"}]'.encode('utf-16'), 'text/plain')])
    def test_its_encoding(self, app, body, declared):
        assert read(edges.answer(body, Content_Type=declared))[1] == [{'A': 'però'}]


def test_a_query_without_sql_is_a_source_failure(app):
    """Saved before the form asked for it: read as no rows, it would resolve every open error."""
    from errorengine.sources.data_sources import execute_query_source
    query = make_query(sql_query='  ', db_connection_id=make_connection().id)
    with pytest.raises(ValueError, match='No SQL: write it in the query form'):
        execute_query_source(query)
