"""
The secrets of the forms, of the pages and of the types of channel: a saved one does not go back to the
browser, where (saved) or an empty field keeps it, and a typed one goes only to the server it was typed for.
"""
import json

from urllib3.util import parse_url

from errorengine.encryption import PREFIX, decrypt


def database_server(host, port) -> tuple:
    """Host and port of a database connection, to compare them: its saved password goes only there."""
    return (host or '').strip().lower(), port


def json_object(text: str):
    """The JSON object typed in a form field ({} when empty); None when the text is not one."""
    try:
        value = json.loads(text) if text else {}
    except ValueError:
        return None
    return value if isinstance(value, dict) else None


# In the forms in place of a saved header value, which does not go back to the browser: sent back, it keeps it
SAVED = '(saved)'
# A secret typed as ErrorEngine saves it, encrypted (from a backup or the database), would be decrypted and sent
# to the server of the form: a saved secret is kept with an empty field or (saved), never its encrypted text
ENCRYPTED_TYPED = 'that is a secret as ErrorEngine saves it, encrypted: type the secret itself'


def encrypted_text(value) -> bool:
    """Whether a value typed in a form is a secret as ErrorEngine saves it (see ENCRYPTED_TYPED)."""
    return isinstance(value, str) and value.startswith(PREFIX)


def masked_headers(headers) -> str:
    """The saved headers as the form shows them: the names, every value (saved)."""
    if not isinstance(headers, dict) or not headers:
        return ''
    return json.dumps({name: SAVED for name in headers}, ensure_ascii=False)


def password_in(url) -> bool:
    """Whether an address holds a user name or a password, as https://user:password@host."""
    try:
        return bool(parse_url((url or '').strip()).auth)
    except ValueError:
        return False


def server_of(url) -> tuple:
    """
    Scheme, host and port of an address as requests reads it to connect: a saved secret goes only to the server
    it was typed for. urlsplit reads some addresses otherwise: http://B\\@A/ is A for it, B for requests.
    """
    try:
        parts = parse_url((url or '').strip())
    except ValueError:   # a port that is not a number, an address that cannot be read
        return '', url, None
    scheme = (parts.scheme or '').lower()
    return scheme, (parts.host or '').lower(), parts.port or {'http': 80, 'https': 443}.get(scheme)


def headers_from_form(text: str, kept, problems: list, example: str, elsewhere=()):
    """
    The headers typed, a JSON object, in which (saved) keeps the value saved under that name, encrypted as it
    is: kept has the saved ones, elsewhere the names of those left behind as the address went to another
    server. Text that is not a JSON object: a problem, and the saved headers.
    """
    kept = kept if isinstance(kept, dict) else {}
    headers = json_object(text)
    if headers is None:
        problems.append(f'Headers must be a JSON object, e.g. {example}')
        return kept
    for name, value in headers.items():
        if isinstance(value, str):
            value = headers[name] = value.strip()   # pasted with a space around, no server takes it
        if encrypted_text(value):
            problems.append(f'Header {name}: {ENCRYPTED_TYPED}')
        if value != SAVED:
            continue
        if name in kept:
            headers[name] = kept[name]
        elif name in elsewhere:
            problems.append(f'Header {name}: the address is on another server, type its value again')
        else:
            problems.append(f'Header {name}: no value saved under this name, type it')
    return headers


def saved_server(encrypted_url):
    """The server of a saved address; None when it cannot be read."""
    try:
        return server_of(decrypt(encrypted_url))
    except ValueError:
        return None
