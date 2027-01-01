r"""
ErrorEngine - production entry point. start.bat, start.sh and the Docker image run this file, and so can a Windows
service or a scheduled task. Flask's development server (.github/CONTRIBUTING.md) is not built for production.

It is a single process on the Waitress web server, so the scheduler starts exactly once. From another folder, start it
with the full paths:

    C:\path\to\ErrorEngine\venv\Scripts\python.exe C:\path\to\ErrorEngine\serve.py

The log goes to the console, when there is one, and to logs\errorengine.log, rotated at 10 MB with 5 old files kept.

Ctrl+C or SIGTERM (kill, systemctl stop, docker stop) stops ErrorEngine, once the queries still running have finished.

Address, port, threads and reverse proxy are settings in .env (docs/configuration.md). The first start writes the
settings ErrorEngine cannot work without (errorengine/first_start.py). With an option such as --set-password or --backup
this command does only that, and stops: serve.py --help lists them.
"""
import argparse
import ipaddress
import logging
import os
import shlex
import signal
import socket
import sys
from logging.handlers import RotatingFileHandler

# Not errorengine.ROOT: the log below must work even when the package cannot be imported
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
# Services and scheduled tasks start in C:\Windows\System32: work from the project folder
os.chdir(BASE_DIR)
# On Linux and macOS, only the account that runs ErrorEngine can read the files created from here on (the database, its
# copies, the logs). On Windows the permissions of the folder decide
os.umask(0o077)

# Set up before anything of ErrorEngine is imported: an error at startup must reach the file too, because a scheduled
# task has no console
LOG_FILE = os.path.join(BASE_DIR, 'logs', 'errorengine.log')
os.makedirs(os.path.dirname(LOG_FILE), exist_ok=True)
_handlers = [RotatingFileHandler(LOG_FILE, maxBytes=10 * 1024 * 1024, backupCount=5, encoding='utf-8')]
if sys.stderr:  # None under pythonw.exe
    _handlers.append(logging.StreamHandler())
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
    handlers=_handlers,
)
logger = logging.getLogger('serve')


def _log_uncaught(exc_type, exc_value, exc_tb):
    if issubclass(exc_type, KeyboardInterrupt):
        logger.info('ErrorEngine stopped')
        return
    logger.critical('ErrorEngine stopped by an unexpected error', exc_info=(exc_type, exc_value, exc_tb))


sys.excepthook = _log_uncaught

# utf-8-sig, because Notepad can save .env with a BOM. Flask's development server reads .env by itself
from dotenv import load_dotenv
load_dotenv(os.path.join(BASE_DIR, '.env'), encoding='utf-8-sig')

# LOG_LEVEL in .env: DEBUG, INFO (default), WARNING or ERROR
_level = (os.environ.get('LOG_LEVEL') or 'INFO').strip().upper()
if _level not in ('DEBUG', 'INFO', 'WARNING', 'ERROR', 'CRITICAL'):
    logger.warning(f"LOG_LEVEL={_level!r} is not DEBUG, INFO, WARNING or ERROR: the log uses INFO")
    _level = 'INFO'
logging.getLogger().setLevel(_level)


def warn_about_permissions():
    """
    Logs how to close .env and the database to other users, when they were created without the umask above (Linux,
    macOS).
    """
    from errorengine.backup import database_file
    database = database_file()
    open_files = [path for path in (os.path.join(BASE_DIR, '.env'), database, f'{database}-wal', f'{database}-shm')
                  if os.path.isfile(path) and os.stat(path).st_mode & 0o077]
    if open_files:
        logger.warning(f"Other users of this machine can read {', '.join(map(str, open_files))}: the database holds "
                       "the passwords and tokens, encrypted, and .env the keys. Close them with: chmod 600 "
                       + ' '.join(shlex.quote(str(path)) for path in open_files))


def say_where_to_open(host: str, port: int, https: bool, in_container: bool):
    """Logs the address to open in a browser, and which computers can reach it."""
    from errorengine.utils import reached_from_other_computers
    if in_container:
        logger.info(f"Ready on port {port} of the container: the ports in compose.yaml set the address to open, and "
                    "which computers can reach it")
        return
    # 0.0.0.0 and :: mean every address of this computer: a browser cannot open them
    name = {'0.0.0.0': '127.0.0.1', '::': '::1'}.get(host, host)
    address = f"http://{f'[{name}]' if ':' in name else name}:{port}"
    if https:
        logger.info(f"Ready on {address}: open ErrorEngine at the https:// address of its reverse proxy")
    elif not reached_from_other_computers(host):
        logger.info(f"Ready: open {address}. Only this computer can reach it. To open it from others, see "
                    "docs/installation.md, From other computers")
    else:
        logger.info(f"Ready: open {address} on this computer, and its address on the network from the others")
        logger.warning(f"Listening on {host} without HTTPS: from other computers the password and the session "
                       "cross the network unencrypted. Put a reverse proxy with HTTPS in front and set "
                       "ERRORENGINE_HTTPS=true, or set ERRORENGINE_HOST=127.0.0.1")


