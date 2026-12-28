"""
ErrorEngine application configuration
"""
import hashlib
import logging
import os
import re
import secrets
from datetime import timedelta

from errorengine import DEFAULT_DATABASE

logger = logging.getLogger(__name__)


def whole_number(name: str, default: int, between: tuple = None) -> int:
    """
    A whole number from .env, the default when the setting is empty. Anything else stops
    ErrorEngine with a line that names the setting, instead of a traceback.
    """
    text = (os.environ.get(name) or '').strip()
    if not text:
        return default
    try:
        value = int(text)
        if between is None or between[0] <= value <= between[1]:
            return value
    except ValueError:
        pass
    span = f' from {between[0]} to {between[1]}' if between else ''
    logger.critical(f"{name}={text} in .env is not a whole number{span}: "
                    f"correct it, or remove it for the default ({default})")
    raise SystemExit(1)


def flag(name: str) -> bool:
    """
    true or false from .env, false when the setting is empty. Anything else stops ErrorEngine
    with a line that names the setting, as whole_number does.
    """
    text = (os.environ.get(name) or '').strip()
    if text.lower() in ('', 'false'):
        return False
    if text.lower() == 'true':
        return True
    logger.critical(f"{name}={text} in .env is not true or false: "
                    "correct it, or remove it for the default (false)")
    raise SystemExit(1)


def _csv_separator() -> str:
    """, or ; from .env, the comma when the setting is empty. Anything else stops ErrorEngine, as whole_number does."""
    text = (os.environ.get('CSV_SEPARATOR') or '').strip()
    if text in ('', ',', ';'):
        return text or ','
    logger.critical(f"CSV_SEPARATOR={text} in .env is not , or ;: correct it, or remove it for the default (,)")
    raise SystemExit(1)


def _pages_address() -> str:
    """
    ERRORENGINE_URL, without a slash at the end; empty: no links. Anything that is not the address of a server stops
    ErrorEngine, as whole_number does. Its value is not in the message: it could hold a password.
    """
    text = (os.environ.get('ERRORENGINE_URL') or '').strip().rstrip('/')
    if not text or re.fullmatch(r'https?://[\w.:\[\]-]+', text):
        return text
    logger.critical("ERRORENGINE_URL in .env is not the address of a server, such as https://errors.example.com: "
                    "correct it, or remove it for the default (notifications without links)")
    raise SystemExit(1)


def _mail_security():
    """starttls, ssl or none; without MAIL_SECURITY, ssl on port 465 and starttls on the others."""
    value = (os.environ.get('MAIL_SECURITY') or '').strip().lower()
    if value:
        return value
    return 'ssl' if (os.environ.get('MAIL_PORT') or '').strip() == '465' else 'starttls'


def _mail_port(security: str) -> int:
    """MAIL_PORT, or the usual port of that encryption."""
    return whole_number('MAIL_PORT', {'ssl': 465, 'none': 25}.get(security, 587), between=(1, 65535))


