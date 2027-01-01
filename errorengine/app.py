"""
Creates the Flask app: settings, database, pages and API, sign-in, scheduler.
"""
import logging
import mimetypes
from datetime import datetime
from zoneinfo import ZoneInfo

from flask import Flask, jsonify, make_response, render_template, request
from flask.json.provider import DefaultJSONProvider
from werkzeug.exceptions import HTTPException

from errorengine import INSTANCE, STATIC, TEMPLATES
from errorengine.auth import init_auth, is_authenticated
from errorengine.config import config
from errorengine.encryption import encrypt_saved_secrets, init_encryption
from errorengine.migrations import prepare_database
from errorengine.models import db
from errorengine.notifications.channels import CHANNEL_TYPES
from errorengine.notifications.email_service import email_service
from errorengine.pages.routes import api_bp, main_bp
from errorengine.scheduler import init_scheduler
from errorengine.sources.db_drivers import DRIVER_LABELS
from errorengine.utils import counted, format_local, install_log_redaction, utc_iso

# For Flask's own command. serve.py has already set up the log, and then this does nothing
logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(name)s - %(levelname)s - %(message)s')
logger = logging.getLogger(__name__)

# The pages run and show only the files of the app: no scripts or styles in the HTML, no data: images, no plugins, no
# <base>, forms sent only to the app, and no other site can show them in a frame
CONTENT_SECURITY_POLICY = ("default-src 'self'; script-src 'self'; object-src 'none'; base-uri 'none'; "
                           "form-action 'self'; frame-ancestors 'none'")


class JSONAnswers(DefaultJSONProvider):
    """
    Dates in the API have the same form as in the webhooks, in UTC: Flask would write them as in the HTTP headers. The
    columns of an error keep the order of the query, which Flask would make alphabetical.
    """
    sort_keys = False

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
        ZoneInfo(app.config['TIMEZONE'])
    except Exception:
        logger.warning(f"TIMEZONE={app.config['TIMEZONE']!r} is not a time zone (e.g. Europe/Rome): "
                       "dates and schedules use UTC")
        app.config['TIMEZONE'] = 'UTC'

    # Secrets in URLs (tokens, keys) hidden in every log line
    install_log_redaction()
    # The key of the passwords saved in the database: without it ErrorEngine stops here
    init_encryption(app)

    app.config['SQLALCHEMY_ENGINE_OPTIONS'] = {
        # The threads of the scheduler and of the pages write to the same file: each waits for the others up to 30 s
        'connect_args': {'timeout': 30},
        # When a write fails, the log gets the statement without its values, which are the rows of the sources
        'hide_parameters': True,
    }
    db.init_app(app)
    email_service.init_app(app)

    # For every page: UTC to local time, as in the emails; a number with its noun; the types of channel, as each of them
    # declares itself, and the names of the databases
    app.add_template_filter(format_local, 'localtime')
    app.jinja_env.globals.update(counted=counted, channel_types=CHANNEL_TYPES, driver_labels=DRIVER_LABELS)
    app.register_blueprint(main_bp)
    app.register_blueprint(api_bp)
    init_auth(app)
    _response_rules(app)

    with app.app_context():
        prepare_database()
        encrypt_saved_secrets()
        # WAL: reads do not block writes, and writes do not block reads
        with db.engine.connect() as connection:
            connection.exec_driver_sql('PRAGMA journal_mode=WAL')

    if not app.testing:
        init_scheduler(app)
    logger.info(f"App started in {config_name} mode")
    return app


def _response_rules(app):
    """
    What every response gets: pages or JSON for the errors, security headers, the right type for scripts and styles.
    """

    @app.errorhandler(HTTPException)
    def http_errors(error):
        """
        Under /api/ an error is JSON, like the rest of the API. Elsewhere it is a page, with the menu for a signed-in
        user.
        """
        if request.path.startswith('/api/'):
            response = jsonify({'error': error.name.lower().replace(' ', '_'), 'message': error.description})
        elif error.code < 500 and is_authenticated() and request.endpoint != 'static':
            response = make_response(render_template('error.html', error=error))
        else:
            return error
        response.status_code = error.code
        # The headers of the error, such as Allow for a 405
        for name, value in error.get_headers():
            if name.lower() != 'content-type':
                response.headers[name] = value
        return response

    # Python takes the file types from the Windows registry, which can say text/plain for .js and .css: with nosniff,
    # the browser would then refuse the scripts and the styles
    mimetypes.add_type('text/javascript', '.js')
    mimetypes.add_type('text/css', '.css')
    mimetypes.add_type('image/svg+xml', '.svg')

    @app.after_request
    def security_headers(response):
        """
        The policy above, no frames in old browsers either, no guessing of file types, no page address sent to other
        sites.
        """
        response.headers.setdefault('X-Content-Type-Options', 'nosniff')
        response.headers.setdefault('X-Frame-Options', 'DENY')
        response.headers.setdefault('Content-Security-Policy', CONTENT_SECURITY_POLICY)
        response.headers.setdefault('Referrer-Policy', 'same-origin')
        # No HSTS: it covers every port of the host name, and only the reverse proxy knows what else runs there
        return response
