"""
serve.py --backup and --restore, for real, in a copy of the project: the copy made while ErrorEngine runs and writes,
the restore with the key in .env, and what neither command accepts.
"""
import re
import sqlite3
import subprocess
import sys
import threading
from contextlib import closing
from types import SimpleNamespace

import pytest
import requests
from cryptography.fernet import Fernet

from errorengine import backup
from errorengine.config import TestingConfig
from tests.helpers import project_copy, start


@pytest.fixture
def installation(tmp_path):
    """
    The commands and the start of an ErrorEngine started once, with a saved connection whose password is encrypted.
    """
    project, port, env = project_copy(tmp_path)

    def command(*arguments):
        """Runs the command, which does one thing and stops; returns its exit code and what it wrote."""
        result = subprocess.run([sys.executable, 'serve.py', *arguments], cwd=project, env=env,
                                capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=60)
        assert 'Traceback' not in result.stderr, result.stderr
        return result.returncode, result.stderr

    def started():
        """serve.py, once it answers: only then is the database open."""
        server = start(project, port, env)
        assert requests.get(f'http://127.0.0.1:{port}/api/health', timeout=30).status_code == 200
        return server
    server = started()
    server.terminate()
    server.wait()
    password = 'enc:v1:' + Fernet(TestingConfig.ENCRYPTION_KEY).encrypt(b'its password').decode()
    with closing(sqlite3.connect(tmp_path / 'ee.db')) as database, database:
        database.execute('CREATE TABLE written (number INTEGER)')
        database.execute("INSERT INTO database_connections (name, db_type, password, is_active, allow_writes) "
                         "VALUES ('Orders', 'oracle', ?, 1, 0)", (password,))
    return command, started


def read(path, sql):
    with closing(sqlite3.connect(path)) as database:
        return database.execute(sql).fetchall()


def test_a_backup_made_while_it_writes_comes_back_whole(installation, tmp_path):
    (command, started), stop = installation, threading.Event()
    server = started()

    def write():
        with closing(sqlite3.connect(tmp_path / 'ee.db', timeout=30)) as database:
            while not stop.is_set():
                with database:   # both rows or none
                    database.executemany('INSERT INTO written VALUES (?)', [(1,), (1,)])
    writer = threading.Thread(target=write)
    writer.start()
    try:
        code, said = command('--backup')
        assert code == 0 and 'Keep a copy of .env too' in said, said
        # To a folder, then twice to the same file
        for target in ('elsewhere', 'new/mine.db', 'new/mine.db'):
            assert command('--backup', str(tmp_path / target))[0] == 0
        code, said = command('--restore', str(tmp_path / 'new' / 'mine.db'))
        assert code == 1 and 'Restore failed: ErrorEngine is running: stop it first' in said, said
    finally:
        stop.set()
        writer.join()
        server.terminate()
        assert server.wait() == 0
    [dated], [there] = [list(folder.iterdir()) for folder in (tmp_path / 'backups', tmp_path / 'elsewhere')]
    assert re.fullmatch(r'errorengine-\d{4}-\d\d-\d\d-\d{6}\.db', dated.name) and there.name[:15] == dated.name[:15]
    assert [path.name for path in (tmp_path / 'new').iterdir()] == ['mine.db']   # one file, with nothing beside it
    assert dated.read_bytes()[18:20] == b'\1\1'   # how SQLite marks a database that is not in WAL mode
    [(rows,)] = read(dated, 'SELECT COUNT(*) FROM written')
    assert rows > 0 and rows % 2 == 0

    # Restored: the database as it was, its password readable, and the replaced one kept
    with closing(sqlite3.connect(tmp_path / 'ee.db')) as database, database:
        database.execute('DELETE FROM database_connections')
    code, said = command('--restore', str(dated))
    assert code == 0, said
    [(saved,)] = read(tmp_path / 'ee.db', 'SELECT password FROM database_connections')
    assert Fernet(TestingConfig.ENCRYPTION_KEY).decrypt(saved.removeprefix('enc:v1:')) == b'its password'
    assert read(tmp_path / 'ee.db', 'SELECT COUNT(*) FROM written') == [(rows,)]
    [replaced] = (tmp_path / 'backups').glob('*-replaced.db')
    assert str(replaced) in said and read(replaced, 'SELECT COUNT(*) FROM database_connections') == [(0,)]
    server = started()
    server.kill()
    server.wait()


