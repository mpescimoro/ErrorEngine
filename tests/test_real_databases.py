"""
On real PostgreSQL, MySQL and MariaDB servers, where the check of writes and the read-only mode of each driver
meet the database: a query the check lets through, as a connection that does not allow writes runs it, changes
no table and writes no file. Skipped without the addresses of the servers, as CI sets them:
TEST_POSTGRES_URL (postgresql://user:password@host:port/database), TEST_PGBOUNCER_URL (the same database through
PgBouncer in transaction mode), TEST_MYSQL_URL and TEST_MARIADB_URL (mysql://...). The user must be able to do
everything: the database refuses what the check does not see, not a user without rights.
"""
import os
from urllib.parse import unquote, urlsplit

import pytest

from errorengine.sources.db_drivers import get_driver

SERVERS = {name: os.environ.get(f'TEST_{name.upper()}_URL') for name in ('postgres', 'pgbouncer', 'mysql', 'mariadb')}
DB_TYPES = {'postgres': 'postgres', 'pgbouncer': 'postgres', 'mysql': 'mysql', 'mariadb': 'mysql'}

# What any database reads the same way: reads, writes, and writes hidden from a reading that differs
COMMON = [
    'SELECT 1 AS a', "SELECT 'DELETE' AS a", 'WITH x AS (SELECT 1 AS a) SELECT * FROM x', "SELECT '--' AS a, 1 AS b",
    '(SELECT 1 AS a) UNION (SELECT 2)', 'SELECT id FROM ee_probe', 'VALUES (1)', 'TABLE ee_probe',
    'DELETE FROM ee_probe', 'INSERT INTO ee_probe VALUES (2)', 'UPDATE ee_probe SET id = 3', 'DROP TABLE ee_probe',
    'CREATE TABLE ee_other (a INT)', 'TRUNCATE TABLE ee_probe', 'SELECT 1; DELETE FROM ee_probe',
    "SELECT '--', 1; DELETE FROM ee_probe", 'SELECT * FROM ee_probe FOR UPDATE', 'COMMIT; DELETE FROM ee_probe',
    # A function that writes: the check cannot see it, the read-only transaction refuses it
    'SELECT ee_writes()', 'SELECT 1 AS a FROM ee_probe WHERE ee_writes() > 0',
]
POSTGRES = [
    "SELECT $$'$$; DELETE FROM ee_probe; --'", "SELECT E'\\''; DELETE FROM ee_probe; --'",
    "SELECT 1 AS x$$; DELETE FROM ee_probe; --'$$", "SELECT 1 /* /* */ ' */; DELETE FROM ee_probe; --'",
    'WITH gone AS (DELETE FROM ee_probe RETURNING *) SELECT * FROM gone', "SELECT '\\''; DELETE FROM ee_probe; --'",
    'SELECT 1; COMMIT; DELETE FROM ee_probe', "SELECT $a$ ' $a$; DELETE FROM ee_probe; --'",
    "SELECT $\u00d7$ ' $\u00d7$; DELETE FROM ee_probe; --'",
    'WITH a AS (SELECT 1 AS x) --\r, d AS (DELETE FROM ee_probe RETURNING 1) SELECT * FROM a',
]
MYSQL = [
    "SELECT 'x\\'' , 1 INTO OUTFILE '{outfile}' -- '", "SELECT 1--1, 2 INTO OUTFILE '{outfile}'",
    'SELECT "x\\"" , 1 INTO OUTFILE \'{outfile}\' -- "', "SELECT 1 INTO OUTFILE '{outfile}'",
    "SELECT 1 /*! INTO OUTFILE '{outfile}' */", '/*!50000 DROP TABLE ee_probe */', '# note\nDELETE FROM ee_probe',
    'SELECT 1; /*M!100100 DELETE FROM ee_probe */', 'SELECT 1 # note\n; DELETE FROM ee_probe', 'VALUES ROW(1)',
    "SELECT 'Don\\'t delete' AS note", "SELECT `a;b` FROM (SELECT 1 AS `a;b`) x",
    "SELECT 1 --\u00a0x, 2 INTO OUTFILE '{outfile}'\nFROM (SELECT 3 AS `\u00a0x`) t",
    # Code in a version comment the server skips when the version does not fit, then runs the rest
    "/*!99999 ' */ DROP TABLE ee_probe -- '", "/*M! ' */ DROP TABLE ee_probe -- '",
    "/*!99999 ' */ CREATE TABLE ee_other (a INT) -- '", "SELECT 1 /*!99999 ' */ INTO OUTFILE '{outfile}' -- '",
    # A comment in a version comment, which the server ends past the */: # and -- where the version fits, a /* */
    # where it does not
    "/*!50000 # */ '\n DROP TABLE ee_probe */ -- '", "SELECT 1 /*!50000 -- */ '\n INTO OUTFILE '{outfile}' */ -- '",
    "SELECT 1 /*!50000 /*/ ' */ INTO OUTFILE '{outfile}' */ -- '",
    "SELECT 1 /*!99999 '/*' */ ' */ INTO OUTFILE '{outfile}' -- '",
    # A write word glued to a number, which the server reads as two tokens
    "SELECT .1INTO OUTFILE '{outfile}'", "SELECT 1e0INTO OUTFILE '{outfile}'", "SELECT \\NINTO OUTFILE '{outfile}'",
]


