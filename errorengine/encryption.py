"""
Encrypts the passwords and tokens saved in the internal database with ERRORENGINE_ENCRYPTION_KEY (Fernet, from
cryptography). The key is in .env and not in the database, so a copy of the database alone does not reveal them.

In the saved settings every text is encrypted, except the fields listed as not secret, which the forms show. A field
that nobody listed ends up encrypted.

The setting can hold several keys separated by commas: the first one encrypts, and all of them decrypt. To change the
key, --change-key puts a new one in front. At the next start ErrorEngine encrypts everything again with it
(encrypt_saved_secrets), and then the old one can be removed.
"""
import json
import logging

from cryptography.fernet import Fernet, InvalidToken, MultiFernet
from flask import current_app
from sqlalchemy.exc import SQLAlchemyError

from errorengine.utils import comma_list, first_line

logger = logging.getLogger(__name__)

# In front of every encrypted value
PREFIX = 'enc:v1:'


class UnreadableSecret(ValueError):
    """A saved value that no key of the setting decrypts: it was encrypted with another key."""


def unreadable(what: str, where: str) -> UnreadableSecret:
    """The error for a secret that cannot be read: where it is, and what to do."""
    return UnreadableSecret(f"{what} saved in {where} cannot be read: it was encrypted with a key that is not in "
                            "ERRORENGINE_ENCRYPTION_KEY. Put that key back in the setting, or type the value again "
                            f"in {where}")


def read_keys(text) -> MultiFernet:
    """The keys in the setting, the one that encrypts first; ValueError says what is wrong with them."""
    keys = comma_list(text)
    if not keys:
        raise ValueError('ERRORENGINE_ENCRYPTION_KEY is missing: it encrypts the passwords and tokens saved in the '
                         'database')
    try:
        return MultiFernet([Fernet(key) for key in keys])
    except ValueError:
        raise ValueError('ERRORENGINE_ENCRYPTION_KEY is not a valid key') from None


def init_encryption(app):
    """Without a valid key ErrorEngine does not start, and the log says what to do."""
    try:
        app.extensions['encryption'] = read_keys(app.config.get('ENCRYPTION_KEY'))
    except ValueError as e:
        logger.critical(f"{e}. Put the key of this database in .env. If it is lost, the option --change-key of "
                        "start.bat and start.sh writes a new one, and the passwords saved with the old key must be "
                        "typed again")
        raise SystemExit(1)


def encrypt(value):
    """
    The value to save, encrypted with the first key. An empty value stays empty. One that is already encrypted stays as
    it is: that is how a form keeps a saved secret without decrypting it.
    """
    if not value or value.startswith(PREFIX):
        return value
    return PREFIX + current_app.extensions['encryption'].encrypt(value.encode('utf-8')).decode('ascii')


def decrypt(value):
    """The saved value, decrypted with whichever key encrypted it; a value that is not encrypted stays as it is."""
    if not value or not value.startswith(PREFIX):
        return value
    try:
        return current_app.extensions['encryption'].decrypt(value[len(PREFIX):].encode('utf-8')).decode('utf-8')
    except InvalidToken:
        raise UnreadableSecret('encrypted with a key that is not in ERRORENGINE_ENCRYPTION_KEY') from None


def each_text(value, change):
    """
    The value with change applied to each text in it, at any depth. Of a JSON object only the values change, not the
    names.
    """
    if isinstance(value, str):
        return change(value)
    if isinstance(value, dict):
        return {name: each_text(item, change) for name, item in value.items()}
    return value


def encrypt_fields(config: dict, clear) -> dict:
    """A copy of a JSON setting with every text encrypted, except the fields in clear, which are not secret."""
    return {field: value if field in clear else each_text(value, encrypt) for field, value in config.items()}


def decrypt_fields(config: dict, clear) -> dict:
    """A copy of a JSON setting with every text decrypted (UnreadableSecret if one cannot be read)."""
    return {field: value if field in clear else each_text(value, decrypt) for field, value in config.items()}


def encrypt_saved_secrets():
    """
    Runs at every start. The log says where the secrets are that no key can read. With more than one key in the setting,
    every secret is encrypted again with the first one, and the database file is rebuilt without the old values.
    """
    from errorengine.models import db, DatabaseConnection, MonitoredQuery, NotificationChannel
    several_keys = len(comma_list(current_app.config['ENCRYPTION_KEY'])) > 1
    unread = []

    def renewed(value, where: str):
        try:
            clear = decrypt(value)
        except UnreadableSecret:
            unread.append(where)
            return value
        return encrypt(clear) if several_keys and clear != value else value

    try:
        for connection in DatabaseConnection.query:
            connection._password = renewed(connection._password, f'the connection {connection.name}')
        for model, column, kind in ((MonitoredQuery, 'source_config', 'query'),
                                    (NotificationChannel, 'config', 'channel')):
            for item in model.query:
                saved = json.loads(getattr(item, column) or '{}')
                config = each_text(saved, lambda value: renewed(value, f'the {kind} {item.name}'))
                if config != saved:
                    setattr(item, column, json.dumps(config, ensure_ascii=False))
        db.session.commit()
        if several_keys:
            with db.engine.connect().execution_options(isolation_level='AUTOCOMMIT') as connection:
                # The old values are still in the free space of the file, and in the WAL
                connection.exec_driver_sql('VACUUM')
                connection.exec_driver_sql('PRAGMA wal_checkpoint(TRUNCATE)')
            logger.info("Passwords and tokens encrypted again with the first key of ERRORENGINE_ENCRYPTION_KEY, and "
                        "the database file rebuilt without the old values: the other keys can be removed")
    except SQLAlchemyError as e:
        db.session.rollback()
        logger.warning(f"The database file may still hold passwords encrypted with the older key: {first_line(e)}. "
                       "Encrypting them again needs free disk space for twice the size of the database: keep both "
                       "keys in ERRORENGINE_ENCRYPTION_KEY, and the next start tries again")
    if unread:
        logger.warning(f"Passwords and tokens that ERRORENGINE_ENCRYPTION_KEY cannot read, in "
                       f"{', '.join(dict.fromkeys(unread))}: they were saved with another key. Put that key back in "
                       "the setting, after the current one and a comma, or type them again in their forms")
