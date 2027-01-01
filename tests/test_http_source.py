"""
HTTP sources: the request with the credentials of the form, where the rows are in the answer, answers that never end,
are too large or are not quite JSON, redirects, and the test in the form.
"""
import base64
import gzip
import re
import time
from unittest.mock import MagicMock

import pytest
import requests

from errorengine.models import db, MonitoredQuery
from errorengine.sources.data_sources import HttpSource, execute_query_source
from errorengine.sources.db_drivers.base import TooManyRows
from tests import edges
from tests.helpers import job_result, make_connection, make_query

URL = 'https://api.x.com/items?page=1'


@pytest.fixture(autouse=True)
def context(app):
    """The settings are those of the app."""


def read(body, url=URL, headers=None, **config):
    """The columns and the rows of an answer with this body, or of this answer."""
    answer = body if isinstance(body, requests.Response) else edges.answer(body, **(headers or {}))
    with edges.http_request(return_value=answer):
        return HttpSource().execute({'url': url, **config})


@pytest.mark.parametrize('config, url, headers', [
    ({'headers': {'X-Site': 'north'}}, URL, {'X-Site': 'north'}),
    ({'auth_type': 'bearer', 'auth_token': 'T-1'}, URL, {'Authorization': 'Bearer T-1'}),
    ({'auth_type': 'api_key', 'auth_token': 'K-1'}, URL, {'X-API-Key': 'K-1'}),
    ({'auth_type': 'api_key', 'auth_token': 'K-1', 'api_key_name': 'X-Key'}, URL, {'X-Key': 'K-1'}),
    ({'auth_type': 'api_key', 'auth_token': 'K&1 2', 'api_key_name': 'key', 'api_key_in': 'query'},
     URL + '&key=K%261+2', {}),
    # In UTF-8: requests alone would refuse a letter that latin-1 does not have
    ({'method': 'POST', 'auth_type': 'basic', 'auth_username': 'maría', 'auth_token': 'pąss:1'}, URL,
     {'Authorization': 'Basic ' + base64.b64encode('maría:pąss:1'.encode()).decode()}),
])
def test_the_request(app, config, url, headers):
    app.config['HTTP_TIMEOUT_SECONDS'] = 9
    with edges.http_request(return_value=edges.answer([])) as request:
        assert HttpSource().execute({'url': URL, **config}) == ([], [])
    given = request.call_args.kwargs
    assert (given['timeout'], given['allow_redirects'], given['stream']) == (9, False, True)
    sent = requests.Request(**{name: given[name] for name in ('method', 'url', 'headers', 'params', 'auth')}).prepare()
    sent.headers.pop('Content-Length', None)   # 0, for a POST without a body
    assert (sent.method, sent.url, dict(sent.headers)) == (config.get('method', 'GET'), url, headers)


class TestTheRows:

    def test_the_columns_are_the_fields_of_every_row(self):
        rows = [{'ID': 1, 'STATE': 'late'}, {'ID': 2, 'NOTE': 'only here'}]
        for body, path in ((rows, ''), ({'data': [{'rows': rows}]}, 'data.0.rows')):
            assert read(body, response_path=path) == (['ID', 'STATE', 'NOTE'], rows)

    @pytest.mark.parametrize('body, path, says', [
        # Taken as rows, {"status": "ok"} would be an error that never resolves, and would resolve the real ones
        ({'status': 'ok'}, '', 'an object, not a list of rows: set the JSON path'),
        ({'status': 'error'}, 'data.items', "'data' not found"), ({'data': []}, 'data.0', "'0' not found"),
        ({'data': {'pages': 3}}, 'data', "'data' does not lead to a list (found dict)"),
        ('a text', '', 'expected a list, got str'), ([{'ID': 1}, 2], '', 'the list holds int values'),
    ])
    def test_an_answer_without_rows_is_a_failure(self, body, path, says):
        with pytest.raises(ValueError, match=re.escape(says)):
            read(body, response_path=path)

    def test_past_the_limit_of_rows(self, app):
        app.config['MAX_ROWS'] = 2
        assert len(read([{'ID': 1}, {'ID': 2}])[1]) == 2
        with pytest.raises(TooManyRows, match='more than 2 rows'):
            read([{'ID': 1}, {'ID': 2}, {'ID': 3}])
        app.config['MAX_ROWS'] = 0   # no limit
        assert len(read([{'ID': 1}] * 3)[1]) == 3

    def test_a_query_with_nothing_to_read_is_a_failure(self):
        """An older database can have one: read as no rows, it would resolve every open error."""
        with pytest.raises(ValueError, match='No database connection: choose one in the query form'):
            execute_query_source(make_query())
        with pytest.raises(RuntimeError, match="Invalid URL 'None'"):
            execute_query_source(make_query('Problems', source_type='http'))

    def test_a_query_changed_to_http_reads_http(self):
        """Even with a connection, which an older database can have left in it."""
        query = make_query(source_type='http', db_connection_id=make_connection().id)
        query.set_source_config({'url': URL})
        with edges.http_request(return_value=edges.answer([{'ID': 1}])):
            assert execute_query_source(query) == (['ID'], [{'ID': 1}])


