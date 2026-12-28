"""
serve.py --backup and --restore, for real, in a copy of the project: the database copied while ErrorEngine runs and
writes, put back in another installation with the key of .env, and what neither command accepts.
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


def serve(project, env, *arguments):
    """The command, which does one thing and stops: its exit code and what it wrote."""
    result = subprocess.run([sys.executable, 'serve.py', *arguments], cwd=project, env=env, capture_output=True,
                            text=True, stdin=subprocess.DEVNULL, timeout=60)
    assert 'Traceback' not in result.stderr, result.stderr
    return result.returncode, result.stderr


def started(project, port, env):
    """serve.py once it answers: only then the database is open."""
    server = start(project, port, env)
    assert requests.get(f'http://127.0.0.1:{port}/api/health', timeout=30).status_code == 200
    return server


def database_of(tmp_path):
    return closing(sqlite3.connect(tmp_path / 'ee.db', timeout=30))


@pytest.fixture
def installation(tmp_path):
    """ErrorEngine started once, with a connection saved and its password encrypted."""
    project, port, env = project_copy(tmp_path)
    server = started(project, port, env)
    server.terminate()
    server.wait()
    password = 'enc:v1:' + Fernet(TestingConfig.ENCRYPTION_KEY).encrypt(b'its password').decode()
    with database_of(tmp_path) as database, database:
        database.execute('CREATE TABLE written (number INTEGER)')
        database.execute("INSERT INTO database_connections (name, db_type, password, is_active, allow_writes) "
                         "VALUES ('Orders', 'oracle', ?, 1, 0)", (password,))
    return project, port, env


def test_a_backup_made_while_it_writes_comes_back_whole(installation, tmp_path):
    project, port, env = installation
    server, stop = started(project, port, env), threading.Event()

    def write():
        number = 0
        with database_of(tmp_path) as database:
            while not stop.is_set():
                number += 1
                with database:   # two rows or none
                    database.executemany('INSERT INTO written VALUES (?)', [(number,), (number,)])
    writer = threading.Thread(target=write)
    writer.start()
    try:
        code, said = serve(project, env, '--backup')
        assert code == 0 and 'Keep a copy of .env too' in said, said
        assert serve(project, env, '--backup', str(tmp_path / 'elsewhere'))[0] == 0
        assert serve(project, env, '--backup', str(tmp_path / 'new' / 'mine.db'))[0] == 0
        # The restore does nothing while ErrorEngine runs, which goes on
        code, said = serve(project, env, '--restore', str(tmp_path / 'new' / 'mine.db'))
        assert code == 1 and 'Restore failed: ErrorEngine is running: stop it first' in said, said
    finally:
        stop.set()
        writer.join()
        server.terminate()
        assert server.wait() == 0

    [dated], [there] = [list(folder.iterdir()) for folder in (tmp_path / 'backups', tmp_path / 'elsewhere')]
    assert re.fullmatch(r'errorengine-\d{4}-\d\d-\d\d-\d{6}\.db', dated.name) and there.name[:15] == dated.name[:15]
    assert [path.name for path in (tmp_path / 'new').iterdir()] == ['mine.db']   # one file, nothing beside it
    assert dated.read_bytes()[18:20] == b'\1\1'   # as SQLite marks a database not in WAL mode
    with closing(sqlite3.connect(dated)) as copy:
        rows, numbers = copy.execute('SELECT COUNT(*), COUNT(DISTINCT number) FROM written').fetchone()
        assert rows == 2 * numbers > 0

    # Changed after the backup, then put back: the database as it was, its password readable, the replaced one kept
    with database_of(tmp_path) as database, database:
        database.execute('DELETE FROM database_connections')
    code, said = serve(project, env, '--restore', str(dated))
    assert code == 0, said
    with database_of(tmp_path) as database:
        [(saved,)] = database.execute('SELECT password FROM database_connections')
        assert Fernet(TestingConfig.ENCRYPTION_KEY).decrypt(saved.removeprefix('enc:v1:')) == b'its password'
        assert database.execute('SELECT COUNT(*) FROM written').fetchone() == (rows,)
    [replaced] = (tmp_path / 'backups').glob('*-replaced.db')
    assert str(replaced) in said
    with closing(sqlite3.connect(replaced)) as before:
        assert before.execute('SELECT COUNT(*) FROM database_connections').fetchone() == (0,)
    server = started(project, port, env)
    server.kill()
    server.wait()


def test_a_restore_in_a_new_installation_or_over_a_damaged_database(installation, tmp_path):
    project, port, env = installation
    copy = tmp_path / 'copy.db'
    assert serve(project, env, '--backup', str(copy))[0] == 0
    for damaged in (False, True):
        (tmp_path / 'ee.db').unlink()
        if damaged:
            (tmp_path / 'ee.db').write_bytes(b'not a database' * 100)
        code, said = serve(project, env, '--restore', str(copy))
        assert code == 0 and ('The database it replaces is now' in said) is damaged, said
        with database_of(tmp_path) as database:
            assert database.execute('SELECT name FROM database_connections').fetchall() == [('Orders',)]


def test_what_is_refused_leaves_the_database_as_it_is(installation, tmp_path):
    project, port, env = installation
    with database_of(tmp_path) as database:
        before = list(database.iterdump())
    (tmp_path / 'notes.db').write_text('not a database', encoding='utf-8')
    assert serve(project, env, '--backup', str(tmp_path / 'damaged.db'))[0] == 0
    with closing(sqlite3.connect(tmp_path / 'damaged.db')) as copy:
        [page] = copy.execute("SELECT rootpage FROM sqlite_master WHERE name = 'database_connections'").fetchone()
    with open(tmp_path / 'damaged.db', 'r+b') as damaged:
        damaged.seek((page - 1) * 4096 + 8)   # after the header of the page: where its rows are
        damaged.write(b'\xff\xff')
    with closing(sqlite3.connect(tmp_path / 'other.db')) as other:
        other.execute('CREATE TABLE something (id INTEGER)')
    for arguments, says in (
            (['--restore', str(tmp_path / 'absent.db')], 'Restore failed: there is no database in'),
            (['--restore', str(tmp_path / 'notes.db')], 'Restore failed: file is not a database'),
            (['--restore', str(tmp_path / 'other.db')], 'is not a database of ErrorEngine'),
            (['--restore', str(tmp_path / 'damaged.db')], 'damaged.db is damaged: '),
            (['--restore', ''], 'Restore failed: there is no database in'),
            (['--backup', str(tmp_path / 'ee.db')], 'is the database itself')):
        code, said = serve(project, env, *arguments)
        assert code == 1 and says in said, said
    code, said = serve(project, dict(env, DATABASE_URL='postgresql://db.local/errorengine'), '--backup')
    assert code == 1 and 'copy it with its own tools' in said, said
    with database_of(tmp_path) as database:
        assert list(database.iterdump()) == before
    assert {path.name for path in tmp_path.iterdir()} == {'ErrorEngine', 'ee.db', 'notes.db', 'other.db',
                                                         'damaged.db'}


def test_a_copy_cut_short_leaves_nothing(tmp_path, monkeypatch):
    """As by a full disk, where SQLite leaves its journal too."""
    target = tmp_path / 'backups' / 'copy.db'

    class FullDisk(sqlite3.Connection):
        def backup(self, copy):
            for name in ('copy.db.part', 'copy.db.part-journal'):
                (target.parent / name).write_bytes(b'x' * 100)
            raise sqlite3.OperationalError('database or disk is full')
    source = tmp_path / 'ee.db'
    source.touch()
    monkeypatch.setattr(backup, 'sqlite3', SimpleNamespace(
        connect=lambda path: sqlite3.connect(path, factory=FullDisk), DatabaseError=sqlite3.DatabaseError))
    with pytest.raises(sqlite3.OperationalError, match='disk is full'):
        backup._copy(source, target)
    assert list(target.parent.iterdir()) == []
