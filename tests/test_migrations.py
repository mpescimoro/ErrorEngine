"""
The internal database at every start. A new one has what the models declare, one of an earlier version gets what it
lacks, and one that is too old stops ErrorEngine before anything changes. Also, its reads use the indexes.
"""
import pytest
from sqlalchemy import inspect, text

from errorengine.migrations import prepare_database
from errorengine.models import db
from tests.helpers import make_query


def columns(table):
    return {column['name'] for column in inspect(db.engine).get_columns(table)}


def indexes():
    return {index['name'] for table in ('error_records', 'query_logs', 'email_logs')
            for index in inspect(db.engine).get_indexes(table)}


def execute(*statements):
    """Through a connection of its own, because the one of the session keeps what it has read."""
    db.session.commit()
    with db.engine.begin() as connection:
        return [connection.execute(text(statement)) for statement in statements]


def test_an_existing_database_gets_the_columns_and_the_indexes_it_lacks(app, caplog):
    """The rows stay, with 0, false or nothing in the new columns. At the next start there is nothing to add."""
    make_query()
    every_index = indexes()
    execute("INSERT INTO error_records (query_id, error_hash, error_data) VALUES (1, 'h1', '{}')",
            'ALTER TABLE error_records DROP COLUMN notified_to', 'ALTER TABLE error_records DROP COLUMN notify_pending',
            'ALTER TABLE monitored_queries DROP COLUMN consecutive_failures',
            'DROP INDEX ix_error_records_resolved_at', 'DROP INDEX ix_query_logs_executed_at')
    caplog.set_level('INFO')
    prepare_database()
    assert [record.getMessage().removeprefix('Database updated: added ') for record in caplog.records] == [
        'column monitored_queries.consecutive_failures', 'column error_records.notified_to',
        'column error_records.notify_pending', 'index ix_error_records_resolved_at', 'index ix_query_logs_executed_at']
    with db.engine.connect() as connection:
        assert tuple(connection.execute(text('SELECT error_hash, notified_to, notify_pending, consecutive_failures '
                                             'FROM error_records JOIN monitored_queries'))
                     .one()) == ('h1', None, 0, 0)
    assert indexes() == every_index
    caplog.clear()
    prepare_database()
    assert caplog.records == []


@pytest.mark.parametrize('missing', ['DROP TABLE schema_migrations', 'DELETE FROM schema_migrations WHERE number = 2'])
def test_a_database_of_an_older_version_stops_errorengine(app, caplog, missing):
    """It lacks what the versions up to 2.6.1 changed in the data, so it must go through 2.6.1 first."""
    prepare_database()
    execute(missing, 'ALTER TABLE error_records DROP COLUMN notified_to')
    with pytest.raises(SystemExit):
        prepare_database()
    assert 'The database is of an older version. Update to 2.6.1 first' in caplog.text
    assert 'notified_to' not in columns('error_records')


@pytest.mark.parametrize('sql, index', [
    # Every check, every minute of the scheduler
    ('SELECT * FROM error_records WHERE query_id = 1 AND resolved_at IS NULL', 'ix_error_records_query_active'),
    ('SELECT 1 FROM error_records WHERE resolved_at IS NULL AND notify_pending = 1', 'ix_error_records_resolved_at'),
    # The cleanup, the pages, the statistics
    ("SELECT 1 FROM query_logs WHERE executed_at < '2026-01-01'", 'ix_query_logs_executed_at'),
    ('SELECT * FROM query_logs WHERE query_id = 1 ORDER BY executed_at DESC LIMIT 20', 'ix_query_logs_query_time'),
    ("SELECT 1 FROM error_records WHERE first_seen_at >= '2026-01-01'", 'ix_error_records_first_seen_at'),
    ("SELECT 1 FROM email_logs WHERE sent_at >= '2026-01-01'", 'ix_email_logs_sent_at'),
])
def test_the_reads_use_the_indexes(app, sql, index):
    """With some months of errors a read without them takes seconds."""
    with db.engine.connect() as connection:
        assert index in str(connection.execute(text(f'EXPLAIN QUERY PLAN {sql}')).all())