class Config:
    # Flask: signs the session cookie. New at every start, as a restart ends the sessions anyway (auth.py)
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
    # A name for each installation: a browser sends the cookies of a computer to all its ports, and two ErrorEngine on
    # it would sign each other out
    SESSION_COOKIE_NAME = f'errorengine_{hashlib.sha256(ENCRYPTION_KEY.encode()).hexdigest()[:8]}'
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = 'Lax'
    # The cookie goes out again only when the session changes (something the user does): the requests
    # a page makes by itself do not move its expiry forward
    SESSION_REFRESH_EACH_REQUEST = False
    # Users open ErrorEngine with https://, through a reverse proxy: the session cookie only over HTTPS
    HTTPS = flag('ERRORENGINE_HTTPS')
    SESSION_COOKIE_SECURE = HTTPS
    # Where users open the pages, for the links of the notifications; empty: no links
    URL = _pages_address()

    # Internal database (SQLite unless DATABASE_URL is set)
    SQLALCHEMY_DATABASE_URI = os.environ.get('DATABASE_URL') or DEFAULT_DATABASE
    SQLALCHEMY_TRACK_MODIFICATIONS = False

    # Email through any SMTP server. MAIL_SERVER empty: email is off and the
    # notifications go only to the channels
    MAIL_SERVER = (os.environ.get('MAIL_SERVER') or '').strip()
    # starttls, ssl or none (none: only for a relay on the internal network, without login)
    MAIL_SECURITY = _mail_security()
    MAIL_PORT = _mail_port(MAIL_SECURITY)
    # Without a user name there is no login: a relay that accepts this server by its address
    MAIL_USERNAME = os.environ.get('MAIL_USERNAME', '')
    MAIL_PASSWORD = os.environ.get('MAIL_PASSWORD', '')
    # Address the emails are sent from; empty: MAIL_USERNAME
    MAIL_DEFAULT_SENDER = os.environ.get('MAIL_DEFAULT_SENDER') or os.environ.get('MAIL_USERNAME', '')
    # Microsoft 365 through Graph (an Entra ID app with Mail.Send): with these three set,
    # emails go out from MAIL_DEFAULT_SENDER through Graph instead of SMTP
    M365_TENANT_ID = (os.environ.get('M365_TENANT_ID') or '').strip()
    M365_CLIENT_ID = (os.environ.get('M365_CLIENT_ID') or '').strip()
    M365_CLIENT_SECRET = os.environ.get('M365_CLIENT_SECRET', '')
    # Maximum wait for the email server (connection, login, sending)
    MAIL_TIMEOUT_SECONDS = whole_number('MAIL_TIMEOUT_SECONDS', 30, between=(1, 3600))
    # CA (or certificate) of an internal SMTP server; empty: the system certificates
    MAIL_CA_FILE = os.environ.get('MAIL_CA_FILE', '')
    # Most errors listed in a notification email: beyond, it lists the first ones and says how many
    # more there are (thousands of rows made emails that servers refuse and mail programs cut); 0 = all
    EMAIL_MAX_ROWS = whole_number('EMAIL_MAX_ROWS', 100, between=(0, 100000))
    # Between the values of the CSV attached beyond them: ; for Excel where the comma is the decimal separator
    CSV_SEPARATOR = _csv_separator()

    # Scheduler: the Flask-APScheduler REST API stays off (it would allow registering
    # jobs with arbitrary Python functions); the app has its own API in pages/routes/api.py
    SCHEDULER_API_ENABLED = False
    # Queries run in parallel: a slow source does not block the others (0 or less: 1)
    SCHEDULER_MAX_WORKERS = max(1, whole_number('SCHEDULER_MAX_WORKERS', 4))

    # HTTP: the longest wait for the server to say something, and the largest answer of a source (0 = no limit)
    HTTP_TIMEOUT_SECONDS = whole_number('HTTP_TIMEOUT_SECONDS', 30, between=(1, 3600))
    HTTP_MAX_MB = whole_number('HTTP_MAX_MB', 50, between=(0, 10000))

    # Database source timeouts (seconds)
    DB_CONNECT_TIMEOUT_SECONDS = whole_number('DB_CONNECT_TIMEOUT_SECONDS', 15, between=(1, 3600))
    DB_QUERY_TIMEOUT_SECONDS = whole_number('DB_QUERY_TIMEOUT_SECONDS', 300, between=(1, 86400))
    # Most rows a query or an HTTP source may return: beyond, the check fails and creates or resolves
    # nothing, instead of filling memory, the database and the emails (a JOIN gone wrong); 0 = no limit
    MAX_ROWS = whole_number('MAX_ROWS', 10000, between=(0, 10000000))

    # Attempts before a notification is given up (waits of 1, 5, 15, 60 minutes, then hourly); 1 = no retries.
    # An email service or a channel that does not answer does not use them up: the notification waits for it
    NOTIFY_ATTEMPTS = max(1, whole_number('NOTIFY_ATTEMPTS', 5))

    # Alert when a query cannot read its source N times in a row (after a failure the scheduler tries
    # again at the next round, then after 1, 2, 4... minutes, up to an hour); 0 = no alert
    MONITOR_FAILURE_THRESHOLD = whole_number('MONITOR_FAILURE_THRESHOLD', 3, between=(0, 1000))
    # Recipients of these alerts (comma-separated); if empty, the query's recipients
    ADMIN_EMAILS = os.environ.get('ERRORENGINE_ADMIN_EMAILS', '')

    # Log retention (days)
    LOG_RETENTION_DAYS = whole_number('LOG_RETENTION_DAYS', 30, between=(0, 36500))

    # Email retention (days)
    EMAIL_LOG_RETENTION_DAYS = whole_number('EMAIL_LOG_RETENTION_DAYS', 90, between=(0, 36500))

    # Resolved errors retention (days)
    RESOLVED_ERRORS_RETENTION_DAYS = whole_number('RESOLVED_ERRORS_RETENTION_DAYS', 60, between=(0, 36500))

    # Time zone for displayed dates (default: UTC)
    TIMEZONE = os.environ.get('TIMEZONE', 'UTC')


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

    # Login disabled in tests (tests/test_auth.py turns it back on)
    LOGIN_DISABLED = True
    # The CSRF check too (tests/test_csrf.py turns it back on)
    CSRF_DISABLED = True
    # Run now and Test without a thread of their own: the in-memory database is one connection (tests/test_jobs.py
    # turns the thread back on, on a database file)
    JOBS_INLINE = True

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
