"""
Writes in .env, at the first start, the settings ErrorEngine cannot work without: the key that encrypts the saved
passwords, the time zone of this computer, and the password, typed in the terminal. serve.py calls complete_settings
before config.py reads them. The options --set-password and --change-key write them again.
"""
import getpass
import logging
import os
import shutil
import sys

import tzlocal
from cryptography.fernet import Fernet
from dotenv import dotenv_values, set_key
from werkzeug.security import generate_password_hash

from errorengine import ROOT
from errorengine.backup import database_file

logger = logging.getLogger(__name__)

ENV_FILE = ROOT / '.env'
MIN_PASSWORD_LENGTH = 8


def complete_settings(ask_password: bool):
    """
    ask_password is the option --ask-password of serve.py, which start.bat and start.sh use because someone is at the
    terminal. A service does not ask: nobody could answer, and it would never start.
    """
    if not os.environ.get('ERRORENGINE_ENCRYPTION_KEY'):
        if database_file().exists():
            # A new key could not read the passwords in this database: encryption.py stops the start and asks for the
            # old key
            return
        _save('ERRORENGINE_ENCRYPTION_KEY', Fernet.generate_key().decode())
        if not os.environ.get('TIMEZONE'):
            _save('TIMEZONE', _local_time_zone())
        logger.info(f"First start: the settings are in {ENV_FILE.resolve()}, with the time zone "
                    f"{os.environ['TIMEZONE']}")
        logger.warning("Keep a copy of ERRORENGINE_ENCRYPTION_KEY, which is in that file, in another place: without "
                       "it the passwords saved in the database cannot be read")
    if ask_password and not os.environ.get('ERRORENGINE_PASSWORD_HASH') and _someone_at_the_terminal():
        logger.info("No password yet: waiting for one in the terminal")
        _save('ERRORENGINE_PASSWORD_HASH', generate_password_hash(_ask_password()))


def set_password():
    """serve.py --set-password: a new password, whether or not there is one already."""
    if not _someone_at_the_terminal():
        logger.critical("--set-password asks for the password, so it needs a terminal")
        raise SystemExit(1)
    _refuse_from_environment('ERRORENGINE_PASSWORD_HASH')
    _save('ERRORENGINE_PASSWORD_HASH', generate_password_hash(_ask_password()))
    logger.info(f"Password saved in {ENV_FILE.resolve()}: ErrorEngine uses it from its next start")


def change_key():
    """
    serve.py --change-key: puts a new key in front of the one in use, which encryption.py replaces at the next start.
    """
    _refuse_from_environment('ERRORENGINE_ENCRYPTION_KEY')
    _save('ERRORENGINE_ENCRYPTION_KEY', ','.join(filter(None, (Fernet.generate_key().decode(),
                                                               os.environ.get('ERRORENGINE_ENCRYPTION_KEY')))))
    logger.info(f"New key saved in {ENV_FILE.resolve()}, before the old one if there was one. Restart ErrorEngine: it "
                "encrypts the saved passwords again with the new key, and the log says when the old one can be removed")


def _refuse_from_environment(name: str):
    """
    Stops when the setting comes from the environment, which wins over .env: a value written there would not be used.
    """
    if os.environ.get(name) and dotenv_values(ENV_FILE, encoding='utf-8-sig').get(name) != os.environ[name]:
        logger.critical(f"{name} is set in the environment, not in {ENV_FILE.resolve()}: change it where it is set")
        raise SystemExit(1)


def _someone_at_the_terminal() -> bool:
    return bool(sys.stdin and sys.stdin.isatty())


def _save(name: str, value: str):
    """Writes a setting in .env, copied from .env.example if it is missing, and in the environment for this start."""
    if not ENV_FILE.exists():
        shutil.copyfile(ROOT / '.env.example', ENV_FILE)
    set_key(ENV_FILE, name, value, quote_mode='never', follow_symlinks=True)
    os.environ[name] = value


def _local_time_zone() -> str:
    """The name of the time zone of this computer; UTC when it cannot be found."""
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
            print("The two passwords are different: type them again.")
        else:
            return password
