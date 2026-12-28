"""
A copy of the internal database, made while ErrorEngine runs, and its return in place: serve.py --backup and
--restore. The passwords and tokens in it stay encrypted: who restores it needs the key of .env too.
"""
import logging
import os
import sqlite3
from contextlib import closing
from datetime import datetime
from pathlib import Path

from sqlalchemy.engine import make_url

from errorengine import DEFAULT_DATABASE, INSTANCE
from errorengine.utils import format_size

logger = logging.getLogger(__name__)


class BackupError(Exception):
    """What stops a backup or a restore: the database is as it was."""


def database_file():
    """The file of the internal database, there or not yet; None when DATABASE_URL names a database of another kind."""
    url = make_url(os.environ.get('DATABASE_URL') or DEFAULT_DATABASE)
    if url.get_backend_name() != 'sqlite' or url.database in (None, '', ':memory:'):
        return None
    return INSTANCE / url.database


def run(backup: str = None, restore: str = None) -> int:
    """serve.py --backup or --restore; the exit code, for who schedules it."""
    try:
        database = database_file()
        if database is None:
            raise BackupError('the database is not a SQLite file (DATABASE_URL in .env): copy it with its own tools')
        if restore is not None:
            _restore(database, Path(restore).resolve())
        else:
            _backup(database, Path(backup).resolve() if backup else None)
        return 0
    except (BackupError, OSError, sqlite3.Error) as e:
        logger.critical(f"{'Backup' if restore is None else 'Restore'} failed: {e}")
        return 1


def _backup(database: Path, target: Path = None):
    """To target, a file if it ends in .db and otherwise a folder: without it, to backups, beside the database."""
    if target is None or target.suffix != '.db' or target.is_dir():
        target = _dated(target or database.parent / 'backups')
    if target.exists() and target.samefile(database):
        raise BackupError(f'{target} is the database itself: choose another file')
    _copy(database, target)
    logger.info(f"Backup in {target} ({format_size(target.stat().st_size)}). Keep a copy of .env too, in another "
                "place: without its ERRORENGINE_ENCRYPTION_KEY the passwords in the backup cannot be read")


def _restore(database: Path, source: Path):
    """The database it replaces is not deleted: it moves among the backups."""
    _refuse_if_running(database)
    restored = database.with_name(f'{database.name}.restored')
    _copy(source, restored)
    replaced = _dated(database.parent / 'backups', '-replaced')
    replaced.parent.mkdir(exist_ok=True)
    was_there = database.exists()
    for beside in ('', '-wal', '-shm'):   # these two only when the database was damaged
        if Path(f'{database}{beside}').exists():
            os.replace(f'{database}{beside}', f'{replaced}{beside}')
    os.replace(restored, database)
    logger.info(f"Restored {source}: start ErrorEngine"
                + (f". The database it replaces is now {replaced}" if was_there else ''))


def _dated(folder: Path, kind: str = '') -> Path:
    return folder / f'errorengine-{datetime.now():%Y-%m-%d-%H%M%S}{kind}.db'


def _copy(source: Path, target: Path):
    """The database in source as it is at this moment, in one file: in place only once whole and checked."""
    if not source.is_file():
        raise BackupError(f'there is no database in {source}')
    target.parent.mkdir(parents=True, exist_ok=True)
    part = target.with_name(f'{target.name}.part')
    try:
        part.unlink(missing_ok=True)
        with closing(sqlite3.connect(source)) as original, closing(sqlite3.connect(part)) as copy:
            original.backup(copy)
            # Not in WAL mode, as the one in use: a disk that is read only could not open it
            copy.execute('PRAGMA journal_mode=DELETE')
            if copy.execute("SELECT 1 FROM sqlite_master WHERE name = 'monitored_queries'").fetchone() is None:
                raise BackupError(f'{source} is not a database of ErrorEngine')
            try:
                damage = copy.execute('PRAGMA quick_check').fetchone()[0]
            except sqlite3.DatabaseError as e:   # SQLite gives up on some damages, and lists others
                damage = str(e)
            if damage != 'ok':
                raise BackupError(f'{source} is damaged: {damage}')
        os.replace(part, target)
    finally:
        # The journal too, which stays when the disk fills up
        for left in (part, part.with_name(f'{part.name}-journal')):
            left.unlink(missing_ok=True)


def _refuse_if_running(database: Path):
    """ErrorEngine keeps it open while it runs: SQLite leaves the WAL mode only to who has the database alone."""
    if not database.exists():
        return
    try:
        with closing(sqlite3.connect(database, timeout=1)) as connection:
            connection.execute('PRAGMA journal_mode=DELETE')
    except sqlite3.DatabaseError as e:
        if e.sqlite_errorcode == sqlite3.SQLITE_BUSY:
            raise BackupError('ErrorEngine is running: stop it first') from None
        # Damaged: what a restore is for
        logger.warning(f"The database to replace cannot be read: {e}")
