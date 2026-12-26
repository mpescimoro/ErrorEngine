"""
Application Factory - ErrorEngine Monitoring System
"""
import os
import logging
import mimetypes
from zoneinfo import ZoneInfo
from flask import Flask, request, jsonify
from werkzeug.exceptions import HTTPException
from errorengine import INSTANCE, STATIC, TEMPLATES
from errorengine.config import config

logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
)
logger = logging.getLogger(__name__)

# The pages run and show only the files of the app: no script or style written in the HTML, no data: images, no
# plugins, no <base>, forms sent to the app only, no frames of the pages in other sites
CONTENT_SECURITY_POLICY = ("default-src 'self'; script-src 'self'; object-src 'none'; base-uri 'none'; "
                           "form-action 'self'; frame-ancestors 'none'")


def create_app(config_name=None):
    """Creates and configures the application."""
    if config_name is None:
        config_name = os.environ.get('FLASK_ENV', 'development')
    app = Flask(__name__, template_folder=str(TEMPLATES), static_folder=str(STATIC), instance_path=str(INSTANCE))
    app.config.from_object(config[config_name])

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
    if app.config['SQLALCHEMY_DATABASE_URI'].startswith('sqlite'):
        engine_options = app.config.setdefault('SQLALCHEMY_ENGINE_OPTIONS', {})
        engine_options.setdefault('connect_args', {}).setdefault('timeout', 30)

    # Secrets in URLs (tokens, keys) hidden in every log line
    from errorengine.utils import install_log_redaction
    install_log_redaction()

    from errorengine.models import db
    db.init_app(app)

    # Jinja2 filter: UTC to the configured local time, as in the emails
    from errorengine.utils import format_local
    app.add_template_filter(format_local, 'localtime')
    # The types of channel, as each declares itself: their icons in any page, their fields in the channel form
    from errorengine.notifications.channels import CHANNEL_TYPES
    app.jinja_env.globals['channel_types'] = CHANNEL_TYPES

    from errorengine.notifications.email_service import email_service
    email_service.init_app(app)
    from errorengine.monitor_service import monitor_service
    monitor_service.init_app(app)
    from errorengine.cleanup_service import cleanup_service
    cleanup_service.init_app(app)
    from errorengine.notifications.notification_service import notification_service
    notification_service.init_app(app)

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
    """Errors in JSON under /api/, the security headers, the file types of scripts and styles."""
    @app.errorhandler(HTTPException)
    def api_errors_in_json(error):
        """Under /api/ a failure is JSON too, as the rest of the API; the pages keep Flask's."""
        if not request.path.startswith('/api/'):
            return error
        response = jsonify({'error': error.name.lower().replace(' ', '_'), 'message': error.description})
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


# Development only (production: serve.py). Local only, and no reloader: it would start
# a second scheduler. The debugger is on only with FLASK_DEBUG=1.
if __name__ == '__main__':
    app = create_app()
    app.run(host='127.0.0.1', port=5000,
            debug=os.environ.get('FLASK_DEBUG') == '1', use_reloader=False)

