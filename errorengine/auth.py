"""
Sign-in of the single user; its settings are in docs/configuration.md, Sign-in.

Every page and every address of the API requires it, except the login page, the static files and /api/health. Until
there is a password nobody can open the interface, while the scheduler keeps running. A new password or user name ends
the open sessions, and so do a restart and signing out, which does it in every browser.

Scripts use the API token: it can read, and change only what docs/api-reference.md lists (TOKEN_ACTIONS). Forms, and the
requests of the pages that change something, carry a token of the session (CSRF), checked here: another site cannot make
a signed-in browser send them. Scripts with the API token do not need it.
"""
import hashlib
import hmac
import logging
import math
import re
import secrets
import threading
import time
from urllib.parse import urlsplit

from flask import Blueprint, current_app, flash, jsonify, redirect, render_template, request, session, url_for
from werkzeug.security import check_password_hash

logger = logging.getLogger(__name__)

auth_bp = Blueprint('auth', __name__)

# Endpoints reachable without login
PUBLIC_ENDPOINTS = {'auth.login', 'static', 'api.api_health'}
# Methods of the requests that change something: they need the CSRF token
UNSAFE_METHODS = {'POST', 'PUT', 'PATCH', 'DELETE'}
# What the API token can change (docs/api-reference.md): it runs and tests what is saved, resolves errors, sets their
# state and pauses the notifications. Every other change needs the session of a page
TOKEN_ACTIONS = {'api.api_run_query', 'api.api_test_query', 'api.api_test_routing', 'api.api_resolve_error',
                 'api.api_error_state', 'api.api_pause_notifications', 'api.api_resume_notifications',
                 'api.api_connection_test', 'api.api_channel_test'}
# A shorter API token would be too easy to guess
MIN_TOKEN_LENGTH = 32
# After LOGIN_ATTEMPTS wrong passwords an address waits, and after LOGIN_FORGET_SECONDS they are forgotten. The wait is
# short because without ERRORENGINE_TRUSTED_PROXY everyone seems to come from the reverse proxy, the administrator
# included
LOGIN_ATTEMPTS = 5
LOGIN_BLOCK_SECONDS = 60
LOGIN_FORGET_SECONDS = 15 * 60
_failed_logins_lock = threading.Lock()
NO_PASSWORD = ("There is no password yet (ERRORENGINE_PASSWORD_HASH in .env): start.bat and start.sh ask for one in "
               "the terminal. Or run serve.py --set-password there, then restart ErrorEngine.")
# Set by app.js just before it reloads a page by itself: that reload is not activity of the user
BACKGROUND_COOKIE = 'errorengine_background'


def init_auth(app):
    """Registers login/logout and the checks on every request."""
    app.register_blueprint(auth_bp)
    app.before_request(_require_login)
    app.before_request(_check_csrf)
    app.jinja_env.globals['csrf_token'] = csrf_token
    # Wrong passwords by address: (how many in a row, time of the last one). In memory, as there is a single process
    app.extensions['failed_logins'] = {}
    # Part of every session. Signing out draws a new one, and every copy of a cookie stops working. It is also new at
    # every start, so a restart ends the sessions, and no old cookie ever works again
    app.extensions['session_generation'] = secrets.token_hex(8)

    @app.after_request
    def forget_the_background_mark(response):
        if BACKGROUND_COOKIE in request.cookies:
            response.delete_cookie(BACKGROUND_COOKIE)
        return response

    if not (app.config['LOGIN_DISABLED'] or app.config['LOGIN_PASSWORD_HASH']):
        logger.warning(f"{NO_PASSWORD} Until then nobody can sign in")
    token = app.config['API_TOKEN']
    if token and len(token) < MIN_TOKEN_LENGTH:
        logger.warning(f"ERRORENGINE_API_TOKEN is shorter than {MIN_TOKEN_LENGTH} characters: the scripts that use "
                       "it are refused. Write a longer one in .env (docs/configuration.md, Scripts)")


