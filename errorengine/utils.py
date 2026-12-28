"""
Helpers: the configured time zone, texts and rows, secrets out of messages, the server log file, the addresses
not called.
"""
import ipaddress
import logging
import os
import re
import socket
from datetime import datetime, timezone, time, timedelta
from urllib.parse import urlsplit, urlunsplit
from zoneinfo import ZoneInfo

from flask import current_app
from requests.utils import requote_uri
from urllib3.util import parse_url


def get_configured_timezone():
    """The ZoneInfo of TIMEZONE; UTC when it is empty, or not a time zone, which the log says at startup."""
    name = current_app.config['TIMEZONE'] or 'UTC'
    try:
        return ZoneInfo(name)
    except Exception:
        return ZoneInfo('UTC')


def get_local_now():
    """
    Current time in the configured time zone, naive: for schedules and time windows.
    """
    tz = get_configured_timezone()
    return datetime.now(timezone.utc).astimezone(tz).replace(tzinfo=None)


def get_utc_now():
    """Current UTC time, naive: the dates stored in the database."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


def utc_to_local(utc_dt):
    """Naive UTC datetime to naive local datetime."""
    if utc_dt is None:
        return None

    tz = get_configured_timezone()

    utc_aware = utc_dt.replace(tzinfo=timezone.utc)
    return utc_aware.astimezone(tz).replace(tzinfo=None)


def local_to_utc(local_dt):
    """Naive local datetime to naive UTC datetime."""
    if local_dt is None:
        return None

    tz = get_configured_timezone()

    local_aware = local_dt.replace(tzinfo=tz)
    return local_aware.astimezone(timezone.utc).replace(tzinfo=None)


def local_day_start_utc(days_ago=0):
    """
    Midnight of a local day (days_ago: 0 today, 1 yesterday...) as naive UTC,
    to compare with the stored dates.
    """
    day = get_local_now().date() - timedelta(days=days_ago)
    return local_to_utc(datetime.combine(day, time.min))


def format_local(utc_dt, fmt='%d/%m/%Y %H:%M'):
    """UTC datetime as text in the configured time zone ('' for None)."""
    if utc_dt is None:
        return ''

    local_dt = utc_to_local(utc_dt)
    return local_dt.strftime(fmt)


def format_local_now(fmt='%d/%m/%Y %H:%M:%S'):
    """Current local time as text."""
    return get_local_now().strftime(fmt)


def utc_iso(utc_dt) -> str:
    """Naive UTC datetime as ISO 8601 ending in Z (2026-11-13T17:00:00Z): it says it is UTC."""
    return utc_dt.replace(microsecond=0).isoformat() + 'Z'


# --- Texts and rows ---

def comma_list(text) -> list:
    """The items of a comma-separated text, without blanks and empty ones."""
    return [item.strip() for item in (text or '').split(',') if item.strip()]


def counted(number: int, one: str, more: str = '') -> str:
    """A number with its noun: 1 query, 3 queries."""
    return f"{number} {one if number == 1 else more or one + 's'}"


def whole_text(text: str) -> str:
    """
    The text with a ? where half a character is left, as an API that cuts a text at a length leaves it in the middle
    of an emoji: no database, email or channel takes it.
    """
    return text.encode('utf-8', 'replace').decode('utf-8')


def page_link(query, errors: bool = False) -> str:
    """
    The page of ErrorEngine that a notification is about: the active errors of a query, the query, or the dashboard
    when it is about no saved query. Empty without ERRORENGINE_URL.
    """
    address = current_app.config['URL']
    if not address:
        return ''
    if not query.id:
        return f'{address}/'
    return f'{address}/errors?query_id={query.id}' if errors else f'{address}/queries/{query.id}'


def field_value(row: dict, name: str):
    """The value of a column of a row, whatever the case of its name; None when it is not there."""
    return next((value for key, value in row.items() if key.upper() == name.upper()), None)


# --- Secrets out of messages (error texts reach logs, pages and alerts) ---

_URL_RE = re.compile(r"\b[a-z][a-z0-9+.-]*://[^\s'\"<>]+", re.I)


def _looks_like_a_secret(segment: str) -> bool:
    """A long path segment of letters and digits (a token, a key, a signature)."""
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
    Each value, its words (a message can write the blanks between them its own way, as \\n) and, of an address, its
    path and query, as saved and as sent (percent-encoded): the longest first, an address before its path. Under 4
    characters a text holds no secret, and would mask pieces of the message.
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
    Hides what may be a secret in the URLs inside a text: query string values,
    user and password, the Telegram bot token, long tokens in the path.
    The host and the rest of the path stay, so the message still says what failed.
    known: the secrets in hand (the address, token and headers of a channel), hidden first and exactly, as the
    guesses miss what does not look like a token: /hooks/catch/1234567/abcde12/ becomes /***.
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
    """What an error says in its first line, without secrets: the others, as SQLAlchemy adds, hold the statement."""
    return redact_secrets((str(error).splitlines() or [''])[0])


class RedactSecretsFilter(logging.Filter):
    """Logging filter: the same hiding for every log line, tracebacks included."""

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
    # With LOG_LEVEL=DEBUG urllib3 writes the path of every request alone, which no filter tells from other texts: in
    # the addresses of many webhooks it is the secret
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
    """
    The log file this process writes, with its rotated copies: path, number of files,
    total size and rotation rule. None when the log goes only to the console
    (development server).
    """
    null_device = os.path.abspath(os.devnull)   # e.g. the one pytest attaches: not a log file
    handler = next((h for h in logging.getLogger().handlers
                    if isinstance(h, logging.FileHandler) and h.baseFilename != null_device), None)
    if handler is None:
        return None
    path = handler.baseFilename
    max_bytes = getattr(handler, 'maxBytes', 0)
    backups = getattr(handler, 'backupCount', 0)
    sizes = []
    for name in [path] + [f"{path}.{i}" for i in range(1, backups + 1)]:
        try:
            sizes.append(os.path.getsize(name))
        except OSError:  # not created yet, or not rotated that many times
            pass
    return {
        'path': path,
        'files': len(sizes),
        'size': format_size(sum(sizes)),
        # RotatingFileHandler: no rotation when either value is 0
        'rotation': (f"new file every {format_size(max_bytes)}, the last {backups} kept"
                     if max_bytes and backups else "no rotation, the file keeps growing"),
    }


def reached_from_other_computers(host: str) -> bool:
    """Whether the address the server listens on can be reached from other computers (0.0.0.0, a name)."""
    try:
        return not ipaddress.ip_address(host.strip()).is_loopback
    except ValueError:
        return host.strip().lower() != 'localhost'


# --- Addresses called: HTTP sources and channels ---

# The answers that send the request elsewhere: HTTP sources and webhooks do not follow them
REDIRECTS = (301, 302, 303, 307, 308)

# Cloud metadata services outside the link-local network (169.254.0.0/16 and fe80::/10, refused as a whole)
METADATA_ADDRESSES = {ipaddress.ip_address('100.100.100.200'),   # Alibaba Cloud
                      ipaddress.ip_address('fd00:ec2::254')}      # AWS, over IPv6


def forbidden_destination(url):
    """
    Why an HTTP source, a webhook or Teams does not call this address; None when it does. Link-local addresses
    are where cloud servers have their metadata service (169.254.169.254), which gives the credentials of the
    machine: a source pointed there would show them. Loopback and private networks stay allowed, the usual
    home of the APIs ErrorEngine reads. A name is resolved here and requests resolves it again to connect:
    a DNS that changes its answer in between is not stopped, nor a proxy that resolves names itself.
    """
    try:
        host = parse_url((url or '').strip()).host
    except ValueError:
        return None   # requests says what is wrong with the address
    if not host:
        return None
    host = host.strip('[]')
    try:
        addresses = [ipaddress.ip_address(host.split('%')[0])]
    except ValueError:   # a name, or an address written otherwise (2852039166)
        try:
            addresses = [ipaddress.ip_address(info[4][0].split('%')[0])
                         for info in socket.getaddrinfo(host, None, proto=socket.IPPROTO_TCP)]
        except (OSError, UnicodeError, ValueError):
            return None   # not resolved here: requests fails the same way, or a proxy resolves it
    for address in addresses:
        if address.version == 6 and address.ipv4_mapped:
            address = address.ipv4_mapped
        if address.is_link_local or address in METADATA_ADDRESSES:
            shown = host if host == str(address) else f'{host} ({address})'
            return (f"The address {shown} is link-local or a cloud metadata service, which gives the "
                    "credentials of the machine: ErrorEngine does not call it")
    return None
