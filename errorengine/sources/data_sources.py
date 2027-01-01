"""
Reads the rows of a query from its source: a database connection, or an HTTP address that answers with JSON. The test of
a source reads them in the same way and shows the first ones.
"""
import codecs
import time
from urllib.parse import urljoin

import requests
import urllib3
from flask import current_app

from errorengine.sources.db_drivers import row_limit
from errorengine.sources.db_drivers.base import TooManyRows
from errorengine.utils import REDIRECTS, counted, forbidden_destination, redact_secrets


class DatabaseSource:
    """The SQL of the query, run on its database connection."""
    tested = 'Valid query'

    @staticmethod
    def read(query) -> tuple:
        if query.db_connection is None:
            raise ValueError("No database connection: choose one in the query form")
        return query.db_connection.execute_query(query.sql_query)


class HttpSource:
    """An HTTP/REST address, read with GET or POST, with its authentication and the JSON path to the rows."""
    tested = 'Connection successful'

    def read(self, query) -> tuple:
        return self.execute(query.get_source_config())

    def execute(self, config: dict) -> tuple:
        url = config.get('url')
        refusal = forbidden_destination(url)
        if refusal:
            raise ValueError(refusal)
        options = self._request_options(config)
        secrets = [*options['headers'].values(), config.get('auth_token')]
        try:
            # Not followed: a redirect would take the saved token and headers to the server it names
            with requests.request(url=url, allow_redirects=False, stream=True, **options) as response:
                if response.status_code in REDIRECTS:
                    target = redact_secrets(urljoin(url, response.headers.get('Location', '')), secrets)
                    raise RuntimeError(f"HTTP {response.status_code}: the server redirects to {target}. Put that "
                                       "address in the URL: redirects are not followed")
                response.raise_for_status()
                body = self._read_body(response)
        except (requests.RequestException, urllib3.exceptions.HTTPError) as e:
            raise RuntimeError(f"HTTP error: {redact_secrets(str(e), secrets)}") from None
        data = self._rows_at(self._json(response, body, secrets), config.get('response_path', ''))
        # Beyond MAX_ROWS the check stops, as with a database
        limit = row_limit()
        if limit and len(data) > limit:
            raise TooManyRows(limit)
        # The columns of all the rows: some may be only in the later ones
        return list(dict.fromkeys(field for row in data for field in row)), data

    @staticmethod
    def _read_body(response) -> bytes:
        """
        Reads the whole answer, within the time limit of a query and HTTP_MAX_MB, counted after decompression.
        HTTP_TIMEOUT_SECONDS limits each wait, not the total: a server that sends a byte now and then would hold the
        check forever.
        """
        limit, most = current_app.config['DB_QUERY_TIMEOUT_SECONDS'], current_app.config['HTTP_MAX_MB']
        body, end = bytearray(), time.monotonic() + limit
        while chunk := response.raw.read1(65536, decode_content=True):
            body += chunk
            if most and len(body) > most * 1024 ** 2:
                raise RuntimeError(f"The answer is larger than {most} MB, the most HTTP_MAX_MB allows: ask the address "
                                   "for fewer rows, or raise HTTP_MAX_MB in .env")
            if time.monotonic() > end:
                raise RuntimeError(f"The answer has not ended in {counted(limit, 'second')}, the most "
                                   "DB_QUERY_TIMEOUT_SECONDS allows")
        return bytes(body)

    @staticmethod
    def _json(response, body: bytes, secrets: list):
        """The data of the answer. NaN and the infinities, which JSON does not have, become text."""
        response._content = body
        if body.startswith(codecs.BOM_UTF8) or 'charset' not in response.headers.get('Content-Type', '').lower():
            # None: found from the first bytes, as JSON asks. requests would read a text without a charset as latin-1
            response.encoding = None
        try:
            return response.json(parse_constant=lambda name: str(float(name)))
        except requests.JSONDecodeError:
            start = redact_secrets(' '.join(response.text[:200].split())[:100], secrets)
            raise RuntimeError(f"The answer is not JSON: it starts with {start}" if start
                               else "The answer is empty, not JSON") from None

    @staticmethod
    def _request_options(config: dict) -> dict:
        """Method, headers, parameters, credentials and timeout of the request, from the settings."""
        # A copy: the token goes into the request, not into the settings
        headers = dict(config.get('headers') or {})
        token = config.get('auth_token') or ''
        auth = params = None
        auth_type = config.get('auth_type')
        if auth_type == 'basic':
            auth = ((config.get('auth_username') or '').encode(), token.encode())
        elif auth_type == 'bearer':
            headers['Authorization'] = f"Bearer {token}"
        elif auth_type == 'api_key':
            # The key is saved in auth_token, like the token of bearer
            key_name = config.get('api_key_name') or 'X-API-Key'
            if config.get('api_key_in') == 'query':
                # A parameter of the request, which requests encodes: it is not in the saved URL, which the form shows
                params = {key_name: token}
            else:
                headers[key_name] = token
        return {'method': config.get('method') or 'GET', 'headers': headers, 'params': params, 'auth': auth,
                'timeout': current_app.config['HTTP_TIMEOUT_SECONDS']}

    @staticmethod
    def _rows_at(data, response_path: str) -> list:
        """
        The rows at the JSON path (e.g. "data.items" or "data.0.rows"). A missing step is a failure of the source:
        otherwise an error message sent with HTTP 200 would count as an error, and resolve the real ones.
        """
        if response_path:
            for key in filter(None, response_path.split('.')):
                if isinstance(data, dict) and key in data:
                    data = data[key]
                elif isinstance(data, list) and key.isdigit() and int(key) < len(data):
                    data = data[int(key)]
                else:
                    raise ValueError(f"JSON response path '{response_path}': '{key}' not found in the response")
            if not isinstance(data, list):
                raise ValueError(f"JSON response path '{response_path}' does not lead to a list "
                                 f"(found {type(data).__name__})")
        # A single object, such as {"status": "ok"}, would be one error that never resolves, whatever it says
        if isinstance(data, dict):
            raise ValueError("Invalid response: an object, not a list of rows: set the JSON path to the list "
                             "(e.g. data.items)")
        if not isinstance(data, list):
            raise ValueError(f"Invalid response: expected a list, got {type(data).__name__}")
        if not all(isinstance(item, dict) for item in data):
            kind = next(type(item).__name__ for item in data if not isinstance(item, dict))
            raise ValueError(f"Invalid response: the list holds {kind} values, not objects with fields")
        return data


def _source_of(query):
    return HttpSource() if query.source_type == 'http' else DatabaseSource()


def execute_query_source(query) -> tuple:
    """Runs the query on its source; returns (columns, rows)."""
    return _source_of(query).read(query)


def test_query_source(query) -> dict:
    """Tests the source of a query by reading it; returns {'success', 'message', 'details'}."""
    source = _source_of(query)
    try:
        columns, rows = source.read(query)
    except Exception as e:
        return {'success': False, 'message': redact_secrets(str(e))}
    return {
        'success': True,
        'message': f"{source.tested}, {counted(len(rows), 'row')} returned",
        'details': {
            'columns': columns,
            'row_count': len(rows),
            'sample_rows': rows[:5]
        }
    }