def _credentials_fingerprint() -> str:
    """
    Fingerprint of username, password and generation: when one of them changes, the open sessions are no longer valid.
    """
    cfg = current_app.config
    data = f"{cfg['LOGIN_USERNAME']}:{cfg['LOGIN_PASSWORD_HASH']}:{current_app.extensions['session_generation']}"
    return hashlib.sha256(data.encode()).hexdigest()[:16]


def _is_logged_in() -> bool:
    """Signed in, with the same credentials and generation, and active in the last hours."""
    idle = time.time() - session.get('seen', 0)
    return (bool(session.get('user')) and idle <= current_app.permanent_session_lifetime.total_seconds()
            and hmac.compare_digest(session.get('auth', ''), _credentials_fingerprint()))


def _done_by_the_user() -> bool:
    """A page opened or a change, not what a page does by itself (the API read every 30 s, its own reload)."""
    if request.method in ('GET', 'HEAD') and request.path.startswith('/api/'):
        return False
    return BACKGROUND_COOKIE not in request.cookies


def _valid_api_token() -> bool:
    token = current_app.config['API_TOKEN']
    if len(token) < MIN_TOKEN_LENGTH:
        return False
    scheme, _, value = request.headers.get('Authorization', '').partition(' ')
    return scheme.lower() == 'bearer' and hmac.compare_digest(value.strip().encode(), token.encode())


def signed_in_page() -> bool:
    """A request of a page, from a signed-in user (or with login turned off), and not of a script with the API token."""
    return current_app.config['LOGIN_DISABLED'] or _is_logged_in()


def is_authenticated() -> bool:
    """Signed-in user, valid API token, or login turned off (tests)."""
    return signed_in_page() or _valid_api_token()


def _require_login():
    """before_request: lets through signed-in users and, under /api/, scripts with the API token."""
    if current_app.config['LOGIN_DISABLED'] or request.endpoint in PUBLIC_ENDPOINTS:
        return None
    if _is_logged_in():
        if _done_by_the_user():
            session['seen'] = int(time.time())
        return None
    if request.path.startswith('/api/'):
        if _valid_api_token():
            if request.method in UNSAFE_METHODS and request.endpoint not in TOKEN_ACTIONS:
                reason = 'The API token can only read, and do what docs/api-reference.md lists'
                _log_refusal(reason)
                return jsonify({'error': 'forbidden', 'message': reason}), 403
            return None
        return jsonify({'error': 'unauthorized', 'message': 'Login required'}), 401
    # A form sent after the session has ended: back to its page, as the address it was sent to may not open on its own
    page = request.full_path.rstrip('?') if request.method in ('GET', 'HEAD') else _page_of_the_form()
    return redirect(url_for('auth.login', next=page))


def _page_of_the_form() -> str:
    """The page of ErrorEngine that sent the form; empty when it was another site, or the browser does not say."""
    back = urlsplit(request.referrer or '')
    # Behind a proxy that changes the host, the browser can still say that the form came from this site
    ours = back.netloc == request.host or request.headers.get('Sec-Fetch-Site') == 'same-origin'
    return back.path + (f'?{back.query}' if back.query else '') if ours else ''


def csrf_token() -> str:
    """The CSRF token of this browser session, for the forms and for app.js (meta tag in base.html)."""
    if 'csrf_token' not in session:
        session['csrf_token'] = secrets.token_urlsafe(32)
    return session['csrf_token']


def _check_csrf():
    """
    before_request, after the login check: a request that changes something must carry the token of the session. Scripts
    with the API token do not need it: they have no cookie that another site could use.
    """
    if request.method not in UNSAFE_METHODS or current_app.config['CSRF_DISABLED'] or _valid_api_token():
        return None
    sent = request.form.get('csrf_token') or request.headers.get('X-CSRF-Token') or ''
    expected = session.get('csrf_token', '')
    if not session:
        reason = 'no session, the cookie is missing or expired' + (
            ': with ERRORENGINE_HTTPS=true the browser keeps it only over https://'
            if current_app.config['HTTPS'] else '')
    elif not sent:
        reason = 'CSRF token missing'
    elif not hmac.compare_digest(sent.encode(), expected.encode()):
        reason = 'CSRF token wrong'
    else:
        return None
    _log_refusal(reason)
    if request.path.startswith('/api/'):
        return jsonify({'error': 'csrf', 'message': 'The page is out of date: reload it and try again'}), 403
    # Only in a session the browser already has: a new one would replace the cookie of a signed-in user (a page of
    # another site that posts to /login, which is open to everyone, gets this far without it)
    if session:
        flash('The page was out of date and has been reloaded: try again', 'warning')
    # Back to the page with the form, if it is a page of ErrorEngine; otherwise the dashboard
    return redirect(_safe_next(_page_of_the_form()))


