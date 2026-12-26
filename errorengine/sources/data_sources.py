"""
Where the rows of a query come from: its database connection, or an HTTP address that answers with JSON. A type
of source reads the rows of a query, and the test of a source shows that read.
"""
import logging
import requests
from urllib.parse import urljoin
from flask import current_app
from errorengine.sources.db_drivers import TooManyRows, row_limit
from errorengine.sources.db_drivers.base import Row
from errorengine.utils import forbidden_destination, redact_secrets

logger = logging.getLogger(__name__)

# The answers that send the request elsewhere: HTTP sources and webhooks do not follow them
REDIRECTS = (301, 302, 303, 307, 308)


def _default_http_timeout() -> int:
    """Timeout of HTTP calls: HTTP_TIMEOUT_SECONDS from the configuration (default 30 s)."""
    try:
        return current_app.config.get('HTTP_TIMEOUT_SECONDS', 30)
    except RuntimeError:  # outside the Flask context
        return 30


class DatabaseSource:
    """The SQL of the query, run on its database connection."""
    tested = 'Valid query'

    @staticmethod
    def read(query) -> tuple:
        return _connection(query).execute_query(query.sql_query)


class HttpSource:
    """An HTTP/REST address, read with GET or POST, its authentication, and the JSON path to the rows."""
    tested = 'Connection successful'

    def read(self, query) -> tuple:
        return self.execute(query.get_source_config())

    def execute(self, config: dict) -> tuple:
        url = config.get('url')
        if not url:
            raise ValueError("URL not specified")
        refusal = forbidden_destination(url)
        if refusal:
            raise ValueError(refusal)
        try:
            # Followed, a redirect would take the saved token and headers to the server it names
            response = requests.request(url=url, allow_redirects=False, **self._request_options(config))
            if response.status_code in REDIRECTS:
                target = redact_secrets(urljoin(response.url or url, response.headers.get('Location', '')))
                raise RuntimeError(f"HTTP {response.status_code}: the server redirects to {target}. Put that "
                                   "address in the URL: redirects are not followed")
            response.raise_for_status()
            data = self._rows_at(response.json(), config.get('response_path', ''))
        except requests.RequestException as e:
            raise RuntimeError(f"HTTP error: {redact_secrets(str(e))}")
        # Past MAX_ROWS the check stops, as for a database
        limit = row_limit()
        if limit and len(data) > limit:
            raise TooManyRows(limit)
        # The fields of every row: one that only later rows have is a column too
        return list(dict.fromkeys(field for row in data for field in row)), [Row(row) for row in data]

    @staticmethod
    def _request_options(config: dict) -> dict:
        """Method, headers, body, parameters, credentials and timeout of the request, from the settings."""
        method = config.get('method', 'GET').upper()
        # A copy: the token goes into the request, not into the settings
        headers = dict(config.get('headers') or {})
        body = config.get('body')
        params = body if method == 'GET' and body else None
        auth = None
        auth_type = config.get('auth_type')
        if auth_type == 'basic':
            auth = (config.get('auth_username', ''), config.get('auth_password', ''))
        elif auth_type == 'bearer':
            headers['Authorization'] = f"Bearer {config.get('auth_token', '')}"
        elif auth_type == 'api_key':
            key_name = config.get('api_key_name') or 'X-API-Key'
            # Saved in auth_token, as the token of bearer
            key_value = config.get('auth_token', '')
            if config.get('api_key_in') == 'query':
                # A parameter of the request, encoded by requests: not part of the saved URL, shown by the form
                params = {**(params if isinstance(params, dict) else {}), key_name: key_value}
            else:
                # Default: header
                headers[key_name] = key_value
        return {'method': method, 'headers': headers, 'json': body if method in ('POST', 'PUT', 'PATCH') else None,
                'params': params, 'auth': auth, 'timeout': config.get('timeout') or _default_http_timeout()}

    @staticmethod
    def _rows_at(data, response_path: str) -> list:
        """
        The rows at the JSON path (e.g. "data.items" or "data.0.rows"). A missing step is a source failure: an
        error body answered with HTTP 200 would otherwise become an error and resolve the real ones.
        """
        if response_path:
            for key in response_path.split('.'):
                if not key:
                    continue
                if isinstance(data, dict) and key in data:
                    data = data[key]
                elif isinstance(data, list) and key.isdigit() and int(key) < len(data):
                    data = data[int(key)]
                else:
                    raise ValueError(f"JSON response path '{response_path}': '{key}' not found in the response")
            if not isinstance(data, list):
                raise ValueError(f"JSON response path '{response_path}' does not lead to a list "
                                 f"(found {type(data).__name__})")
        # A single object would be one error that never resolves, whatever it says ({"status": "ok"})
        if isinstance(data, dict):
            raise ValueError("Invalid response: an object, not a list of rows: set the JSON path to the list "
                             "(e.g. data.items)")
        if not isinstance(data, list):
            raise ValueError(f"Invalid response: expected a list, got {type(data).__name__}")
        if not all(isinstance(item, dict) for item in data):
            kind = next(type(item).__name__ for item in data if not isinstance(item, dict))
            raise ValueError(f"Invalid response: the list holds {kind} values, not objects with fields")
        return data


def _connection(query):
    from errorengine.models import db, DatabaseConnection
    if not query.db_connection_id:
        raise ValueError("No database connection: choose one in the query form")
    conn = db.session.get(DatabaseConnection, query.db_connection_id)
    if not conn:
        raise ValueError(f"Database connection {query.db_connection_id} not found")
    return conn


# The types of source, by the source_type of a query: any other type reads its database
SOURCES = {'database': DatabaseSource(), 'http': HttpSource()}


def _source_of(query):
    return SOURCES.get(query.source_type, SOURCES['database'])


def execute_query_source(query) -> tuple:
    """
    Runs the query on its source; returns (columns, rows). The source type decides: an
    HTTP query may still have the connection it had before being switched to HTTP.
    """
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
        'message': f'{source.tested}, {len(rows)} rows returned',
        'details': {
            'columns': columns,
            'row_count': len(rows),
            'sample_rows': rows[:5]
        }
    }