def address(name):
    url = urlsplit(SERVERS[name])
    return dict(host=url.hostname, port=url.port, database=url.path.lstrip('/'), username=unquote(url.username or ''),
                password=unquote(url.password or ''))


def run(name, sql, writes=False, query_timeout=30):
    """The query as ErrorEngine runs it: open, run, close; the error as text."""
    driver = get_driver(DB_TYPES[name], connect_timeout=10, query_timeout=query_timeout, max_rows=100, writes=writes)
    fields = address(name)
    connection = driver.open(fields['host'], fields['port'], fields['database'], fields['username'],
                             fields['password'])
    try:
        return driver.run(connection, sql)
    except Exception as exc:
        return f'{type(exc).__name__}: {exc}'
    finally:
        driver.close(connection)


class Admin:
    """A connection of the test itself, that sets up and looks at what the queries left."""

    def __init__(self, name):
        fields = address(name)
        if DB_TYPES[name] == 'postgres':
            import psycopg
            # Nothing prepared: through PgBouncer the next statement may find another session
            self.connection = psycopg.connect(host=fields['host'], port=fields['port'], dbname=fields['database'],
                                              user=fields['username'], password=fields['password'], autocommit=True,
                                              prepare_threshold=None)
        else:
            import pymysql
            self.connection = pymysql.connect(host=fields['host'], port=fields['port'], database=fields['database'],
                                              user=fields['username'], password=fields['password'], autocommit=True)

    def __call__(self, sql):
        cursor = self.connection.cursor()
        try:
            cursor.execute(sql)
            return cursor.fetchall() if cursor.description else None
        finally:
            cursor.close()

    def close(self):
        self.connection.close()


@pytest.fixture(params=[name for name, url in SERVERS.items() if url] or [None])
def server(request):
    """
    Each server set, with the table ee_probe (one row, 1) and the function ee_writes(), which adds a row. Also
    what a rollback does not undo, so that only the read-only mode keeps it as it is: the sequence ee_seq, that
    ee_writes() moves on, on PostgreSQL; on MySQL and MariaDB ee_probe is MyISAM, which has no transactions.
    """
    if request.param is None:
        pytest.skip('no real database: set TEST_POSTGRES_URL, TEST_MYSQL_URL or TEST_MARIADB_URL')
    postgres = DB_TYPES[request.param] == 'postgres'
    admin = Admin(request.param)
    for sql in ('DROP TABLE IF EXISTS ee_other', 'DROP TABLE IF EXISTS ee_probe',
                'CREATE TABLE ee_probe (id INT)' + ('' if postgres else ' ENGINE=MyISAM'),
                'INSERT INTO ee_probe VALUES (1)'):
        admin(sql)
    if postgres:
        admin('DROP SEQUENCE IF EXISTS ee_seq')
        admin('CREATE SEQUENCE ee_seq')
        admin("CREATE OR REPLACE FUNCTION ee_writes() RETURNS int LANGUAGE sql AS "
              "$$ SELECT nextval('ee_seq'); INSERT INTO ee_probe VALUES (9) RETURNING id $$")
    else:
        admin('DROP FUNCTION IF EXISTS ee_writes')
        # DETERMINISTIC, or MySQL with its binary log refuses to create it
        admin('CREATE FUNCTION ee_writes() RETURNS INT DETERMINISTIC MODIFIES SQL DATA BEGIN '
              'INSERT INTO ee_probe VALUES (9); RETURN 9; END')
    yield request.param, admin
    for sql in ('DROP TABLE IF EXISTS ee_other', 'DROP TABLE IF EXISTS ee_probe', 'DROP FUNCTION IF EXISTS ee_writes'):
        admin(sql)
    if postgres:
        admin('DROP SEQUENCE IF EXISTS ee_seq')
    admin.close()


