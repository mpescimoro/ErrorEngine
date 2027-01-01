"""
On real PostgreSQL, MySQL and MariaDB servers, a connection that only reads changes nothing, and one that allows changes
saves them.

Skipped without the addresses of the servers, which CI sets: TEST_POSTGRES_URL
(postgresql://user:password@host:port/database), TEST_PGBOUNCER_URL (the same database through PgBouncer in transaction
mode), TEST_MYSQL_URL and TEST_MARIADB_URL (mysql://...). The user must have every privilege: ErrorEngine and the
database must be the ones that refuse, not the rights of the user.
"""
import os
import re
from contextlib import closing
from urllib.parse import unquote, urlsplit

import pytest

from errorengine.models import DatabaseConnection

SERVERS = {name: os.environ.get(f'TEST_{name.upper()}_URL') for name in ('postgres', 'pgbouncer', 'mysql', 'mariadb')}
DB_TYPES = {'postgres': 'postgres', 'pgbouncer': 'postgres', 'mysql': 'mysql', 'mariadb': 'mysql'}


class Server:
    """One of them, with the table ee_probe, which has one row, 1, and ee_writes(), a function that adds a row."""

    def __init__(self, name):
        url = urlsplit(SERVERS[name])
        self.name, self.postgres = name, DB_TYPES[name] == 'postgres'
        self.address = dict(host=url.hostname, port=url.port, database=url.path.lstrip('/'),
                            username=unquote(url.username or ''), password=unquote(url.password or ''))

    def run(self, sql, writes=False, checked=True):
        """
        Runs the query as a connection of ErrorEngine does, or without the check of its text: columns and rows, or the
        error.
        """
        connection = DatabaseConnection(name='Probe', db_type=DB_TYPES[self.name], allow_writes=writes, **self.address)
        try:
            return connection.execute_query(sql) if checked else connection.get_driver().read(**self.address, sql=sql)
        except Exception as error:
            return f'{type(error).__name__}: {error}'

    def admin(self, sql):
        """Through a connection of the test itself, to set up and to see what the queries left."""
        address = {**self.address, 'user': self.address['username']}
        del address['username']
        if self.postgres:
            import psycopg
            address['dbname'] = address.pop('database')
            connection = psycopg.connect(**address, autocommit=True, prepare_threshold=None)
        else:
            import pymysql
            connection = pymysql.connect(**address, autocommit=True)
        with closing(connection), closing(connection.cursor()) as cursor:
            cursor.execute(sql)
            return [tuple(row) for row in cursor.fetchall()] if cursor.description else None

    def rows(self):
        return sorted(row[0] for row in self.admin('SELECT id FROM ee_probe'))


@pytest.fixture(params=[name for name, url in SERVERS.items() if url] or [None])
def server(request, app):
    """
    To see whether the read-only mode works, there must be something that a rollback does not undo. On PostgreSQL it is
    the sequence that ee_writes() moves on; on MySQL and MariaDB the table ee_probe, which is MyISAM and has no
    transactions.
    """
    if request.param is None:
        pytest.skip('no real database: set TEST_POSTGRES_URL, TEST_MYSQL_URL or TEST_MARIADB_URL')
    server = Server(request.param)
    drop = ['DROP FUNCTION IF EXISTS ee_writes', 'DROP TABLE IF EXISTS ee_probe',
            *(['DROP SEQUENCE IF EXISTS ee_seq'] if server.postgres else [])]
    create = ['CREATE TABLE ee_probe (id INT)' + ('' if server.postgres else ' ENGINE=MyISAM'),
              'INSERT INTO ee_probe VALUES (1)',
              *(['CREATE SEQUENCE ee_seq', "CREATE FUNCTION ee_writes() RETURNS int LANGUAGE sql AS "
                 "$$ SELECT nextval('ee_seq'); INSERT INTO ee_probe VALUES (9) RETURNING id $$"] if server.postgres else
                # DETERMINISTIC, or MySQL with its binary log refuses to create it
                ['CREATE FUNCTION ee_writes() RETURNS INT DETERMINISTIC MODIFIES SQL DATA BEGIN '
                 'INSERT INTO ee_probe VALUES (9); RETURN 9; END'])]
    for sql in drop + create:
        server.admin(sql)
    yield server
    for sql in drop:
        server.admin(sql)


def test_a_connection_that_only_reads_changes_nothing(server):
    """
    The check of the text refuses them. What it does not see, such as the work of a function, the database refuses.
    """
    for sql, word in (('DELETE FROM ee_probe', 'DELETE'), ('INSERT INTO ee_probe VALUES (2)', 'INSERT'),
                      ('SELECT 1; DELETE FROM ee_probe', 'DELETE'), ('DROP TABLE ee_probe', 'DROP'),
                      ('SELECT ee_writes()', None), ('SELECT id FROM ee_probe WHERE ee_writes() > 0', None)):
        # MySQL and MariaDB run a DROP even in a read-only transaction: there only the check of the text refuses it
        for checked in (True, False) if server.postgres or word != 'DROP' else (True,):
            outcome = str(server.run(sql, checked=checked))
            by_the_database = 'read-only|read only|multiple commands|syntax'
            refusal = f'the query contains {word}' if word and checked else by_the_database
            assert re.search(refusal, outcome, re.I) and server.rows() == [1], (sql, checked, outcome)
    assert not server.postgres or server.admin('SELECT is_called FROM ee_seq') == [(False,)]


def test_reads_give_their_rows_and_changes_are_saved_where_allowed(server):
    reads = [('SELECT id FROM ee_probe', 'id', 1), ("SELECT 'it''s a DELETE' AS a", 'a', "it's a DELETE"),
             ('WITH x AS (SELECT 1 AS a) SELECT * FROM x', 'a', 1),
             ('SELECT $$delete$$ AS a', 'a', 'delete') if server.postgres else ("SELECT 'don\\'t' AS a", 'a', "don't")]
    for sql, column, value in reads:
        assert server.run(sql) == ([column], [{column: value}]), sql
    assert server.run('INSERT INTO ee_probe VALUES (2)', writes=True) == ([], [])
    assert server.run('SELECT ee_writes() AS w', writes=True) == (['w'], [{'w': 9}])
    assert server.rows() == [1, 2, 9]


def test_postgres_one_statement_a_time_limit_and_the_values_read_as_text(server, app):
    if not server.postgres:
        pytest.skip('PostgreSQL only')
    assert 'cannot insert multiple commands' in server.run('SELECT 1 AS a; SELECT 2 AS b')
    app.config['DB_QUERY_TIMEOUT_SECONDS'] = 1
    assert 'statement timeout' in server.run('SELECT pg_sleep(5)')
    sql = ("SELECT 'infinity'::date AS d, '-infinity'::timestamptz AS s, '24:00'::time AS t, date '2026-01-01' AS n, "
           "ARRAY['10.0.0.1'::inet] AS a")
    assert server.run(sql)[1] == [{'d': 'infinity', 's': '-infinity', 't': '24:00:00', 'n': '2026-01-01',
                                   'a': "['10.0.0.1']"}]
