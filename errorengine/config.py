"""
The settings: those in .env, with their defaults, read once when ErrorEngine starts. A setting that cannot be used stops
it.
"""
import hashlib
import logging
import os
import re
import secrets
from datetime import timedelta

from errorengine import DEFAULT_DATABASE
from errorengine.utils import redact_secrets

logger = logging.getLogger(__name__)


def _setting(name: str) -> str:
    return (os.environ.get(name) or '').strip()


def _wrong(name: str, wanted: str, default):
    """Stops ErrorEngine for a setting that cannot be used, with one line that names it instead of a traceback."""
    logger.critical(redact_secrets(f"{name}={_setting(name)} in .env is not {wanted}: correct it, or remove it to use "
                                   f"the default ({default})"))
    raise SystemExit(1)


def whole_number(name: str, default: int, between: tuple) -> int:
    """A whole number from .env; the default when the setting is empty."""
    text = _setting(name)
    if text.isdecimal() and between[0] <= int(text) <= between[1]:
        return int(text)
    return _wrong(name, f'a whole number from {between[0]} to {between[1]}', default) if text else default


def flag(name: str) -> bool:
    """true or false from .env; false when the setting is empty."""
    text = _setting(name).lower()
    return text == 'true' if text in ('', 'true', 'false') else _wrong(name, 'true or false', 'false')


def _csv_separator() -> str:
    text = _setting('CSV_SEPARATOR')
    return text or ',' if text in ('', ',', ';') else _wrong('CSV_SEPARATOR', ', or ;', ',')


def _database() -> str:
    """DATABASE_URL, the file of the internal database."""
    text = _setting('DATABASE_URL') or DEFAULT_DATABASE
    return text if text.startswith('sqlite:///') else _wrong(
        'DATABASE_URL', 'the address of a SQLite file, such as sqlite:///D:/data/errorengine.db',
        'instance/errorengine.db')


def _pages_address() -> str:
    """ERRORENGINE_URL, without the slash at the end; empty means no links in the notifications."""
    text = _setting('ERRORENGINE_URL').rstrip('/')
    if not text or re.fullmatch(r'https?://[\w.:\[\]-]+', text):
        return text
    return _wrong('ERRORENGINE_URL', 'the address of a server, such as https://errors.example.com',
                  'notifications without links')


def _mail_security() -> str:
    """starttls, ssl or none. Without MAIL_SECURITY it is ssl on port 465, and starttls on the others."""
    default = 'ssl' if _setting('MAIL_PORT') == '465' else 'starttls'
    text = _setting('MAIL_SECURITY').lower() or default
    return text if text in ('starttls', 'ssl', 'none') else _wrong('MAIL_SECURITY', 'starttls, ssl or none', default)


