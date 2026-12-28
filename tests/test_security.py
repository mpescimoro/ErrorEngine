"""
Security: escaped names and messages, write statements in Test query, secrets kept out of
messages and logs, no scheduler REST API, the production server (start scripts, settings
checked at startup, one copy per port, orderly stop).
"""
import http.client
import io
import json
import logging
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
from contextlib import closing
from pathlib import Path
from unittest.mock import MagicMock

import pytest
import requests
from flask import Flask
from flask_apscheduler import APScheduler
from sqlalchemy.exc import OperationalError

from errorengine import STATIC, TEMPLATES
from errorengine.app import CONTENT_SECURITY_POLICY
from errorengine.config import Config, DevelopmentConfig, ProductionConfig
from errorengine.models import db, MonitoredQuery, DatabaseConnection, NotificationChannel, QueryLog
from errorengine.sources.db_drivers import ALL_DRIVERS, write_keyword
from errorengine.sources.db_drivers.reading import Reading
from errorengine.utils import get_configured_timezone, redact_secrets, RedactSecretsFilter
from tests import edges
from tests.helpers import job_result, make_channel, make_query, project_copy, start

ROOT = Path(__file__).resolve().parent.parent


NAME = "Order's errors <script>window.x=1</script>"
NAME_ESCAPED = 'Order&#39;s errors &lt;script&gt;window.x=1&lt;/script&gt;'


class TestConfirmationsAndXss:

    def test_no_style_in_the_html(self):
        """
        The policy refuses styles written in a page too: no style attribute or <style> in the templates, in the HTML
        the scripts write (nor set as an attribute) or in what the types of channel declare; no data: images in the
        sheets. The email template is not a page.
        """
        from errorengine.notifications.channels import CHANNEL_TYPES
        found = []
        for path in sorted(TEMPLATES.rglob('*.html')):
            if path.parent.name == 'email':
                continue
            text = re.sub(r'\{%.*?%\}', ' ', path.read_text(encoding='utf-8'), flags=re.S)   # a macro's style=
            found += [f'{path.name}: {m}' for m in re.findall(r'\sstyle\s*=|<style\b', text, re.I)]
        for path in sorted((STATIC / 'js').rglob('*.js')):
            text = path.read_text(encoding='utf-8')
            found += [f'{path.name}: {m}' for m in re.findall(
                r'\sstyle\s*=|<style\b|setAttribute\(\s*["\'`]style', text, re.I)]
        for path in sorted(STATIC.rglob('*.css')):
            text = path.read_text(encoding='utf-8')
            found += [f'{path.name}: {m}' for m in re.findall(r'url\(\s*["\']?data:', text, re.I)]
        for kind in CHANNEL_TYPES.values():
            guide = kind.guide
            html = ' '.join([guide.about, *guide.points] + [field.help or '' for field in kind.fields])
            found += [f'{kind.name}: {m}' for m in re.findall(r'\sstyle\s*=|<style\b', html, re.I)]
        assert found == []

    def test_no_javascript_in_the_html(self):
        """
        The pages run only the files of static/js, as the Content-Security-Policy wants (script-src 'self'): no
        <script> with code in the templates (a JSON block is data), no on... attribute, quoted or not, no javascript:
        link, in the templates or in the HTML the scripts write; and no code from text in the scripts (eval, new
        Function, a timer given a string), which that policy refuses too. The email template is not a page.
        """
        found = []
        for path in sorted(TEMPLATES.rglob('*.html')):
            if path.parent.name == 'email':
                continue
            text = path.read_text(encoding='utf-8')
            for tag in re.findall(r'<script\b[^>]*>', text):
                if 'src=' not in tag and 'type="application/json"' not in tag:
                    found.append(f'{path.name}: {tag}')
            found += [f'{path.name}: {m}' for m in re.findall(r'\son[a-z]+\s*=', text, re.I)]
            found += [f'{path.name}: javascript:' for _ in re.findall(r'javascript:', text, re.I)]
        for path in sorted((STATIC / 'js').rglob('*.js')):
            text = path.read_text(encoding='utf-8')
            found += [f'{path.name}: {m}' for m in re.findall(
                r'\son[a-z]+=|["\'`]javascript:|\beval\(|\bnew Function\(|\bset(?:Timeout|Interval)\(\s*["\'`]', text, re.I)]
        assert found == []

    def test_confirmations_without_inline_javascript(self, app, client):
        make_query(name=NAME)
        db.session.add(DatabaseConnection(name=NAME, db_type='sqlite', database=':memory:'))
        db.session.add(NotificationChannel(name=NAME, channel_type='webhook'))
        db.session.commit()

        pages = {
            '/queries': f'data-confirm="Delete query {NAME_ESCAPED}? This cannot be undone."',
            '/connections': f'data-confirm="Delete connection {NAME_ESCAPED}?"',
            '/channels': f'data-confirm="Delete channel {NAME_ESCAPED}?"',
        }
        for url, attribute in pages.items():
            html = client.get(url).get_data(as_text=True)
            assert attribute in html, url
            assert 'return confirm(' not in html, url
            assert '<script>window.x=1</script>' not in html, url

    def test_app_js_asks_confirmation_for_data_confirm(self):
        js = (STATIC / 'js' / 'app.js').read_text(encoding='utf-8')
        assert "dataset.confirm" in js and "addEventListener('submit'" in js

    @staticmethod
    def in_node(expression):
        """What an expression gives with the functions of app.js."""
        node = shutil.which('node')
        if not node:
            pytest.skip('Node.js not installed')
        js = (STATIC / 'js' / 'app.js').read_text(encoding='utf-8')
        functions = re.findall(r'^(?:function \w+\([^\n]*\) \{.*?^\}|const ICONS = \{.*?^\};)', js, re.S | re.M)
        script = '\n'.join([*functions, f'process.stdout.write({expression});'])
        out = subprocess.run([node, '-e', script], capture_output=True, text=True, timeout=60)
        assert out.returncode == 0, out.stderr
        return out.stdout

    def test_escape_html_also_escapes_quotes(self):
        # The page scripts put values inside attributes too: value="..." of a routing condition
        assert self.in_node("escapeHtml(`<a title=\"x\">Tom's & co</a>`)") \
            == '&lt;a title=&quot;x&quot;&gt;Tom&#39;s &amp; co&lt;/a&gt;'

    def test_every_notice_of_the_scripts_is_escaped(self):
        """What a server answers, as to the test of a channel, is text: the scripts write it with notice() alone."""
        html = self.in_node("notice('danger', '<img src=x>', '<b>Error</b>')")
        assert '&lt;img src=x&gt;' in html and '&lt;b&gt;Error&lt;/b&gt;' in html
        assert '<img' not in html and '<b>' not in html
        scripts = ''.join(path.read_text(encoding='utf-8') for path in (STATIC / 'js').rglob('*.js'))
        assert scripts.count('class="alert alert-') == 1 and scripts.count('notice(') > 10