class TestTheAnswer:

    def test_one_that_never_ends_stops_at_the_time_limit_of_a_query(self, app):
        """It sends a byte now and then, so no wait is as long as HTTP_TIMEOUT_SECONDS."""
        app.config['DB_QUERY_TIMEOUT_SECONDS'] = 0.2
        answer = edges.answer()
        answer.raw = MagicMock(read1=lambda size, decode_content: time.sleep(0.05) or b' ')
        with pytest.raises(RuntimeError, match='has not ended in 0.2 seconds, the most DB_QUERY_TIMEOUT_SECONDS'):
            read(answer)
        assert answer.raw.close.called

    def test_one_too_large_is_not_read_whole(self, app):
        """The size is that of the text: a few KB, compressed, can become some GB."""
        body = gzip.compress(b'[{"ID": 1}' + b' ' * 3 * 1024 ** 2 + b']')
        app.config['HTTP_MAX_MB'] = 1
        with pytest.raises(RuntimeError, match='larger than 1 MB, the most HTTP_MAX_MB allows'):
            read(body, headers={'Content_Encoding': 'gzip'})
        for enough in (4, 0):   # 0: no limit
            app.config['HTTP_MAX_MB'] = enough
            assert read(body, headers={'Content_Encoding': 'gzip'})[1] == [{'ID': 1}]

    @pytest.mark.parametrize('body, encoding, said', [
        (b'<html>\n  <title>Sign in, token-1234</title>', '', 'it starts with <html> <title>Sign in, ***</title>'),
        (b'', '', 'The answer is empty, not JSON'),
        (gzip.compress(b'[{"ID": 1}]')[:-12] + b'x' * 12, 'gzip', 'HTTP error: '),   # cut halfway
    ])
    def test_one_that_is_not_json(self, body, encoding, said):
        with pytest.raises(RuntimeError, match=re.escape(said)):
            read(body, headers={'Content_Encoding': encoding}, auth_type='bearer', auth_token='token-1234')

    def test_an_error_does_not_say_the_secrets(self):
        error = requests.exceptions.InvalidHeader("Invalid header value 'key\\n5678', 'Bearer token-1234'")
        with edges.http_request(side_effect=error), pytest.raises(RuntimeError) as failed:
            HttpSource().execute({'url': URL, 'auth_type': 'bearer', 'auth_token': 'token-1234',
                                  'headers': {'X-Key': 'key 5678'}})
        assert str(failed.value) == r"HTTP error: Invalid header value 'key\n***', '***'"

    def test_a_number_that_json_does_not_have_is_read_as_text(self):
        """Some programs write one all the same. As a text it can be saved, sent and compared."""
        assert read(b'[{"A": NaN, "B": -Infinity, "C": 0.5}]')[1] == [{'A': 'nan', 'B': '-inf', 'C': 0.5}]

    @pytest.mark.parametrize('encoding, declared', [
        ('utf-8', 'text/html'), ('utf-16', 'text/plain'), ('latin-1', 'application/json; charset=iso-8859-1'),
        ('utf-8-sig', 'application/json; charset=utf-8'),   # with a byte order mark, as from Excel or .NET
    ])
    def test_its_encoding(self, encoding, declared):
        assert read('[{"A": "però"}]'.encode(encoding), headers={'Content_Type': declared})[1] == [{'A': 'però'}]

    def test_a_redirect_is_not_followed(self):
        """It would take the saved token and headers to the server it names."""
        elsewhere = edges.answer(status=307, url=URL, Location='/new?key=secret')
        with pytest.raises(RuntimeError, match=r'redirects to https://api.x.com/new\?key=\*\*\*. Put that address'):
            read(elsewhere)


class TestTheTestOfTheForm:
    """Test source: reads the source once, with the fields as they are in the form, and saves nothing."""

    FORM = {'source_url': URL, 'source_method': 'GET', 'source_auth_type': 'bearer', 'source_auth_token': ' T-1 ',
            'source_headers': '{"X-Site": "north"}', 'source_response_path': 'data', 'query_id': None,
            'key_fields': 'id'}
    ROWS = [{'id': 1, 'state': 'late'}, {'id': 1, 'lines': [1, 2]}, {'id': 2}]

    def ask(self, client, **fields):
        with edges.http_request(return_value=edges.answer({'data': self.ROWS})) as sent:
            return job_result(client, client.post('/api/sources/test', json={**self.FORM, **fields})), sent

    def test_it_reads_the_source_as_typed(self, client):
        result, sent = self.ask(client)
        assert result == {'valid': True, 'columns': ['id', 'state', 'lines'], 'row_count': 3, 'errors': 2,
                          'sample_rows': self.ROWS, 'error': None}
        assert sent.call_args.kwargs['headers'] == {'X-Site': 'north', 'Authorization': 'Bearer T-1'}
        assert MonitoredQuery.query.count() == 0
        result, sent = self.ask(client, source_url='ftp://api.x.com/')
        assert 'URL: an address that starts with http:// or https://' in result['error'] and not sent.called

    def test_the_saved_secrets_go_only_to_the_server_they_were_saved_for(self, client):
        query = make_query(source_type='http')
        query.set_source_config({'url': 'https://api.x.com/old', 'auth_type': 'bearer', 'auth_token': 'saved-token',
                                 'headers': {'X-Site': 'saved-value'}})
        db.session.commit()
        as_saved = {'query_id': str(query.id), 'source_auth_token': '', 'source_headers': '{"X-Site": "(saved)"}'}
        _, sent = self.ask(client, **as_saved)
        assert sent.call_args.kwargs['headers'] == {'X-Site': 'saved-value', 'Authorization': 'Bearer saved-token'}
        result, sent = self.ask(client, **as_saved, source_url='https://elsewhere.com/items')
        assert 'the URL is on another server, type it again' in result['error'] and not sent.called
