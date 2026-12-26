"""
Numbered migrations of ErrorEngine's database: each runs once, in order, at the start, with the record that it
ran in the same transaction. A new database records those of the versions before as done; one of an older
version stops ErrorEngine before anything changes.
"""
import logging
import sqlite3
from unittest.mock import patch

import pytest
from sqlalchemy import text

from errorengine import migrations
from errorengine.models import db, ErrorRecord, SchemaMigration
from tests.helpers import make_query


def applied():
    return [number for (number,) in db.session.query(SchemaMigration.number).order_by(SchemaMigration.number)]


def add_error(query, error_hash, resolved=False, data=None):
    error = ErrorRecord(query_id=query.id, error_hash=error_hash)
    error.set_error_data(data or {'ID': 1})
    if resolved:
        from errorengine.utils import get_utc_now
        error.resolved_at = get_utc_now()
    db.session.add(error)
    db.session.commit()
    return error


def test_a_new_database_has_them_all(app):
    """The migrations of before are recorded as done, and their numbers are not used again."""
    assert applied() == [number for number, _ in migrations.BASELINE] == [1, 2]
    assert not {number for number, _, _ in migrations.MIGRATIONS} & set(applied())
    assert migrations.run_migrations() == []


def file_database(tmp_path, monkeypatch):
    """The app at every create_app on the same SQLite file, as at each start of ErrorEngine."""
    from errorengine import config
    monkeypatch.setattr(config.TestingConfig, 'SQLALCHEMY_DATABASE_URI',
                        f"sqlite:///{(tmp_path / 'errorengine.db').as_posix()}")


def stop(app):
    with app.app_context():
        db.session.remove()
        db.engine.dispose()


def test_a_database_of_an_older_version_stops_errorengine(tmp_path, monkeypatch, caplog):
    """Tables without migrations 1 and 2: it has to go through 2.6.1 first, and nothing is changed."""
    from errorengine.app import create_app
    file_database(tmp_path, monkeypatch)
    stop(create_app('testing'))
    app = create_app('testing')
    with app.app_context():
        assert applied() == [1, 2]
        with db.engine.begin() as connection:
            connection.execute(text('DROP TABLE schema_migrations'))
            connection.execute(text('ALTER TABLE error_records DROP COLUMN notified_to'))
    stop(app)
    with caplog.at_level(logging.CRITICAL, logger='errorengine.migrations'), pytest.raises(SystemExit):
        create_app('testing')
    assert 'The database is of an older version: update to 2.6.1 first' in caplog.text
    with sqlite3.connect(tmp_path / 'errorengine.db') as connection:
        tables = {name for (name,) in connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        error_columns = {row[1] for row in connection.execute('PRAGMA table_info(error_records)')}
    connection.close()
    assert 'schema_migrations' not in tables and 'notified_to' not in error_columns


def test_in_order_and_all_or_nothing(app):
    query = make_query()
    ran = []

    def works(session):
        ran.append(3)

    def fails(session):
        session.execute(text("UPDATE error_records SET error_hash = 'changed'"))
        raise ValueError('the database refused it')

    add_error(query, 'h')
    with patch.object(migrations, 'MIGRATIONS', [(4, 'fails', fails), (3, 'works', works)]):
        with pytest.raises(ValueError, match='refused'):
            migrations.run_migrations()
    db.session.expire_all()
    assert ran == [3] and applied() == [1, 2, 3]       # 3 ran first, though listed after 4, and stays
    assert ErrorRecord.query.one().error_hash == 'h'   # 4 left nothing behind