def test_a_restore_in_a_new_installation_or_over_a_damaged_database(installation, tmp_path):
    command, _ = installation
    assert command('--backup', str(tmp_path / 'copy.db'))[0] == 0
    for damaged in (False, True):
        (tmp_path / 'ee.db').unlink()
        if damaged:
            (tmp_path / 'ee.db').write_bytes(b'not a database' * 100)
        code, said = command('--restore', str(tmp_path / 'copy.db'))
        assert code == 0 and ('The database it replaces is now' in said) is damaged, said
        assert read(tmp_path / 'ee.db', 'SELECT name FROM database_connections') == [('Orders',)]


def test_what_is_refused_leaves_the_database_as_it_is(installation, tmp_path):
    command, _ = installation

    def content():
        with closing(sqlite3.connect(tmp_path / 'ee.db')) as database:
            return list(database.iterdump())
    before = content()
    (tmp_path / 'notes.db').write_text('not a database', encoding='utf-8')
    with closing(sqlite3.connect(tmp_path / 'other.db')) as other:
        other.execute('CREATE TABLE something (id INTEGER)')
    assert command('--backup', str(tmp_path / 'damaged.db'))[0] == 0
    [(page,)] = read(tmp_path / 'damaged.db', "SELECT rootpage FROM sqlite_master WHERE name = 'database_connections'")
    with open(tmp_path / 'damaged.db', 'r+b') as damaged:
        damaged.seek((page - 1) * 4096 + 8)   # after the header of the page, where its rows are
        damaged.write(b'\xff\xff')
    for option, path, says in (
            ('--restore', 'absent.db', 'Restore failed: there is no database in'),
            ('--restore', 'notes.db', 'not a database'), ('--restore', 'other.db', 'is not a database of ErrorEngine'),
            ('--restore', 'damaged.db', 'damaged.db is damaged: '), ('--backup', 'ee.db', 'is the database itself'),
            ('--backup', 'notes.db/copy.db', 'Backup failed: ')):
        code, said = command(option, str(tmp_path / path))
        assert code == 1 and says in said, said
    assert content() == before
    assert {path.name for path in tmp_path.iterdir()} == {'ErrorEngine', 'ee.db', 'notes.db', 'other.db', 'damaged.db'}


def test_what_was_beside_the_replaced_database_goes_with_it(tmp_path, monkeypatch):
    """
    SQLite would read it into the restored one. Usually SQLite itself has deleted these files, when it opened the
    database.
    """
    monkeypatch.setattr(backup, '_refuse_if_running', lambda database: None)
    with closing(sqlite3.connect(tmp_path / 'copy.db')) as copy:
        copy.execute('CREATE TABLE monitored_queries (id INTEGER)')
    for beside in ('', '-wal', '-shm'):
        (tmp_path / f'ee.db{beside}').write_text(beside)
    backup._restore(tmp_path / 'ee.db', tmp_path / 'copy.db')
    assert {path.name for path in tmp_path.iterdir()} == {'copy.db', 'ee.db', 'backups'}
    assert sorted(path.read_text() for path in (tmp_path / 'backups').iterdir()) == ['', '-shm', '-wal']


def test_a_copy_cut_short_leaves_nothing(tmp_path, monkeypatch):
    """For example when the disk is full, and SQLite leaves its journal behind too."""
    target = tmp_path / 'backups' / 'copy.db'

    class FullDisk(sqlite3.Connection):
        def backup(self, copy):
            for name in ('copy.db.part', 'copy.db.part-journal'):
                (target.parent / name).write_bytes(b'x' * 100)
            raise sqlite3.OperationalError('database or disk is full')
    (tmp_path / 'ee.db').touch()
    monkeypatch.setattr(backup, 'sqlite3', SimpleNamespace(
        connect=lambda path: sqlite3.connect(path, factory=FullDisk), DatabaseError=sqlite3.DatabaseError))
    with pytest.raises(sqlite3.OperationalError, match='disk is full'):
        backup._copy(tmp_path / 'ee.db', target)
    assert list(target.parent.iterdir()) == []
