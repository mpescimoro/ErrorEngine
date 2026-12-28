"""
Application Factory - ErrorEngine Monitoring System
"""
import logging
import mimetypes
from datetime import datetime
from zoneinfo import ZoneInfo

from flask import Flask, jsonify, make_response, render_template, request
from flask.json.provider import DefaultJSONProvider
from werkzeug.exceptions import HTTPException

from errorengine import INSTANCE, STATIC, TEMPLATES
from errorengine.config import config
from errorengine.utils import counted, format_local, install_log_redaction, utc_iso

logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger(__name__)

# The pages run and show only the files of the app: no script or style written in the HTML, no data: images, no
# plugins, no <base>, forms sent to the app only, no frames of the pages in other sites
CONTENT_SECURITY_POLICY = ("default-src 'self'; script-src 'self'; object-src 'none'; base-uri 'none'; "
                           "form-action 'self'; frame-ancestors 'none'")


class JSONAnswers(DefaultJSONProvider):
    """The API gives every date in the form of the webhooks, in UTC: Flask would write it as the headers of HTTP do."""

    @staticmethod
    def default(value):
        return utc_iso(value) if isinstance(value, datetime) else DefaultJSONProvider.default(value)


def create_app(config_name: str = 'development'):
    """
    Creates and configures the application: 'production' for serve.py, 'testing' for the tests, 'development' for
    Flask's own command (.github/CONTRIBUTING.md).
    """
    app = Flask(__name__, template_folder=str(TEMPLATES), static_folder=str(STATIC), instance_path=str(INSTANCE))
    app.config.from_object(config[config_name])
    app.json = JSONAnswers(app)

    try:
        ZoneInfo(app.config['TIMEZONE'] or 'UTC')   # empty: UTC, the default
    except Exception:
        # Otherwise dates and schedules would be in UTC without a word
        logger.warning(f"TIMEZONE={app.config['TIMEZONE']!r} is not a time zone (e.g. Europe/Rome): "
                       "dates and schedules use UTC")

    # The key of the passwords saved in the database: without it ErrorEngine stops here
    from errorengine.encryption import init_app as init_encryption
    init_encryption(app)

    # SQLite: with the scheduler running in parallel, several threads write to the internal DB,
    # so wait up to 30 s for the lock instead of failing after 5
    engine_options = app.config.setdefault('SQLALCHEMY_ENGINE_OPTIONS', {})
    if app.config['SQLALCHEMY_DATABASE_URI'].startswith('sqlite'):
        engine_options.setdefault('connect_args', {}).setdefault('timeout', 30)
    # A write that fails says its statement in the log, not the values: they are the rows of the sources
    engine_options.setdefault('hide_parameters', True)

    # Secrets in URLs (tokens, keys) hidden in every log line
    install_log_redaction()

    from errorengine.models import db
    db.init_app(app)

    # For every page: UTC to the configured local time, as in the emails; a number with its noun; the types of
    # channel, as each declares itself, and the names of the databases
    from errorengine.notifications.channels import CHANNEL_TYPES
    from errorengine.sources.db_drivers import DRIVER_LABELS
    app.add_template_filter(format_local, 'localtime')
    app.jinja_env.globals.update(counted=counted, channel_types=CHANNEL_TYPES, driver_labels=DRIVER_LABELS)

    from errorengine.notifications.email_service import email_service
    email_service.init_app(app)

    from errorengine.pages.routes import main_bp, api_bp
    app.register_blueprint(main_bp)
    app.register_blueprint(api_bp)
    from errorengine.auth import init_auth
    init_auth(app)
    _response_rules(app)
    _prepare_database(app)

    if not app.config.get('TESTING'):
        from errorengine.scheduler import init_scheduler
        init_scheduler(app)
    logger.info(f"App started in {config_name} mode")
    return app


def _response_rules(app):
    """The answers of the errors, the security headers, the file types of scripts and styles."""
    from errorengine.auth import is_authenticated

    @app.errorhandler(HTTPException)
    def http_errors(error):
        """Under /api/ a failure is JSON too, as the rest of the API; whoever is signed in gets a page with the menu."""
        if request.path.startswith('/api/'):
            response = jsonify({'error': error.name.lower().replace(' ', '_'), 'message': error.description})
        elif error.code < 500 and is_authenticated() and request.endpoint != 'static':
            response = make_response(render_template('error.html', error=error))
        else:
            return error
        response.status_code = error.code
        # The headers of the error, as Allow of a 405
        for name, value in error.get_headers():
            if name.lower() != 'content-type':
                response.headers[name] = value
        return response

    # Python takes file types from the Windows registry, which can say text/plain for .js and .css:
    # with nosniff the browser would then refuse the scripts and the styles
    mimetypes.add_type('text/javascript', '.js')
    mimetypes.add_type('text/css', '.css')
    mimetypes.add_type('image/svg+xml', '.svg')

    @app.after_request
    def security_headers(response):
        """
        Only the files of the app in the pages (no script or style written in them), no frames of them in other
        pages (clickjacking), no guessing file types, no page address to other sites.
        """
        response.headers.setdefault('X-Content-Type-Options', 'nosniff')
        response.headers.setdefault('X-Frame-Options', 'DENY')
        response.headers.setdefault('Content-Security-Policy', CONTENT_SECURITY_POLICY)
        response.headers.setdefault('Referrer-Policy', 'same-origin')
        # No HSTS: it covers every port of the host name, and only the reverse proxy knows what else runs there
        return response


def _prepare_database(app):
    """The tables, then what an existing database lacks (columns, migrations, indexes), then the saved secrets."""
    from errorengine.migrations import database_is_new, run_migrations
    from errorengine.models import db, ensure_schema, ensure_indexes
    from errorengine.encryption import encrypt_saved_secrets
    with app.app_context():
        new_database = database_is_new()
        db.create_all()
        for column in ensure_schema():
            logger.info(f"Database updated: added column {column}")
        # The numbered migrations, before the indexes: a migration can make room for an index
        for migration in run_migrations(new_database):
            logger.info(f"Database updated: migration {migration}")
        for index in ensure_indexes():
            logger.info(f"Database updated: added index {index}")
        encrypt_saved_secrets()
        if db.engine.dialect.name == 'sqlite' and db.engine.url.database not in (None, '', ':memory:'):
            # WAL: reads do not block writes and vice versa
            with db.engine.connect() as connection:
                connection.exec_driver_sql('PRAGMA journal_mode=WAL')
        logger.info("Database initialized")