def _log_refusal(reason: str):
    # !r: a line break in the path would start a new line in the log
    logger.warning(f"Refused {request.method} {request.path!r} from {request.remote_addr}: {reason}")


def _login_attempt(failed: dict, address: str) -> tuple:
    """
    (seconds the address must still wait, number of this attempt in a row). An attempt that can go on is counted here,
    before the password is checked: attempts that arrive together cannot all pass before the first one fails.
    """
    now = time.monotonic()
    with _failed_logins_lock:
        for other, (_, last) in list(failed.items()):
            if now - last > LOGIN_FORGET_SECONDS:
                del failed[other]
        count, last = failed.get(address, (0, now))
        if count >= LOGIN_ATTEMPTS and now < last + LOGIN_BLOCK_SECONDS:
            return math.ceil(last + LOGIN_BLOCK_SECONDS - now), count
        failed[address] = (count + 1, now)
    return 0, count + 1


def _safe_next(target) -> str:
    """The address to open after the sign-in, if it is a page of this site; otherwise the dashboard."""
    # Browsers read // as the start of another site and a backslash as a slash, and they drop tabs and line breaks
    if re.fullmatch(r'/(?!/)[^\\\x00-\x20]*', target or ''):
        return target
    return url_for('main.dashboard')


@auth_bp.route('/login', methods=['GET', 'POST'])
def login():
    problem = '' if current_app.config['LOGIN_PASSWORD_HASH'] else NO_PASSWORD
    next_url = _safe_next(request.values.get('next'))

    if _is_logged_in():
        return redirect(next_url)

    error, status = None, 200
    if request.method == 'POST' and not problem:
        failed, address = current_app.extensions['failed_logins'], request.remote_addr
        wait, attempt = _login_attempt(failed, address)
        if wait:
            # While the address waits, the password is not even checked
            error = (f"Too many wrong passwords from this address: try again in {wait} "
                     f"{'second' if wait == 1 else 'seconds'}.")
            status = 429
        else:
            cfg = current_app.config
            username = request.form.get('username', '').strip()
            password = request.form.get('password', '')
            try:
                password_ok = check_password_hash(cfg['LOGIN_PASSWORD_HASH'], password)
            except ValueError:
                logger.error("ERRORENGINE_PASSWORD_HASH in .env is not valid: serve.py --set-password writes another")
                password_ok = False
            user_ok = hmac.compare_digest(username.encode(), cfg['LOGIN_USERNAME'].encode())

            if user_ok and password_ok:
                with _failed_logins_lock:
                    failed.pop(address, None)
                session.clear()
                session.permanent = True
                session['user'] = username
                session['auth'] = _credentials_fingerprint()
                session['seen'] = int(time.time())
                logger.info(f"Login: {username} from {request.remote_addr}")
                return redirect(next_url)

            # !r: a line break in the user name would start a new line in the log
            logger.warning(f"Failed login for {username!r} from {request.remote_addr}")
            # Logged by the attempt that starts the wait, not by every one checked together with it
            if attempt >= LOGIN_ATTEMPTS:
                logger.warning(f"Sign-in from {address} paused for {LOGIN_BLOCK_SECONDS} s after {attempt} wrong "
                               "passwords in a row")
            error = 'Wrong username or password.'

    return render_template('login.html', error=error, problem=problem, next_url=next_url,
                           username=request.form.get('username', '')), status


@auth_bp.route('/logout', methods=['POST'])
def logout():
    user = session.get('user')
    session.clear()
    current_app.extensions['session_generation'] = secrets.token_hex(8)
    if user:
        logger.info(f"Logout: {user}")
    return redirect(url_for('auth.login'))
