"""
The secrets in the forms of queries, connections and channels. A saved one is not sent back to the browser: (saved), or
an empty field, keeps it, and only for the server it was typed for.
"""
import json

from urllib3.util import parse_url

from errorengine.encryption import decrypt


def database_server(host, port, database) -> tuple:
    """
    Where a database connection goes, to compare it with the saved one: its password goes only there. In Oracle,
    settings of the connection can follow a ? in the service name, among them a proxy to go through.
    """
    return (host or '').strip().lower(), port, (database or '').partition('?')[2]


def json_object(text: str):
    """The JSON object typed in a form field ({} when empty); None when the text is not one."""
    try:
        value = json.loads(text) if text else {}
    except ValueError:
        return None
    return value if isinstance(value, dict) else None


# What a form shows in place of a saved header value. Sent back, it keeps that value
SAVED = '(saved)'


def masked_headers(headers) -> str:
    """The saved headers as the form shows them: their names, with (saved) for every value."""
    return json.dumps({name: SAVED for name in headers}, ensure_ascii=False) if headers else ''


def password_in(url) -> bool:
    """Whether an address contains a user name or a password, such as https://user:password@host."""
    try:
        return bool(parse_url((url or '').strip()).auth)
    except ValueError:
        return False


def server_of(url) -> tuple:
    r"""
    Scheme, host and port of an address, as requests reads it to connect. urlsplit reads some addresses differently:
    http://B\@A/ is A for urlsplit, and B for requests.
    """
    try:
        parts = parse_url((url or '').strip())
    except ValueError:   # a port that is not a number, an address that cannot be read
        return '', url, None
    scheme = (parts.scheme or '').lower()
    return scheme, (parts.host or '').lower(), parts.port or {'http': 80, 'https': 443}.get(scheme)


def headers_from_form(text: str, saved: dict, moved: bool, problems: list) -> dict:
    """
    The headers typed in a form, a JSON object. (saved) keeps the value saved under that name, still encrypted, unless
    the address has moved to another server.
    """
    headers = json_object(text.strip())
    if headers is None:
        problems.append('Headers must be a JSON object, e.g. {"Authorization": "Bearer xxx"}')
        return saved
    for name, value in headers.items():
        if not isinstance(value, str):   # {"X-Version": 2}: every request would fail
            problems.append(f'Header {name}: put its value between quotes')
            continue
        value = headers[name] = value.strip()   # pasted with a space around it, no server accepts it
        if value != SAVED:
            continue
        if name not in saved:
            problems.append(f'Header {name}: no value saved under this name, type it')
        elif moved:
            problems.append(f'Header {name}: the address is on another server, type its value again')
        else:
            headers[name] = saved[name]
    return headers


def saved_server(encrypted_url):
    """The server of a saved address; None when it cannot be read."""
    try:
        return server_of(decrypt(encrypted_url))
    except ValueError:
        return None
