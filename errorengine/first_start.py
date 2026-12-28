"""
The settings ErrorEngine cannot work without, which its first start writes in .env: the key that encrypts the saved
passwords, with the time zone of this computer, and the password, typed in the terminal. serve.py calls
complete_settings before config.py reads them.
"""
import getpass
import logging
import os
import shutil
import sys

import tzlocal
from cryptography.fernet import Fernet
from dotenv import set_key
from sqlalchemy.engine import make_url
from werkzeug.security import generate_password_hash

from errorengine import DEFAULT_DATABASE, INSTANCE, ROOT

logger = logging.getLogger(__name__)

ENV_FILE = ROOT / '.env'
MIN_PASSWORD_LENGTH = 8


def complete_settings(ask_password: bool):
    """
    ask_password: serve.py --ask-password, as start.bat and start.sh run it, with someone at the terminal. A service
    does not ask: nobody could answer, and it would never start.
    """
    if not os.environ.get('ERRORENGINE_ENCRYPTION_KEY'):
        if _database_exists():
            # A new key could not read its passwords: encryption.py stops the start and asks for the old one
            return
        _save('ERRORENGINE_ENCRYPTION_KEY', Fernet.generate_key().decode())
        if not os.environ.get('TIMEZONE'):
            _save('TIMEZONE', _local_time_zone())
        logger.info(f"First start: the settings are in {ENV_FILE}, with the time zone {os.environ['TIMEZONE']}")
        logger.warning("Keep a copy of ERRORENGINE_ENCRYPTION_KEY, in that file, apart: without it the passwords "
                       "saved in the database cannot be read")
    if ask_password and not os.environ.get('ERRORENGINE_PASSWORD_HASH') and sys.stdin and sys.stdin.isatty():
        logger.info("No password yet: waiting for one in the terminal")
        _save('ERRORENGINE_PASSWORD_HASH', generate_password_hash(_ask_password()))


def _database_exists() -> bool:
    """Whether the internal database is already there; one that is not a file counts as there."""
    url = make_url(os.environ.get('DATABASE_URL') or DEFAULT_DATABASE)
    return url.get_backend_name() != 'sqlite' or (INSTANCE / (url.database or '')).exists()


def _save(name: str, value: str):
    """A setting in .env, which starts as a copy of .env.example, and in the environment, for this start."""
    if not ENV_FILE.exists():
        shutil.copyfile(ROOT / '.env.example', ENV_FILE)
    set_key(ENV_FILE, name, value, quote_mode='never', follow_symlinks=True)
    os.environ[name] = value


def _local_time_zone() -> str:
    """The name of the time zone of this computer; UTC where it cannot be told."""
    try:
        return tzlocal.get_localzone_name() or 'UTC'
    except Exception:
        return 'UTC'


def _ask_password() -> str:
    print(f"\nChoose the password of the user {os.environ.get('ERRORENGINE_USER') or 'admin'}, at least "
          f"{MIN_PASSWORD_LENGTH} characters. Nothing shows while you type.")
    while True:
        password = getpass.getpass('Password: ')
        if len(password) < MIN_PASSWORD_LENGTH:
            print(f"It has fewer than {MIN_PASSWORD_LENGTH} characters: type another one.")
        elif getpass.getpass('Again: ') != password:
            print("The two are different: type them again.")
        else:
            return password