def read_arguments():
    parser = argparse.ArgumentParser(prog='serve.py', description='Starts ErrorEngine. With one of the last options '
                                     'it does only that, and stops.')
    parser.add_argument('--ask-password', action='store_true',
                        help='before starting, ask for a password if there is none yet (start.bat and start.sh do)')
    parser.add_argument('--in-container', action='store_true',
                        help='accept connections from outside the container, whatever ERRORENGINE_HOST says (the '
                             'Dockerfile does)')
    only = parser.add_mutually_exclusive_group()
    only.add_argument('--set-password', action='store_true', help='choose a new password, for the next start')
    only.add_argument('--change-key', action='store_true',
                      help='create a new key for the saved passwords, which are encrypted with it at the next start')
    only.add_argument('--backup', nargs='?', const='', metavar='FOLDER',
                      help='copy the database, even while ErrorEngine runs, to this folder (instance/backups if not '
                           'given), or to this file if its name ends in .db')
    only.add_argument('--restore', metavar='FILE',
                      help='replace the database with this backup, with ErrorEngine stopped')
    return parser.parse_args()


def main():
    arguments = read_arguments()
    if arguments.backup is not None or arguments.restore is not None:
        from errorengine import backup
        sys.exit(backup.run(arguments.backup, arguments.restore))
    from errorengine.first_start import change_key, complete_settings, set_password
    if arguments.set_password:
        return set_password()
    if arguments.change_key:
        return change_key()
    complete_settings(arguments.ask_password)
    # Only now: config.py reads the settings when it is imported
    from waitress import create_server
    from errorengine.app import create_app
    from errorengine.config import whole_number

    host = '0.0.0.0' if arguments.in_container else os.environ.get('ERRORENGINE_HOST') or '127.0.0.1'
    port = whole_number('ERRORENGINE_PORT', 5000, between=(1, 65535))
    threads = max(1, whole_number('ERRORENGINE_THREADS', 4, between=(0, 1000)))
    proxy = (os.environ.get('ERRORENGINE_TRUSTED_PROXY') or '').strip()
    if proxy not in ('', '*'):
        try:
            # Waitress compares it, as text, with the address of the client: ::1, not 0:0:0:0:0:0:0:1
            proxy = str(ipaddress.ip_address(proxy))
        except ValueError:
            logger.critical(f"ERRORENGINE_TRUSTED_PROXY={proxy} in .env is not an IP address: correct it, "
                            "or remove it if there is no reverse proxy")
            sys.exit(1)

    # We open the port ourselves, and first: a second copy stops here, before it unlocks the queries of the first one.
    # Waitress would use SO_REUSEADDR, which on Windows lets a second program take a port already in use
    try:
        sock = socket.create_server((host, port), family=socket.AF_INET6 if ':' in host else socket.AF_INET)
    except OSError as e:
        logger.critical(f"Cannot listen: {e.strerror or e}. Is ErrorEngine already running? "
                        "Otherwise check ERRORENGINE_HOST and ERRORENGINE_PORT in .env")
        sys.exit(1)

    # APScheduler logs every run of the 1-minute job at INFO: keep only warnings and errors
    logging.getLogger('apscheduler').setLevel(logging.WARNING)
    # Waitress warns whenever a request waits for a thread: one page alone asks for more files at once than there are
    # threads
    logging.getLogger('waitress.queue').setLevel(logging.ERROR)

    app = create_app('production')
    if os.name != 'nt':
        warn_about_permissions()
    # The client address, host and scheme that the reverse proxy passes on in the headers; from anyone else these
    # headers are dropped
    from_proxy = {'trusted_proxy': proxy,
                  'trusted_proxy_headers': 'x-forwarded-for x-forwarded-host x-forwarded-proto'} if proxy else {}
    # ident: the responses do not name the web server. max_request_body_size: Waitress would accept requests of 1 GB and
    # write them to disk, even before the sign-in; no form gets near 10 MB
    server = create_server(app, sockets=[sock], threads=threads, ident='', max_request_body_size=10 * 1024 ** 2,
                           **from_proxy)
    # kill, systemctl stop and docker stop send SIGTERM: ErrorEngine stops in order, as with Ctrl+C
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    logger.info(f"Web server: up to {threads} requests at a time")
    if proxy:
        logger.info(f"Trusted reverse proxy: {proxy}")
    say_where_to_open(host, port, app.config['HTTPS'], arguments.in_container)
    try:
        server.run()
    finally:
        # Waits for the queries still running, which have time limits of their own, and releases their locks
        from errorengine import scheduler
        scheduler.shutdown()
        logger.info('ErrorEngine stopped')


if __name__ == '__main__':
    main()
