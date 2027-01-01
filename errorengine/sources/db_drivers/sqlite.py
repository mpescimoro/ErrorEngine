"""SQLite driver."""
import os
import sqlite3
import time

from .base import DatabaseDriver
from .reading import BACKTICKS, BRACKETS, COMMENT, LINE_COMMENT, NAME, STRING, Reading


class SQLiteDriver(DatabaseDriver):
    name = 'sqlite'
    label = 'SQLite'
    network = False
    credentials = False
    database_label = 'File path'
    database_help = 'Full path of the SQLite file (e.g. /path/to/database.db)'
    library = 'sqlite3'
    reading = Reading(quoted=(LINE_COMMENT, COMMENT, STRING, NAME, BACKTICKS, BRACKETS),
                      reads=('SELECT', 'WITH', 'VALUES'))

    def open(self, host: str, port: int, database: str, username: str, password: str):
        # A file on this computer: there is no network to wait for, and a connection works only in the thread that
        # opened it
        return self.connect(host, port, database, username, password)

    def connect(self, host: str, port: int, database: str, username: str, password: str):
        # Without a path, an empty database in memory
        path = os.path.normpath(database or ':memory:')
        if path != ':memory:' and not os.path.exists(path):
            raise FileNotFoundError(f"Database not found: {path}")
        # timeout: how long to wait when another process has locked the file
        connection = sqlite3.connect(path, timeout=self.connect_timeout)
        # SQLite keeps any bytes in a text: one that is not UTF-8 shows its odd characters, and the query goes on
        connection.text_factory = lambda data: data.decode('utf-8', 'replace')
        return connection

    def read_only(self, connection):
        """
        SQLite refuses what changes data, temporary tables too, and attaches no file, which ATTACH would create. The
        PRAGMA that turns this off never gets here: the check of the text refuses it, and sqlite3 runs a single
        statement.
        """
        connection.execute('PRAGMA query_only = ON')
        connection.setlimit(sqlite3.SQLITE_LIMIT_ATTACHED, 0)

    def execute_query(self, connection, sql: str) -> tuple:
        # SQLite has no query timeout: the progress handler stops the query
        deadline = time.monotonic() + self.query_timeout
        connection.set_progress_handler(lambda: time.monotonic() > deadline, 10000)
        try:
            return super().execute_query(connection, sql)
        except sqlite3.OperationalError as e:
            if 'interrupted' in str(e):
                raise TimeoutError(f"Query stopped after {self.query_timeout:g} seconds") from e
            raise
