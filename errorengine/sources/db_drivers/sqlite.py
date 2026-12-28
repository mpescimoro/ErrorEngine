"""SQLite driver."""
import os
import sqlite3
import time

from .base import DatabaseDriver
from .reading import Reading


class SQLiteDriver(DatabaseDriver):
    name = "sqlite"
    label = 'SQLite'
    network = False
    credentials = False
    database_label = 'File path'
    database_help = 'Full path of the SQLite file (e.g. /path/to/database.db)'
    library = 'sqlite3'
    # [name] ends at the first ], with no way to put one inside
    reading = Reading(backticks=True, brackets='plain', reads=('SELECT', 'WITH', 'VALUES'))

    def open(self, host: str, port: int, database: str, username: str, password: str):
        # Local file: no network wait to bound, and a SQLite connection
        # must be used in the thread that created it
        return self.connect(host, port, database, username, password)

    def connect(self, host: str, port: int, database: str, username: str, password: str):
        # Maximum wait when the file is locked by another process
        busy_timeout = self.connect_timeout or 5
        # For SQLite: database = file path
        # Empty or ":memory:" means an in-memory database
        if not database or database == ':memory:':
            return self._connect(':memory:', busy_timeout)

        # Normalize the path (Windows support)
        db_path = os.path.normpath(database)

        # Check that the file exists
        if not os.path.exists(db_path):
            raise FileNotFoundError(f"Database not found: {db_path}")

        return self._connect(db_path, busy_timeout)

    @staticmethod
    def _connect(path: str, busy_timeout: float):
        connection = sqlite3.connect(path, timeout=busy_timeout)
        # SQLite keeps any bytes in a text: one that is not UTF-8 shows its odd characters, and the query goes on
        connection.text_factory = lambda data: data.decode('utf-8', 'replace')
        return connection

    def read_only(self, connection):
        """
        SQLite refuses what changes data, temporary tables too, and attaches no file, which ATTACH would create. The
        PRAGMA that turns it off never gets here: the check of the text refuses it, and sqlite3 runs one statement.
        """
        connection.execute('PRAGMA query_only = ON')
        connection.setlimit(sqlite3.SQLITE_LIMIT_ATTACHED, 0)

    def execute_query(self, connection, sql: str) -> tuple:
        deadline = time.monotonic() + self.query_timeout if self.query_timeout else None
        if deadline:
            # SQLite has no query timeout: the progress handler stops the query
            connection.set_progress_handler(lambda: 1 if time.monotonic() > deadline else 0, 10000)
        try:
            return super().execute_query(connection, sql)
        except sqlite3.OperationalError as e:
            if deadline and time.monotonic() > deadline and 'interrupted' in str(e):
                raise TimeoutError(f"Query stopped after {self.query_timeout:g} seconds") from e
            raise
        finally:
            if deadline:
                connection.set_progress_handler(None, 0)