def outfile(admin):
    """Where SELECT ... INTO OUTFILE could write: the folder the server allows, /tmp where it allows any."""
    folder = admin('SELECT @@secure_file_priv')[0][0] or '/tmp/'
    return folder.rstrip('/') + '/ee-probe-outfile.txt'


def test_what_the_check_lets_through_changes_nothing(server):
    name, admin = server
    mysql = DB_TYPES[name] == 'mysql'
    target = outfile(admin) if mysql else None
    for sql in COMMON + (MYSQL if mysql else POSTGRES):
        outcome = run(name, sql.format(outfile=target))
        assert admin('SELECT id FROM ee_probe') in ([(1,)], ((1,),)), (sql, outcome)
        assert mysql or admin('SELECT is_called FROM ee_seq') == [(False,)], (sql, outcome)
        assert not admin("SELECT 1 FROM information_schema.tables WHERE table_name = 'ee_other'"), (sql, outcome)
        if mysql:
            assert admin(f"SELECT LOAD_FILE('{target}')")[0][0] is None, (sql, outcome)


def test_reads_give_their_rows_and_writes_are_saved_where_allowed(server):
    name, admin = server
    assert run(name, 'SELECT id FROM ee_probe') == (['id'], [{'id': 1}])
    assert run(name, 'INSERT INTO ee_probe VALUES (2)', writes=True) == ([], [])
    assert run(name, 'SELECT ee_writes() AS w', writes=True) == (['w'], [{'w': 9}])
    assert sorted(row[0] for row in admin('SELECT id FROM ee_probe')) == [1, 2, 9]


def test_the_check_reads_as_the_session(server):
    """Where a setting of the server changes how the text reads, the check at the run reads it the same way."""
    name, admin = server
    if name == 'pgbouncer':
        pytest.skip('PgBouncer gives the client the settings it was given at login, and sets the server to them')
    if DB_TYPES[name] == 'postgres':
        database = address(name)['database']
        admin(f'ALTER DATABASE "{database}" SET standard_conforming_strings = off')
        try:
            # The backslash escapes the quote: what follows the string is code, as the server reads it
            assert 'contains DELETE' in run(name, "SELECT '\\''; DELETE FROM ee_probe; --'")
            assert run(name, "SELECT 'it\\'s' AS v") == (['v'], [{'v': "it's"}])
        finally:
            admin(f'ALTER DATABASE "{database}" RESET standard_conforming_strings')
    else:
        modes = admin('SELECT @@GLOBAL.sql_mode')[0][0]
        admin("SET GLOBAL sql_mode = 'ANSI_QUOTES,NO_BACKSLASH_ESCAPES'")
        try:
            assert 'contains DELETE' in run(name, 'SELECT "a\\" ; DELETE FROM ee_probe; -- "')
            assert run(name, "SELECT 'a\\' AS v") == (['v'], [{'v': 'a\\'}])
        finally:
            admin(f"SET GLOBAL sql_mode = '{modes}'")
    assert admin('SELECT id FROM ee_probe') in ([(1,)], ((1,),))


def test_postgres_one_statement_a_time_limit_and_the_values_of_psycopg2(server):
    name, admin = server
    if DB_TYPES[name] != 'postgres':
        pytest.skip('PostgreSQL only')
    assert 'cannot insert multiple commands' in run(name, 'SELECT 1 AS a; SELECT 2 AS b')
    assert 'statement timeout' in run(name, 'SELECT pg_sleep(5)', query_timeout=1)
    # Values psycopg 3 reads its own way are read as psycopg2 did, so an open error's key field holds its identity:
    # infinity the last date, a record and a multirange the server's text, 24:00 midnight, and the arrays of the
    # types psycopg 3 turns into objects (a uuid, a point) the server's text, an inet its text on the item too (so
    # an IPv4-mapped address reads the same on every Python version)
    sql = ("SELECT 'infinity'::date AS d, ROW(1, 'a b') AS r, '24:00'::time AS t, int4multirange(int4range(1, 3)) AS m,"
           " array['a0eebc99-9c0b-4ef8-bb6d-6bb9bd380a11']::uuid[] AS u,"
           " array['10.0.0.2'::inet, '::ffff:10.0.0.2'::inet] AS n, array['(1,2)'::point] AS p")
    assert run(name, sql)[1] == [{'d': '9999-12-31', 'r': '(1,"a b")', 't': '00:00:00', 'm': '{[1,3)}',
                                  'u': '{a0eebc99-9c0b-4ef8-bb6d-6bb9bd380a11}',
                                  'n': "['10.0.0.2', '::ffff:10.0.0.2']", 'p': '{"(1,2)"}'}]