class Config:
    # Flask signs the session cookie with it. It is new at every start, as a restart ends the sessions anyway (auth.py)
    SECRET_KEY = secrets.token_hex(32)

    # Login (single user, see auth.py)
    LOGIN_USERNAME = os.environ.get('ERRORENGINE_USER') or 'admin'
    LOGIN_PASSWORD_HASH = os.environ.get('ERRORENGINE_PASSWORD_HASH', '')
    API_TOKEN = os.environ.get('ERRORENGINE_API_TOKEN', '')  # optional, for scripts
    # Encrypts the passwords and tokens saved in the database (encryption.py); required
    ENCRYPTION_KEY = os.environ.get('ERRORENGINE_ENCRYPTION_KEY', '')
    LOGIN_DISABLED = False
    CSRF_DISABLED = False
    # The session expires after N hours of inactivity
    PERMANENT_SESSION_LIFETIME = timedelta(hours=whole_number('ERRORENGINE_SESSION_HOURS', 12, between=(1, 8760)))
    # A name for each installation: a browser sends the cookies of a computer to all of its ports, and two installations
    # on it would sign each other out
    SESSION_COOKIE_NAME = f'errorengine_{hashlib.sha256(ENCRYPTION_KEY.encode()).hexdigest()[:8]}'
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = 'Lax'
    # The cookie is sent again only when the session changes, which is when the user does something: the requests that a
    # page makes by itself do not move its expiry forward
    SESSION_REFRESH_EACH_REQUEST = False
    # Users open ErrorEngine at https://, through a reverse proxy: the session cookie then travels only over HTTPS
    HTTPS = flag('ERRORENGINE_HTTPS')
    SESSION_COOKIE_SECURE = HTTPS
    # Where users open the pages, for the links in the notifications; empty: no links
    URL = _pages_address()

    SQLALCHEMY_DATABASE_URI = _database()

    # Email through any SMTP server. MAIL_SERVER empty: email is off and the notifications go only to the channels
    MAIL_SERVER = _setting('MAIL_SERVER')
    # starttls, ssl or none (none is only for a relay on the internal network, without login)
    MAIL_SECURITY = _mail_security()
    MAIL_PORT = whole_number('MAIL_PORT', {'starttls': 587, 'ssl': 465, 'none': 25}[MAIL_SECURITY], between=(1, 65535))
    # Without a user name there is no login: for a relay that accepts this server by its address
    MAIL_USERNAME = os.environ.get('MAIL_USERNAME', '')
    MAIL_PASSWORD = os.environ.get('MAIL_PASSWORD', '')
    # Address the emails are sent from; empty: MAIL_USERNAME
    MAIL_DEFAULT_SENDER = os.environ.get('MAIL_DEFAULT_SENDER') or os.environ.get('MAIL_USERNAME', '')
    # Microsoft 365 through Graph (an Entra ID app with Mail.Send): with these three set, emails go out from
    # MAIL_DEFAULT_SENDER through Graph instead of SMTP
    M365_TENANT_ID = _setting('M365_TENANT_ID')
    M365_CLIENT_ID = _setting('M365_CLIENT_ID')
    M365_CLIENT_SECRET = os.environ.get('M365_CLIENT_SECRET', '')
    # Maximum wait for the email server (connection, login, sending)
    MAIL_TIMEOUT_SECONDS = whole_number('MAIL_TIMEOUT_SECONDS', 30, between=(1, 3600))
    # CA (or certificate) of an internal SMTP server; empty: the system certificates
    MAIL_CA_FILE = os.environ.get('MAIL_CA_FILE', '')
    # Most errors listed in a notification email. Beyond it, the email lists the first ones and says how many more there
    # are: thousands of rows make emails that servers refuse and mail programs cut. 0 = all
    EMAIL_MAX_ROWS = whole_number('EMAIL_MAX_ROWS', 100, between=(0, 100000))
    # Separator of the CSV attached when there are more: ; for Excel where the comma is the decimal separator
    CSV_SEPARATOR = _csv_separator()

    # The REST API of Flask-APScheduler stays off, as it would run any Python function. The API of ErrorEngine is in
    # pages/routes/api.py
    SCHEDULER_API_ENABLED = False
    # Queries run in parallel, so a slow source does not block the others (0 counts as 1)
    SCHEDULER_MAX_WORKERS = max(1, whole_number('SCHEDULER_MAX_WORKERS', 4, between=(0, 1000)))

    # HTTP: the longest wait for the server to send something, and the largest answer of a source (0 = no limit)
    HTTP_TIMEOUT_SECONDS = whole_number('HTTP_TIMEOUT_SECONDS', 30, between=(1, 3600))
    HTTP_MAX_MB = whole_number('HTTP_MAX_MB', 50, between=(0, 10000))

    # Database source timeouts (seconds)
    DB_CONNECT_TIMEOUT_SECONDS = whole_number('DB_CONNECT_TIMEOUT_SECONDS', 15, between=(1, 3600))
    DB_QUERY_TIMEOUT_SECONDS = whole_number('DB_QUERY_TIMEOUT_SECONDS', 300, between=(1, 86400))
    # Most rows that a query or an HTTP source may return. Beyond it the check fails and creates or resolves nothing: a
    # wrong JOIN would otherwise fill memory, the database and the emails. 0 = no limit
    MAX_ROWS = whole_number('MAX_ROWS', 10000, between=(0, 10000000))

    # Attempts before a notification is given up (after 1, 5, 15 and 60 minutes, then every hour); 1 = no retries. When
    # the service does not answer they are not used up: the notification waits for it
    NOTIFY_ATTEMPTS = max(1, whole_number('NOTIFY_ATTEMPTS', 5, between=(0, 1000)))

    # Alert when a query cannot read its source this many times in a row; 0 = no alert. After a failure the scheduler
    # tries again at the next round, then after 1, 2, 4... minutes, up to an hour
    MONITOR_FAILURE_THRESHOLD = whole_number('MONITOR_FAILURE_THRESHOLD', 3, between=(0, 1000))
    # Recipients of these alerts, comma-separated; if empty, those of the query
    ADMIN_EMAILS = os.environ.get('ERRORENGINE_ADMIN_EMAILS', '')

    # Days to keep the run logs, the email log and the resolved errors: every night the cleanup deletes the older ones
    LOG_RETENTION_DAYS = whole_number('LOG_RETENTION_DAYS', 30, between=(0, 36500))
    EMAIL_LOG_RETENTION_DAYS = whole_number('EMAIL_LOG_RETENTION_DAYS', 90, between=(0, 36500))
    RESOLVED_ERRORS_RETENTION_DAYS = whole_number('RESOLVED_ERRORS_RETENTION_DAYS', 60, between=(0, 36500))

    # For the dates, the schedules and the statistics
    TIMEZONE = _setting('TIMEZONE') or 'UTC'


class DevelopmentConfig(Config):
    DEBUG = True


class ProductionConfig(Config):
    DEBUG = False


class TestingConfig(Config):
    TESTING = True
    DEBUG = True

    # In-memory database for fast tests (the scheduler does not start with TESTING)
    SQLALCHEMY_DATABASE_URI = 'sqlite:///:memory:'
    # A key for the tests only
    ENCRYPTION_KEY = 'wwS1YF4NDS-lYLzKPezGSYzMoD7ZvoQbkJkUE50mcKk='

    # No sign-in and no CSRF check in the tests: tests/test_auth.py turns them back on
    LOGIN_DISABLED = True
    CSRF_DISABLED = True

    MAIL_SERVER = 'localhost'
    MAIL_PORT = 25
    MAIL_SECURITY = 'ssl'
    M365_TENANT_ID = M365_CLIENT_ID = M365_CLIENT_SECRET = ''
    MAIL_USERNAME = 'test@test.com'
    MAIL_PASSWORD = 'test'
    MAIL_DEFAULT_SENDER = 'test@test.com'

    LOG_RETENTION_DAYS = 1
    EMAIL_LOG_RETENTION_DAYS = 1
    RESOLVED_ERRORS_RETENTION_DAYS = 1


config = {
    'development': DevelopmentConfig,
    'production': ProductionConfig,
    'testing': TestingConfig,
}
