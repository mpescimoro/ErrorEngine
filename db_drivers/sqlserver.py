"""Driver SQL Server."""
import re

from .base import DatabaseDriver
from .reading import Reading


class SQLServerDriver(DatabaseDriver):
    name = "sqlserver"
    label = 'SQL Server'
    default_port = 1433
    library = 'pymssql'
    package = 'pymssql'
    # The ; between statements is optional: the words of the statements that do not read count wherever they are.
    # A query often starts with DECLARE, or with settings of the session that change no data
    reading = Reading(
        brackets='doubled', nested_comments=True, reads=('SELECT', 'WITH', 'DECLARE'),
        settings=re.compile(r'\s*SET\s+(?:NOCOUNT\s+(?:ON|OFF)|DATEFORMAT\s+(?:MDY|DMY|YMD|YDM|MYD|DYM)|'
                            r'TRANSACTION\s+ISOLATION\s+LEVEL\s+'
                            r'(?:READ\s+UNCOMMITTED|READ\s+COMMITTED|REPEATABLE\s+READ|SNAPSHOT|SERIALIZABLE))\b'),
        refused_anywhere=('BEGIN', 'COMMIT', 'ROLLBACK', 'SAVE', 'KILL', 'SHUTDOWN', 'BACKUP', 'RESTORE', 'DBCC',
                          'RECONFIGURE'))

    def connect(self, host: str, port: int, database: str, username: str, password: str):
        import pymssql
        params = dict(
            server=host,
            port=port,
            database=database,
            user=username,
            password=password
        )
        if self.connect_timeout:
            params['login_timeout'] = int(self.connect_timeout)
        if self.query_timeout:
            # A SELECT waiting for a lock is stopped past the limit
            params['timeout'] = int(self.query_timeout)
        return pymssql.connect(**params)