class TestTestQuery:

    @pytest.fixture
    def connection(self, app, tmp_path):
        import sqlite3
        path = tmp_path / 'source.db'
        # The with of sqlite3 commits but does not close: closing() does
        with closing(sqlite3.connect(path)) as c, c:
            c.execute('CREATE TABLE orders (id INTEGER)')
        conn = DatabaseConnection(name='Source', db_type='sqlite', database=str(path))
        db.session.add(conn)
        db.session.commit()
        return conn, path

    def tables(self, path):
        import sqlite3
        with closing(sqlite3.connect(path)) as c:
            return [r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")]

    def test_write_statement_refused_where_the_connection_does_not_allow_it(self, app, client, connection):
        conn, path = connection
        result = client.post(f'/api/connections/{conn.id}/test-query',
                             json={'sql': 'DROP TABLE orders', 'confirm_write': True}).get_json()
        assert result['valid'] is False and 'contains DROP' in result['error'] and 'does not allow it' in result['error']
        assert self.tables(path) == ['orders']

    def test_where_allowed_the_test_asks_first(self, app, client, connection):
        conn, path = connection
        conn.allow_writes = True
        db.session.commit()
        url = f'/api/connections/{conn.id}/test-query'
        asked = client.post(url, json={'sql': 'DROP TABLE orders'}).get_json()
        assert asked['valid'] is False and asked['confirm'] == 'DROP' and self.tables(path) == ['orders']
        client.post(url, json={'sql': 'DROP TABLE orders', 'confirm_write': True})
        assert self.tables(path) == []

    def test_where_allowed_what_the_statement_changes_is_saved(self, app, client, connection):
        import sqlite3
        conn, path = connection
        conn.allow_writes = True
        db.session.commit()
        test = job_result(client, client.post(f'/api/connections/{conn.id}/test-query',
                                              json={'sql': 'INSERT INTO orders VALUES (7) RETURNING id',
                                                    'confirm_write': True}))
        assert test['valid'] is True and test['sample_rows'] == [{'id': 7}]
        query = MonitoredQuery(name='Archive', sql_query='INSERT INTO orders VALUES (8)', key_fields='ID',
                               db_connection_id=conn.id)
        db.session.add(query)
        db.session.commit()
        assert job_result(client, client.post(f'/api/queries/{query.id}/run'))['status'] == 'success'
        with closing(sqlite3.connect(path)) as c:
            assert c.execute('SELECT id FROM orders ORDER BY id').fetchall() == [(7,), (8,)]

    def test_a_saved_query_runs_only_where_allowed(self, app, client, connection):
        # Saved when the connection allowed it, or before the check read the whole statement
        conn, path = connection
        query = MonitoredQuery(name='Cleanup', sql_query='DROP TABLE orders', key_fields='ID',
                               db_connection_id=conn.id)
        db.session.add(query)
        db.session.commit()
        run = job_result(client, client.post(f'/api/queries/{query.id}/run'))
        assert run['status'] == 'error' and 'does not allow it' in run['error_message']
        test = job_result(client, client.post(f'/api/queries/{query.id}/test'))
        assert test['success'] is False and 'does not allow it' in test['message']
        assert self.tables(path) == ['orders']

    def test_select_still_works(self, app, client, connection):
        conn, _ = connection
        result = job_result(client, client.post(f'/api/connections/{conn.id}/test-query',
                                                json={'sql': 'SELECT * FROM orders'}))
        assert result['valid'] is True

    def test_what_every_database_reads_alike(self):
        reads = ['select 1', '  WITH x AS (SELECT 1) SELECT * FROM x', "SELECT 'DELETE' AS a, \"UPDATE\" FROM t",
                 "SELECT REPLACE(name, 'a', 'b'), last_update FROM t", 'SELECT 1; -- DROP TABLE t',
                 "SELECT '--', 1 FROM t", 'SELECT 1;', '(SELECT 1) UNION (SELECT 2)', "SELECT 'it''s' FROM t",
                 "SELECT 'x''' AS q", 'SELECT 1 /**/ AS a', 'SELECT 1 /*/**/*/ AS a',
                 'SELECT 1 AS a -- note\r\nFROM t', 'SELECT 1 -- note\r']
        writes = {'/* note */ -- line\n delete from orders': 'DELETE', 'EXEC proc': 'EXEC', 'CALL proc()': 'CALL',
                  'WITH gone AS (DELETE FROM t RETURNING *) SELECT * FROM gone': 'DELETE',
                  'SELECT 1; DROP TABLE orders': 'DROP', 'SELECT * INTO copy FROM orders': 'INTO',
                  "SELECT '--', 1; DELETE FROM t": 'DELETE', 'REPLACE INTO t VALUES (1)': 'REPLACE',
                  'SELECT * FROM t FOR UPDATE': 'UPDATE', '{CALL LIB.PROC()}': 'CALL',
                  'SELECT * /* c */INTO copy FROM orders': 'INTO',
                  # In doubt it refuses: what is left open could end where the database sees it end
                  "SELECT 'open": 'an unclosed string', 'SELECT /* open': 'an unclosed comment',
                  # SQL Server and PostgreSQL end a line at a carriage return too: there DELETE and COMMIT ran
                  'SELECT 1 --\rDELETE FROM t COMMIT': 'a comment with a line break other than a newline',
                  'SELECT 1 -- a\x85DELETE FROM t\n': 'a comment with a line break other than a newline'}
        for db_type in ALL_DRIVERS:
            assert [write_keyword(sql, db_type) for sql in reads] == [None] * len(reads), db_type
            assert {sql: write_keyword(sql, db_type) for sql in writes} == writes, db_type
            # MySQL reads "..." as a string
            unclosed = 'an unclosed string' if db_type == 'mysql' else 'an unclosed name'
            assert write_keyword('SELECT "open', db_type) == unclosed, db_type

    def test_every_driver_declares_its_reading(self):
        assert all(isinstance(driver.reading, Reading) for driver in ALL_DRIVERS.values())
        # Without a known database, as any of them could read it
        assert write_keyword("SELECT 1 /* /* */ ' */; DELETE FROM t; --'", 'sqlite') is None
        assert write_keyword("SELECT 1 /* /* */ ' */; DELETE FROM t; --'") == 'DELETE'
        assert write_keyword('SELECT 1') is None
        # Some databases end the text at a NUL, MySQL ends a comment there: in doubt, refused
        assert write_keyword('SELECT 1 -- a\x00; DELETE FROM t', 'sqlserver') == 'a NUL character'

    def test_mysql(self):
        """# and -- followed by a space open comments, \\ escapes, "..." is a string, /*! */ holds code."""
        reads = ['SELECT /*! STRAIGHT_JOIN */ a FROM t', "SELECT '/*! DROP TABLE t */' AS a", '# orders late\nSELECT 1',
                 '#one\n  # two\nSELECT 1', "SELECT 'Don\\'t delete' AS note", 'SELECT 1 # delete', 'VALUES ROW(1)',
                 'TABLE t', 'SELECT `a;b` FROM t', 'SELECT "it\\"s" FROM t', 'SELECT 1 --\x01 DELETE FROM t',
                 'SELECT 1 --', 'SELECT 1 --\x7f DELETE FROM t',
                 # Code the server runs only if its version fits, with its strings closed: read as code
                 "SELECT /*!50000 'x' */ 1 AS a", 'SELECT \\N AS a']
        writes = {'/*!50000 DROP TABLE orders */': 'DROP', 'SELECT 1; /*M!100100 DELETE FROM t */': 'DELETE',
                  '/*!!! note */ DROP TABLE orders': 'NOTE', '# note\nDROP TABLE orders': 'DROP',
                  '# note\nSET GLOBAL read_only = 0': 'SET', "SELECT 'x\\'' , 1 INTO OUTFILE '/tmp/x' -- '": 'INTO',
                  "SELECT 1--1, 1 INTO OUTFILE '/tmp/x'": 'INTO',
                  'SELECT "x\\"" , 1 INTO OUTFILE \'/tmp/x\' -- "': 'INTO', 'SELECT 1; `proc`': '`PROC`',
                  # A space past ASCII does not make -- a comment: MySQL reads 1 - -x, and writes the file
                  "SELECT 1 --\u00a0x, 2 INTO OUTFILE '/tmp/x'\nFROM (SELECT 3 AS `\u00a0x`) t": 'INTO',
                  # /*! */ and /*M! */ run on the server only if its version fits, and the check cannot know it: an
                  # apostrophe inside, that the server ignores where the version does not fit, leaves it unclosed
                  "/*!99999 ' */ DROP TABLE t -- '": 'an unclosed string',
                  "/*M! ' */ DROP TABLE t -- '": 'an unclosed string',
                  "SELECT 1 /*!99999 ' */ INTO OUTFILE '/tmp/x' -- '": 'an unclosed string',
                  # A comment inside ends elsewhere for the server: # and -- at the end of the line, past the */,
                  # where the version fits; a /* */, also in a string ('/*') or sharing its * with */ (/*/), past
                  # the first */ where it does not
                  "/*!50000 # */ '\n DROP TABLE t */ -- '": 'a comment inside /*! */',
                  "SELECT 1 /*!50000 -- */ '\n INTO OUTFILE '/tmp/x' */ -- '": 'a comment inside /*! */',
                  "SELECT 1 /*!50000 /*/ ' */ INTO OUTFILE '/tmp/x' */ -- '": 'a comment inside /*! */',
                  "SELECT 1 /*!99999 '/*' */ ' */ INTO OUTFILE '/tmp/x' -- '": 'a comment inside /*! */',
                  'SELECT 1 /*!50000 1': 'an unclosed comment',
                  # Code the server runs if the version fits is still read: a write in it is refused
                  '/*!50000 TRUNCATE TABLE t */': 'TRUNCATE',
                  # A write word glued to a number is a word of its own: .1 and INTO, 1e0 and INTO, \\N (NULL) and INTO
                  "SELECT .1INTO OUTFILE '/tmp/x'": 'INTO', "SELECT 1e0INTO OUTFILE '/tmp/x'": 'INTO',
                  "SELECT 1.5INTO OUTFILE '/tmp/x'": 'INTO', "SELECT \\NINTO OUTFILE '/tmp/x'": 'INTO'}
        assert [write_keyword(sql, 'mysql') for sql in reads] == [None] * len(reads)
        assert {sql: write_keyword(sql, 'mysql') for sql in writes} == writes

    def test_mysql_reads_as_the_session_does(self):
        """sql_mode of the session: ANSI_QUOTES makes "..." a name, NO_BACKSLASH_ESCAPES the backslash a character."""
        from errorengine.sources.db_drivers.mysql import MySQLDriver
        connection = MagicMock()
        connection.cursor.return_value.fetchone.return_value = ('ANSI_QUOTES,NO_BACKSLASH_ESCAPES',)
        sql = "SELECT 'a\\' ; DELETE FROM t; -- '"
        assert write_keyword(sql, 'mysql') is None
        with pytest.raises(ValueError, match='contains DELETE, which can change data with the settings of this'):
            MySQLDriver().run(connection, sql)
        reading = MySQLDriver().session_reading(connection)
        assert (reading.double_quotes, reading.backslash) == ('name', False)
        assert reading.write_keyword('SELECT 1; "proc"') == '"PROC"'

    def test_postgres_reads_as_the_session_does(self):
        """standard_conforming_strings off: the backslash escapes in '...' too, and what follows \\'' is code."""
        from errorengine.sources.db_drivers.postgres import PostgresDriver
        connection = MagicMock()
        connection.info.parameter_status.return_value = 'off'
        sql = "SELECT '\\''; COMMIT; DELETE FROM t; --'"
        assert write_keyword(sql, 'postgres') is None
        with pytest.raises(ValueError, match='contains COMMIT, which can change data with the settings of this'):
            PostgresDriver().run(connection, sql)
        connection.info.parameter_status.assert_called_with('standard_conforming_strings')
        connection.info.parameter_status.return_value = 'on'
        assert PostgresDriver().session_reading(connection).backslash is False

    def test_sql_server(self):
        """The ; between statements is optional: the words that do not read count wherever they are."""
        reads = ['SET NOCOUNT ON; SELECT 1', 'set nocount on\nselect 1', 'SET NOCOUNT ON',
                 'SET TRANSACTION ISOLATION LEVEL READ UNCOMMITTED\nSELECT 1',
                 'SET TRANSACTION ISOLATION LEVEL SNAPSHOT SET NOCOUNT OFF; WITH x AS (SELECT 1) SELECT * FROM x',
                 'SET DATEFORMAT dmy; SELECT 1', 'set dateformat ymd select 1',
                 'DECLARE @since date = GETDATE(); SELECT * FROM t WHERE d > @since',
                 'DECLARE @since date = GETDATE()\nSELECT * FROM t WHERE d > @since',
                 'SELECT [DELETE], "UPDATE" FROM [t]; WITH "x" AS (SELECT 1) SELECT 1', 'SELECT [a]]b] FROM t']
        writes = {'SET NOCOUNT ON DELETE FROM t': 'DELETE', 'SET NOCOUNT ON; UPDATE t SET a = 1': 'UPDATE',
                  'SET ROWCOUNT 10; SELECT 1': 'SET', 'SET NOCOUNT ONE; SELECT 1': 'SET',
                  'SET @since = 1; SELECT 1': 'SET',
                  'DECLARE @n int DELETE FROM t': 'DELETE', 'SET DATEFORMAT xyz; SELECT 1': 'SET',
                  '[dbo].[CleanUp]': '[DBO]', 'SET NOCOUNT ON; "Clean Up"': '"CLEAN UP"',
                  'SELECT 1 COMMIT': 'COMMIT', 'BEGIN TRAN SELECT 1': 'BEGIN', 'SELECT 1 KILL 52': 'KILL',
                  # A word glued to a number is a word of its own: 1 and KILL
                  'SELECT 1KILL 52': 'KILL',
                  # ]] is a ] inside the name; comments nest
                  "SELECT 1 AS [a]]'] DELETE FROM t COMMIT --'": 'COMMIT',
                  "SELECT 1 /* /* */ ' */ DELETE FROM t --'": 'DELETE'}
        assert [write_keyword(sql, 'sqlserver') for sql in reads] == [None] * len(reads)
        assert {sql: write_keyword(sql, 'sqlserver') for sql in writes} == writes
        # ſ is a letter of a name, not an S: SQL Server would run the procedure ſelect
        assert write_keyword('\u017felect', 'sqlserver') is not None
        for word in ('BEGIN', 'COMMIT', 'ROLLBACK', 'SAVE', 'KILL', 'SHUTDOWN', 'BACKUP', 'RESTORE', 'DBCC',
                     'RECONFIGURE'):
            assert write_keyword(f'SELECT 1 {word} x', 'sqlserver') == word

    def test_oracle_sqlite_and_db2(self):
        assert write_keyword("SELECT q'[don't delete]' AS note FROM dual", 'oracle') is None
        assert write_keyword("SELECT nq'{it's}' FROM dual", 'oracle') is None
        assert write_keyword("SELECT q'!x!' FROM dual; DELETE FROM t", 'oracle') == 'DELETE'
        assert write_keyword("SELECT q'[]' AS e FROM dual", 'oracle') is None
        assert write_keyword("SELECT ']',q'[x]' FROM dual", 'oracle') is None
        assert write_keyword("SELECT q'[a]'INTO x FROM dual", 'oracle') == 'INTO'
        assert write_keyword("SELECT q'", 'oracle') == 'an unclosed string'
        assert write_keyword("SELECT xq'[' FROM t; DELETE FROM t --]'", 'oracle') == 'DELETE'
        assert write_keyword('VALUES 1', 'oracle') == 'VALUES'
        assert write_keyword('SELECT [a] FROM t; VALUES (1)', 'sqlite') is None
        # SQLite reads [...] as a name, where ' is a letter
        assert write_keyword("SELECT [it's] FROM t; DELETE FROM t --'", 'sqlite') == 'DELETE'
        assert write_keyword('SELECT [DELETE] FROM [t]', 'sqlite') is None
        assert write_keyword('SELECT `a;b` FROM t', 'sqlite') is None
        assert write_keyword('SELECT [a]]; DELETE FROM t; --]', 'sqlite') == 'DELETE'
        assert write_keyword('SELECT 1 AS [] FROM t', 'sqlite') is None
        assert write_keyword('SELECT [a]INTO b', 'sqlite') == 'INTO'
        for db_type in ('as400', 'ibmi'):
            assert write_keyword('DECLARE GLOBAL TEMPORARY TABLE t (a INT)', db_type) == 'DECLARE'
            # Db2 nests comments: what follows the outer one runs
            assert write_keyword("SELECT 1 /* /* */ ' */; DELETE FROM t; --'", db_type) == 'DELETE'
            assert write_keyword('VALUES 1', db_type) is None
            # A function with effects called from a SELECT gets through: only a user that can only read stops it
            assert write_keyword("SELECT QSYS2.QCMDEXC('DLTF X') FROM SYSIBM.SYSDUMMY1", db_type) is None

    def test_postgres_text_between_dollars(self):
        """PostgreSQL quotes text between $$: what they hold is text, what follows them is code."""
        postgres = {"SELECT $$'$$; DELETE FROM t; COMMIT; --'": 'DELETE',
                    "SELECT $$'$$; COMMIT; DELETE FROM t; --'": 'COMMIT',
                    "SELECT $a$ ' $a$; DELETE FROM t; --'": 'DELETE',
                    # After a letter, of any alphabet, $$ is part of a name
                    "SELECT 1 AS x$$; DELETE FROM t; --'$$": 'DELETE',
                    "SELECT 1 AS \u20ac$$; DELETE FROM t; --'$$": 'DELETE',
                    "SELECT 1 AS _$$; DELETE FROM t; --'$$": 'DELETE',
                    "SELECT '$$'; DELETE FROM t": 'DELETE',
                    # Any character past ASCII in the tag, as a letter: $×$ quotes as $a$ does
                    "SELECT $\u00d7$ ' $\u00d7$; DELETE FROM t; --'": 'DELETE',
                    "SELECT $\u0663\u00d7$ ' $\u0663\u00d7$; DELETE FROM t; --'": 'DELETE',
                    'SELECT $$DELETE$$ AS label, $x$ -- $x$ AS b FROM t': None, "SELECT $$it's$$ AS a": None,
                    # Comments nest: what follows the outer one runs
                    "SELECT 1 /* /* */ ' */; DELETE FROM t; --'": 'DELETE', 'VALUES (1)': None, 'TABLE t': None}
        assert {sql: write_keyword(sql, 'postgres') for sql in postgres} == postgres
        # Elsewhere $$ quotes nothing: in SQL Server $x$ is an amount and a name, and what is between them runs
        assert write_keyword('SELECT $x$; DELETE FROM t; SELECT $x$', 'sqlserver') == 'DELETE'

    def test_postgres_escape_text(self):
        """In E'...' of PostgreSQL \\' is a quote inside the text: what follows the closing quote is code."""
        postgres = {"SELECT E'\\''; COMMIT; DELETE FROM orders; --'": 'COMMIT',
                    "SELECT e'\\\\'; DELETE FROM t": 'DELETE',
                    "SELECT E'it''s \\' DELETE' AS a": None,
                    # After a letter the E is part of a name, and the text that follows is plain: \ is a character
                    "SELECT nameE'\\'; DELETE FROM t; --'": 'DELETE'}
        assert {sql: write_keyword(sql, 'postgres') for sql in postgres} == postgres
        # In SQL Server E'\' is a name and a plain text, and what follows runs
        assert write_keyword("SELECT E'\\'; DELETE FROM t; --'", 'sqlserver') == 'DELETE'

    def test_the_connection_gives_the_check_its_type(self, app, client):
        """The test of a query on PostgreSQL refuses, or asks, before running it."""
        conn = DatabaseConnection(name='Orders', db_type='postgres', host='db.local', database='orders', username='u')
        db.session.add(conn)
        db.session.commit()
        url, sql = f'/api/connections/{conn.id}/test-query', "SELECT $$'$$; DELETE FROM orders; COMMIT; --'"
        refused = client.post(url, json={'sql': sql, 'confirm_write': True}).get_json()
        assert refused['valid'] is False and 'contains DELETE' in refused['error']
        conn.allow_writes = True
        db.session.commit()
        assert client.post(url, json={'sql': sql}).get_json()['confirm'] == 'DELETE'

    def test_the_button_asks_when_the_server_says_so(self):
        js = (STATIC / 'js' / 'app.js').read_text(encoding='utf-8')
        test = js[js.index('async function testSqlQuery'):]
        test = test[:test.index('\n}\n')]
        # One check, on the server: the page no longer guesses from the first word
        assert 'result.confirm' in test and 'confirm_write: true' in test and 'sqlSafety.check' not in test
        assert 'dangerousKeywords' not in (TEMPLATES / 'query_form.html').read_text(encoding='utf-8')


class TestSecrets:

    def test_redact(self):
        assert redact_secrets('for url: https://api.x.com/v1/items?apikey=TOPSECRET&page=2') == \
            'for url: https://api.x.com/v1/items?apikey=***&page=***'
        assert 'pa55' not in redact_secrets('https://user:pa55@host.x.com/a')
        assert redact_secrets('with url: /bot123456:AAE-xyz_abcdefghijklmnop/sendMessage') == \
            'with url: /bot***/sendMessage'
        assert 'sig=***' in redact_secrets('https://prod.logic.azure.com/workflows/0123456789abcdef0123456789abcdef/x?sig=Abc')
        assert redact_secrets('no such table: shipments') == 'no such table: shipments'

    def test_redact_a_password_with_at_signs(self):
        # The host is after the last @: what comes before is all user and password
        assert redact_secrets('https://admin:p@ss@w0rd@db.example.com/x') == 'https://***@db.example.com/x'

    def test_long_path_segments_count_as_tokens_from_24_characters(self):
        token = 'a1' * 12
        assert redact_secrets(f'https://hooks.example.com/in/{token}/x') == 'https://hooks.example.com/in/***/x'
        assert redact_secrets(f'https://hooks.example.com/in/{token[:23]}/x') == \
            f'https://hooks.example.com/in/{token[:23]}/x'

    def test_http_source_failure_does_not_spread_the_key(self, app):
        app.config['MONITOR_FAILURE_THRESHOLD'] = 1
        query = make_query(source_type='http', email_recipients='ops@x.it')
        query.set_source_config({'url': 'https://api.example.com/items?apikey=TOPSECRET-123'})
        db.session.commit()
        response = edges.answer(status=401, url='https://api.example.com/items?apikey=TOPSECRET-123')
        from errorengine.monitor_service import monitor_service
        with edges.http_request(return_value=response), \
             edges.system_emails(return_value={'success': True}) as alert:
            monitor_service.check_query(query, force=True)
        log = QueryLog.query.filter_by(query_id=query.id).first()
        assert '401' in log.error_message and 'TOPSECRET' not in log.error_message
        assert 'TOPSECRET' not in (query.last_failure_message or '')
        assert alert.called and 'TOPSECRET' not in json.dumps(alert.call_args.args, default=str)

    def test_telegram_error_does_not_show_the_token(self, app):
        from errorengine.notifications.channels import CHANNEL_TYPES
        from errorengine.notifications.channels.base import Message
        error = requests.ConnectionError("HTTPSConnectionPool(host='api.telegram.org', port=443): "
                                         "Max retries exceeded with url: /bot123456:SECRETtokenSECRETtoken123/sendMessage")
        with edges.http_post(side_effect=error):
            result = CHANNEL_TYPES['telegram']().send({'bot_token': '123456:SECRETtokenSECRETtoken123', 'chat_id': '4'},
                                                      Message(MonitoredQuery(name='Q'), 'monitor_failed', title='hi'))
        assert result.success is False and 'SECRET' not in result.message

    @pytest.mark.parametrize('path, secret', [('/hooks/catch/1234567/abcde12/', 'abcde12'),
                                              ('/api/webhook/allarme_unità', 'allarme')])
    def test_a_channel_error_does_not_show_its_address(self, app, monkeypatch, caplog, path, secret):
        """Not even where it does not look like a token (Zapier, Home Assistant), as saved or as sent."""
        from errorengine.notifications.notification_service import notification_service
        monkeypatch.setenv('NO_PROXY', '127.0.0.1')
        with closing(socket.socket()) as closed:
            closed.bind(('127.0.0.1', 0))
            url = f'http://127.0.0.1:{closed.getsockname()[1]}{path}'
        channel = NotificationChannel(name='Hook', channel_type='webhook', is_active=True)
        channel.set_config({'url': url})
        db.session.add(channel)
        db.session.commit()
        query = make_query(channels=[channel])
        with edges.http_request(return_value=edges.answer(status=301, Location=url.replace('http:', 'https:'))):
            redirect = notification_service.send_to_channel(channel, query, [{'ID': 1}]).message
        no_answer = notification_service.test_channel(channel).message
        notification_service.send_system_message(query, 'query_failing', 'Failing', ['x'])
        assert 'https://127.0.0.1' in redirect and '127.0.0.1' in no_answer and '/***' in no_answer
        assert not [text for text in (redirect, no_answer, channel.last_error, caplog.text) if secret in text]

    def test_a_known_secret_is_hidden_word_by_word(self):
        """An error can write the blanks of a header its own way."""
        assert redact_secrets("Invalid header value 'Token\\nabc-1234'", ['Token abc-1234']) == \
            "Invalid header value '***\\n***'"
        assert redact_secrets('to be or not', ['to be 1234']) == 'to be or not'   # too short to hold a secret

    def test_the_address_of_a_request_is_not_in_the_log_at_any_level(self, app, caplog):
        """At DEBUG urllib3 writes its path, which in the addresses of many webhooks is the secret."""
        caplog.set_level(logging.DEBUG)
        assert not logging.getLogger('urllib3.connectionpool').isEnabledFor(logging.DEBUG)

    def test_a_write_that_fails_does_not_say_the_values(self, app):
        """They are the rows of the sources, and the log goes to who helps."""
        with pytest.raises(OperationalError, match='INSERT INTO nowhere') as failed:
            db.session.execute(db.text('INSERT INTO nowhere VALUES (:value)'), {'value': 'Mario Rossi'})
        assert 'Mario Rossi' not in str(failed.value)

    def test_log_lines_hidden(self):
        stream = io.StringIO()
        handler = logging.StreamHandler(stream)
        handler.addFilter(RedactSecretsFilter())
        logger = logging.getLogger('test_redaction')
        logger.addHandler(handler)
        try:
            logger.error('failed: %s', 'https://h.x.com/a?token=TOPSECRET')
            try:
                raise RuntimeError('for url: https://h.x.com/b?key=TOPSECRET2')
            except RuntimeError:
                logger.exception('boom')
        finally:
            logger.removeHandler(handler)
        assert 'TOPSECRET' not in stream.getvalue() and 'token=***' in stream.getvalue()


class TestApiScheduler:

    @pytest.mark.parametrize('config_class', [Config, DevelopmentConfig, ProductionConfig])
    def test_off_in_every_configuration(self, config_class):
        assert config_class.SCHEDULER_API_ENABLED is False

    def test_no_scheduler_routes_registered(self):
        flask_app = Flask(__name__)
        flask_app.config.from_object(Config())
        APScheduler().init_app(flask_app)   # without start(): no threads
        assert not [r.rule for r in flask_app.url_map.iter_rules() if r.rule.startswith('/scheduler')]


class TestHeaders:
    """What the responses tell the browser."""

    def test_what_every_response_tells_the_browser(self, app, client):
        assert 'Secure' not in client.get('/').headers['Set-Cookie']
        for url in ('/', '/api/queries', '/static/css/app.css'):
            with client.get(url) as response:
                assert response.status_code == 200, url
                assert (response.headers['X-Content-Type-Options'], response.headers['X-Frame-Options'],
                        response.headers['Content-Security-Policy'], response.headers['Referrer-Policy']) == \
                    ('nosniff', 'DENY', CONTENT_SECURITY_POLICY, 'same-origin'), url
                assert 'Strict-Transport-Security' not in response.headers

    def test_every_page_has_the_policy(self, app, client):
        """
        Every page the app answers to a GET, with a query, a connection and a channel where it takes one, the sheet
        of the colors of the channels and a page that does not exist: the policy of app.py, which allows only the
        files of the app, with no script or style written in a page.
        """
        connection = DatabaseConnection(name='Local', db_type='sqlite', database=':memory:')
        db.session.add(connection)
        db.session.commit()
        ids = {'query_id': make_query('Orders').id, 'conn_id': connection.id, 'channel_id': make_channel('Ops').id}
        pages = [rule for rule in app.url_map.iter_rules()
                 if 'GET' in rule.methods and rule.endpoint != 'static' and not rule.rule.startswith('/api')]
        with app.test_request_context():
            from flask import url_for
            urls = [url_for(rule.endpoint, **{name: ids[name] for name in rule.arguments}) for rule in pages]
        assert len(urls) > 15 and '/channel-types.css' in urls
        for url in urls + ['/no-such-page']:
            with client.get(url) as response:
                assert response.status_code == (404 if url == '/no-such-page' else 200), url
                assert response.headers['Content-Security-Policy'] == CONTENT_SECURITY_POLICY, url
        assert CONTENT_SECURITY_POLICY == ("default-src 'self'; script-src 'self'; object-src 'none'; "
                                           "base-uri 'none'; form-action 'self'; frame-ancestors 'none'")

    def test_with_https_the_cookie_travels_only_over_https_and_hsts_is_left_to_the_proxy(self):
        """ERRORENGINE_HTTPS read from the environment, as at startup. HSTS would cover every port of the host
        name, and only the proxy knows what else runs there."""
        check = ("from errorengine.app import create_app\n"
                 "page = create_app('testing').test_client().get('/login')\n"
                 "print('Secure' in page.headers['Set-Cookie'], 'Strict-Transport-Security' in page.headers,\n"
                 "      'id=\"httpsOnly\"' in page.get_data(as_text=True))")
        env = {name: os.environ[name] for name in ('PATH', 'SYSTEMROOT') if name in os.environ}
        answers = []
        for value in ('true', ''):
            run = subprocess.run([sys.executable, '-c', check], cwd=ROOT, env=dict(env, ERRORENGINE_HTTPS=value),
                                 capture_output=True, text=True, timeout=120)
            answers.append(run.stdout.split()[-3:] or run.stderr[-500:])
        # Secure cookie, HSTS, the warning of the sign-in page for http:// addresses
        assert answers == [['True', 'False', 'True'], ['False', 'False', 'False']]

    def test_scripts_and_styles_keep_their_type_whatever_the_windows_registry_says(self):
        import mimetypes
        from errorengine.app import create_app
        # What some Windows registries say, and Python reads it from there
        mimetypes.add_type('text/plain', '.js')
        mimetypes.add_type('text/plain', '.css')
        app = create_app('testing')
        client = app.test_client()
        with client.get('/static/js/app.js') as js, client.get('/static/css/app.css') as css:
            assert (js.mimetype, css.mimetype) == ('text/javascript', 'text/css')
        with app.app_context():
            db.engine.dispose()


class TestStartup:

    @pytest.mark.parametrize('script', ['start.bat', 'start.sh'])
    def test_scripts_start_serve_py(self, script):
        lines = [line.strip() for line in (ROOT / script).read_text(encoding='utf-8').splitlines()]
        assert len([line for line in lines if re.search(r'python(\.exe)? serve\.py --ask-password (%\*|"\$@")$', line)]) == 1
        # Nor the development server in another way
        assert not [line for line in lines if 'flask' in line.lower() or 'errorengine.app' in line]

    def test_a_time_zone_that_does_not_exist_is_named_at_startup(self, caplog, monkeypatch):
        from errorengine import config
        from errorengine.app import create_app
        with caplog.at_level(logging.WARNING, logger='errorengine.app'):
            app = create_app('testing')
        with app.app_context():
            db.engine.dispose()
        assert 'is not a time zone' not in caplog.text
        monkeypatch.setattr(config.TestingConfig, 'TIMEZONE', 'Europe/Rom')
        with caplog.at_level(logging.WARNING, logger='errorengine.app'):
            app = create_app('testing')
        with app.app_context():
            assert get_configured_timezone().key == 'UTC'
            db.engine.dispose()
        assert "TIMEZONE='Europe/Rom' is not a time zone" in caplog.text

    def test_the_session_key_is_new_at_every_start(self):
        """Not read from .env: a SECRET_KEY there changes nothing."""
        def key():
            return subprocess.run([sys.executable, '-c', 'from errorengine.config import Config as c; print(c.SECRET_KEY)'],
                                  cwd=ROOT, env=dict(os.environ, SECRET_KEY='k' * 64), capture_output=True,
                                  text=True, check=True).stdout.strip()
        first, second = key(), key()
        assert first != second and len(first) == len(second) == 64
        assert 'k' * 64 not in (first, second)

    def test_a_setting_with_a_wrong_value_is_named(self, monkeypatch, caplog):
        from errorengine.config import flag, whole_number
        for value, expected in (('', 4), (' 12 ', 12), ('0', 0)):
            monkeypatch.setenv('ERRORENGINE_THREADS', value)
            assert whole_number('ERRORENGINE_THREADS', 4) == expected
        for value, between in (('abc', None), ('2.5', None), ('0', (1, 65535)), ('65536', (1, 65535))):
            monkeypatch.setenv('ERRORENGINE_PORT', value)
            caplog.clear()
            with pytest.raises(SystemExit) as stop:
                whole_number('ERRORENGINE_PORT', 5000, between)
            assert stop.value.code == 1
            assert f'ERRORENGINE_PORT={value} in .env is not a whole number' in caplog.text
        # A wait of 0 seconds fails every call, a session of 0 hours ends at once
        for name, value in (('HTTP_TIMEOUT_SECONDS', '0'), ('ERRORENGINE_SESSION_HOURS', '0'),
                            ('DB_QUERY_TIMEOUT_SECONDS', '-1'), ('LOG_RETENTION_DAYS', '-5')):
            result = subprocess.run([sys.executable, '-c', 'import errorengine.config'], cwd=ROOT, capture_output=True,
                                    text=True, env=dict(os.environ, **{name: value}))
            assert result.returncode == 1 and f'{name}={value} in .env is not a whole number from' in result.stderr
        for value, expected in (('', False), ('false', False), (' TRUE ', True)):
            monkeypatch.setenv('ERRORENGINE_HTTPS', value)
            assert flag('ERRORENGINE_HTTPS') is expected
        monkeypatch.setenv('ERRORENGINE_HTTPS', 'yes')
        with pytest.raises(SystemExit):
            flag('ERRORENGINE_HTTPS')
        assert 'ERRORENGINE_HTTPS=yes in .env is not true or false' in caplog.text

    def test_the_limits_of_a_setting_are_allowed(self, monkeypatch):
        from errorengine.config import whole_number
        for value in ('1', '65535'):
            monkeypatch.setenv('ERRORENGINE_PORT', value)
            assert whole_number('ERRORENGINE_PORT', 5000, (1, 65535)) == int(value)
        # 0 turns the alert for failing queries off
        monkeypatch.setenv('MONITOR_FAILURE_THRESHOLD', '0')
        assert whole_number('MONITOR_FAILURE_THRESHOLD', 3, (0, 1000)) == 0

    def test_attempts_and_threads_are_at_least_one(self):
        # 0, or less, works as 1 and does not stop ErrorEngine
        code = 'from errorengine.config import Config as c; print(c.NOTIFY_ATTEMPTS, c.SCHEDULER_MAX_WORKERS)'
        result = subprocess.run([sys.executable, '-c', code], cwd=ROOT, capture_output=True, text=True,
                                env=dict(os.environ, NOTIFY_ATTEMPTS='0', SCHEDULER_MAX_WORKERS='-3'))
        assert result.stdout.split() == ['1', '1'], result.stderr

    def test_listening_beyond_this_computer_is_told_apart(self):
        # Without HTTPS, serve.py warns for the first four: the password would cross the network in clear
        from errorengine.utils import reached_from_other_computers
        hosts = ('0.0.0.0', '::', '192.168.1.10', 'erp-monitor', '127.0.0.1', '::1', 'localhost', ' 127.0.0.2 ')
        assert [reached_from_other_computers(host) for host in hosts] == [True] * 4 + [False] * 4

    @pytest.mark.skipif(sys.platform == 'win32', reason='SIGTERM: Windows ends a process without a signal')
    def test_the_server_takes_its_port_before_the_scheduler_and_stops_in_order(self, tmp_path):
        project, port, env = project_copy(tmp_path)
        serve = [sys.executable, str(project / 'serve.py')]

        def refused(**settings):
            out = subprocess.run(serve, env=dict(env, **settings), capture_output=True, text=True, timeout=60)
            assert out.returncode == 1, out.stderr
            # Stopped before the database and the scheduler, the locks of the first copy included
            assert 'Database' not in out.stderr and 'Scheduler' not in out.stderr, out.stderr
            assert 'Traceback' not in out.stderr, out.stderr
            return out.stderr

        assert 'ERRORENGINE_THREADS=abc in .env' in refused(ERRORENGINE_THREADS='abc')
        assert 'MAIL_PORT=2.5 in .env' in refused(MAIL_PORT='2.5')
        assert 'ERRORENGINE_HTTPS=yes in .env' in refused(ERRORENGINE_HTTPS='yes')
        assert 'ERRORENGINE_TRUSTED_PROXY=proxy.local in .env' in refused(ERRORENGINE_TRUSTED_PROXY='proxy.local')

        first = start(project, port, env)
        try:
            assert 'Is ErrorEngine already running?' in refused()
            health = http.client.HTTPConnection('127.0.0.1', port, timeout=60)
            health.request('GET', '/api/health')
            assert health.getresponse().status == 200
            health.close()
            first.send_signal(signal.SIGTERM)
            assert first.wait(timeout=60) == 0
        finally:
            first.kill()
        log = (project / 'logs' / 'errorengine.log').read_text(encoding='utf-8')
        assert log.count('Scheduler started') == 1 and log.count('ErrorEngine stopped') == 1, log
        assert 'unexpected error' not in log

    @pytest.mark.skipif(sys.platform == 'win32', reason='On Windows the permissions of the folder decide')
    def test_its_files_are_for_its_account_only(self, tmp_path):
        """The files it creates; one that other users can read, as .env copied with cp, is named in the log."""
        project, port, env = project_copy(tmp_path)
        (project / '.env').write_text('# copied from .env.example\n', encoding='utf-8')
        (project / '.env').chmod(0o644)
        server = start(project, port, env)
        try:
            # The port answers before the app is ready: this waits for it
            health = http.client.HTTPConnection('127.0.0.1', port, timeout=60)
            health.request('GET', '/api/health')
            assert health.getresponse().status == 200
            health.close()
        finally:
            server.kill()
            server.wait()
        log = (project / 'logs' / 'errorengine.log').read_text(encoding='utf-8')
        assert f"Other users of this machine can read {project / '.env'}: " in log
        assert f"chmod 600 {project / '.env'}\n" in log
        made = [tmp_path / name for name in ('ee.db', 'ee.db-wal', 'ee.db-shm') if (tmp_path / name).exists()]
        for path in made + [project / 'logs' / 'errorengine.log']:
            assert path.stat().st_mode & 0o077 == 0, path

    def test_a_request_too_large_for_any_form_is_refused_before_it_arrives(self, tmp_path):
        """Waitress would take 1 GB, and put it on disk, from who has not signed in."""
        project, port, env = project_copy(tmp_path)
        server = start(project, port, env)
        try:
            for size, status in ((10 * 1024 ** 2 + 1, 413), (0, 302)):
                request = http.client.HTTPConnection('127.0.0.1', port, timeout=60)
                request.putrequest('POST', '/login')
                request.putheader('Content-Length', str(size))
                request.endheaders()
                assert request.getresponse().status == status, size
                request.close()
        finally:
            server.kill()
            server.wait()

    def test_from_the_trusted_proxy_alone_the_client_and_the_host_come_from_its_headers(self, tmp_path):
        project, port, env = project_copy(tmp_path)
        forwarded = {'X-Forwarded-For': '203.0.113.9', 'X-Forwarded-Host': 'errorengine.example.com',
                     'X-Forwarded-Proto': 'https', 'Referer': 'https://errorengine.example.com/queries'}
        answers = []
        # No proxy; a proxy that is not who connects (written in full: it becomes ::1); the proxy that connects
        for proxy in ('', '0:0:0:0:0:0:0:1', '127.0.0.1'):
            server = start(project, port, dict(env, ERRORENGINE_TRUSTED_PROXY=proxy))
            try:
                # A form without its CSRF token: refused, back to its page if the host is the one of the form
                request = http.client.HTTPConnection('127.0.0.1', port, timeout=60)
                request.request('POST', '/login', body='', headers=forwarded)
                response = request.getresponse()
                answers.append((response.getheader('Location'), response.getheader('Server')))
                request.close()
            finally:
                server.kill()
                server.wait()
        assert answers == [('/', None), ('/', None), ('/queries', None)]
        log = (project / 'logs' / 'errorengine.log').read_text(encoding='utf-8')
        assert 'Trusted reverse proxy: ::1' in log
        assert log.count("Refused POST '/login' from 127.0.0.1") == 2 and log.count('from 203.0.113.9') == 1

    def test_waitress_on_every_platform_and_no_gunicorn(self):
        lines = [l.strip() for l in (ROOT / 'requirements.txt').read_text(encoding='utf-8').splitlines()
                 if l.strip() and not l.strip().startswith('#')]
        assert any(l.startswith('waitress==') and ';' not in l for l in lines)
        assert not any(l.startswith('gunicorn') for l in lines)

    def test_the_development_server_of_the_contributing_page(self, tmp_path):
        """Its command reads .env, listens on this computer only and starts one scheduler, as it has no reloader."""
        contributing = (ROOT / '.github' / 'CONTRIBUTING.md').read_text(encoding='utf-8')
        command = re.search(r'`(flask --app [^`]+)`', contributing).group(1).split()
        project, port, env = project_copy(tmp_path)
        settings = {name: env.pop(name) for name in ('ERRORENGINE_ENCRYPTION_KEY', 'DATABASE_URL')}
        (project / '.env').write_text(''.join(f'{name}={value}\n' for name, value in settings.items()))
        with open(tmp_path / 'log', 'w', encoding='utf-8') as log:
            server = start(project, port, env, ['-m', *command, '--port', str(port)], stderr=log)
            try:
                assert requests.get(f'http://127.0.0.1:{port}/login', timeout=30).status_code == 200
            finally:
                server.kill()
                server.wait()
        written = (tmp_path / 'log').read_text(encoding='utf-8')
        assert f'Running on http://127.0.0.1:{port}' in written and written.count('Scheduler started') == 1
        assert (tmp_path / 'ee.db').exists()
