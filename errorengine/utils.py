"""
Helpers: the configured time zone, texts and rows, secrets kept out of messages, the server log file, the addresses that
are never called.
"""
import ipaddress
import logging
import re
import socket
from datetime import datetime, timezone, time, timedelta
from logging.handlers import RotatingFileHandler
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit
from zoneinfo import ZoneInfo

from flask import current_app
from requests.utils import requote_uri
from urllib3.util import parse_url


def get_configured_timezone():
    """TIMEZONE as a ZoneInfo, which create_app() has already checked."""
    return ZoneInfo(current_app.config['TIMEZONE'])


def get_local_now():
    """The current time in the configured time zone, naive: for schedules and time windows."""
    return utc_to_local(get_utc_now())


def get_utc_now():
    """The current UTC time, naive, like the dates stored in the database."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


def utc_to_local(utc_dt):
    """Naive UTC datetime to naive local datetime."""
    return utc_dt.replace(tzinfo=timezone.utc).astimezone(get_configured_timezone()).replace(tzinfo=None)


def local_to_utc(local_dt):
    """Naive local datetime to naive UTC datetime."""
    return local_dt.replace(tzinfo=get_configured_timezone()).astimezone(timezone.utc).replace(tzinfo=None)


def local_day_start_utc(days_ago=0):
    """Midnight of a local day (days_ago: 0 today, 1 yesterday...) as naive UTC, to compare with the stored dates."""
    day = get_local_now().date() - timedelta(days=days_ago)
    return local_to_utc(datetime.combine(day, time.min))


def format_local(utc_dt, fmt='%d/%m/%Y %H:%M'):
    """A UTC datetime as text in the configured time zone ('' for None)."""
    return utc_to_local(utc_dt).strftime(fmt) if utc_dt else ''


def format_local_now(fmt='%d/%m/%Y %H:%M:%S'):
    """The current local time as text."""
    return get_local_now().strftime(fmt)


def utc_iso(utc_dt) -> str:
    """A naive UTC datetime in ISO 8601, with the final Z that says it is UTC (2026-11-13T17:00:00Z)."""
    return utc_dt.replace(microsecond=0).isoformat() + 'Z'


# --- Texts and rows ---

def comma_list(text) -> list:
    """The items of a comma-separated text, without spaces around them and without the empty ones."""
    return [item.strip() for item in (text or '').split(',') if item.strip()]


def counted(number: int, one: str, more: str = '') -> str:
    """A number with its noun: 1 query, 3 queries."""
    return f"{number} {one if number == 1 else more or one + 's'}"


def whole_text(text: str) -> str:
    """
    The text with a ? in place of half a character: an API leaves one when it cuts a text in the middle of an emoji, and
    no database, email or channel accepts it.
    """
    return text.encode('utf-8', 'replace').decode('utf-8')


def page_link(query, errors: bool = False) -> str:
    """
    The page of ErrorEngine that a notification links: the active errors of a query, the query itself, or the dashboard
    when it is not about a saved query. Empty without ERRORENGINE_URL.
    """
    address = current_app.config['URL']
    if not address:
        return ''
    if not query.id:
        return f'{address}/'
    return f'{address}/errors?query_id={query.id}' if errors else f'{address}/queries/{query.id}'


def field_value(row: dict, name: str):
    """The value of a column in a row, whatever the case of its name; None when it is not there."""
    return next((value for key, value in row.items() if key.upper() == name.upper()), None)


# --- Secrets out of messages (error texts reach logs, pages and alerts) ---

_URL_RE = re.compile(r"\b[a-z][a-z0-9+.-]*://[^\s'\"<>]+", re.I)


def _looks_like_a_secret(segment: str) -> bool:
    """Whether a part of a path looks like a token, a key or a signature: long, with letters and digits."""
    return (len(segment) >= 24 and re.fullmatch(r'[A-Za-z0-9._~%@:-]+', segment) is not None
            and any(c.isdigit() for c in segment) and any(c.isalpha() for c in segment))


def _redact_url(url: str) -> str:
    try:
        parts = urlsplit(url)
    except ValueError:
        return '***'
    netloc = parts.netloc
    if '@' in netloc:
        netloc = '***@' + netloc.rsplit('@', 1)[1]
    path = re.sub(r'/bot[^/]+', '/bot***', parts.path)       # Telegram token
    path = '/'.join('***' if _looks_like_a_secret(s) else s for s in path.split('/'))
    query = '&'.join(p.split('=', 1)[0] + '=***' if '=' in p else p for p in parts.query.split('&')) \
        if parts.query else ''
    return urlunsplit((parts.scheme, netloc, path, query, '***' if parts.fragment else ''))


def _known_texts(values) -> list:
    """
    Each secret in the forms a message can have it: the text, its words (the spaces between them can be written in other
    ways, such as \\n) and, for an address, its path and query, as saved and as sent (percent-encoded). The longest come
    first, and an address before its path. Under 4 characters a text is no secret, and would hide pieces of the message.
    """
    texts = set()
    for value in values:
        if not isinstance(value, str):
            continue
        texts.update((value, *value.split()))
        for form in (value, requote_uri(value)):
            try:
                parts = urlsplit(form)
            except ValueError:
                continue
            if parts.scheme and parts.netloc:
                texts.update((form, parts.path, parts.query))
    return sorted((text for text in texts if len(text) >= 4), key=len, reverse=True)


def redact_secrets(text, known=()):
    """
    Hides what may be a secret in the URLs inside a text: query string values, user and password, the bot token of
    Telegram, long tokens in the path. The host and the rest of the path stay, so the message still says what failed.
    known: the secrets of a channel (address, token, headers), hidden first and exactly, because the guesses miss what
    does not look like a token: /hooks/catch/1234567/abcde12/ becomes /***.
    """
    if not text:
        return text
    text = str(text)
    for secret in _known_texts(known):
        text = text.replace(secret, '/***' if secret.startswith('/') else '***')
    text = _URL_RE.sub(lambda m: _redact_url(m.group(0)), text)
    # Paths without the host, as in "Max retries exceeded with url: /path?key=..."
    text = re.sub(r"(url: )(/[^\s'\"]+)", lambda m: m.group(1) + _redact_url(m.group(2)), text)
    # Telegram bot token anywhere (123456789:AA...)
    return re.sub(r'\bbot\d+:[\w-]+', 'bot***', text)


def first_line(error) -> str:
    """
    The first line of an error, without secrets: the next ones, in the errors of SQLAlchemy, contain the statement.
    """
    return redact_secrets((str(error).splitlines() or [''])[0])


class RedactSecretsFilter(logging.Filter):
    """Logging filter that hides the same secrets in every line of the log, tracebacks included."""

    def filter(self, record):
        message = redact_secrets(record.getMessage())
        if message != record.getMessage():
            record.msg, record.args = message, ()
        if record.exc_info and not record.exc_text:
            record.exc_text = redact_secrets(logging.Formatter().formatException(record.exc_info))
        return True


def install_log_redaction():
    """Adds the filter to every handler of the root logger (idempotent)."""
    for handler in logging.getLogger().handlers:
        if not any(isinstance(f, RedactSecretsFilter) for f in handler.filters):
            handler.addFilter(RedactSecretsFilter())
    # With LOG_LEVEL=DEBUG urllib3 logs the path of every request without its host, and no filter can tell it from other
    # text. In the addresses of many webhooks the path is the secret
    logging.getLogger('urllib3').setLevel(logging.INFO)


# --- Server log file (set up by serve.py), shown in Settings ---

def format_size(size) -> str:
    """Bytes in a readable form: 512 B, 1.5 KB, 244 KB, 10 MB."""
    value = float(size)
    for unit in ('B', 'KB', 'MB', 'GB'):
        if value < 1024 or unit == 'GB':
            break
        value /= 1024
    if unit == 'B' or value >= 10:
        return f"{value:.0f} {unit}"
    return f"{value:.1f} {unit}"


def server_log_info():
    """The log file of serve.py with its rotated copies, for Settings; None when the log goes only to the console."""
    handler = next((h for h in logging.getLogger().handlers if isinstance(h, RotatingFileHandler)), None)
    if handler is None:
        return None
    path = Path(handler.baseFilename)
    files = [path, *path.parent.glob(f'{path.name}.*')]
    return {'path': str(path), 'files': len(files), 'size': format_size(sum(file.stat().st_size for file in files)),
            'rotation': f'new file every {format_size(handler.maxBytes)}, the last {handler.backupCount} kept'}


def reached_from_other_computers(host: str) -> bool:
    """Whether other computers can reach the address that the server listens on (0.0.0.0, a name)."""
    try:
        return not ipaddress.ip_address(host.strip()).is_loopback
    except ValueError:
        return host.strip().lower() != 'localhost'


# --- Addresses called: HTTP sources and channels ---

# Answers that send the request elsewhere: HTTP sources and channels do not follow them
REDIRECTS = (301, 302, 303, 307, 308)

# Cloud metadata services outside the link-local network (169.254.0.0/16 and fe80::/10, refused as a whole)
METADATA_ADDRESSES = {ipaddress.ip_address('100.100.100.200'),   # Alibaba Cloud
                      ipaddress.ip_address('fd00:ec2::254')}      # AWS, over IPv6


def forbidden_destination(url):
    """
    Why an HTTP source or a channel must not call this address; None when it can. At link-local addresses cloud servers
    have their metadata service (169.254.169.254), which gives out the credentials of the machine: a source that points
    there would show them. Loopback and private networks are allowed, because the APIs that ErrorEngine reads are
    usually there.
    """
    try:
        host = parse_url((url or '').strip()).host
        found = socket.getaddrinfo(host.strip('[]'), None, proto=socket.IPPROTO_TCP) if host else []
    except (OSError, ValueError):
        return None   # requests will say what is wrong with the address, or a proxy resolves the name
    for *_, (address, *_) in found:
        address = ipaddress.ip_address(address.split('%')[0])
        address = getattr(address, 'ipv4_mapped', None) or address
        if address.is_link_local or address in METADATA_ADDRESSES:
            return (f"The address {host} is link-local or a cloud metadata service, which gives the credentials of "
                    "the machine: ErrorEngine does not call it")
    return None
