"""SQL Server driver."""
import re

from .base import DatabaseDriver
from .reading import BRACKETS, LINE_COMMENT, NAME, NESTED_COMMENT, STRING, Reading


class SQLServerDriver(DatabaseDriver):
    name = 'sqlserver'
    label = 'SQL Server'
    default_port = 1433
    library = 'pymssql'
    package = 'pymssql'
    # The ; between statements is optional, so the words of the statements that do more than read are refused wherever
    # they are. A query often starts with DECLARE, or with settings of the session that change no data
    reading = Reading(
        quoted=(LINE_COMMENT, NESTED_COMMENT, STRING, NAME, BRACKETS), reads=('SELECT', 'WITH', 'DECLARE'),
        settings=re.compile(r'\s*SET\s+(?:NOCOUNT\s+(?:ON|OFF)|DATEFORMAT\s+(?:MDY|DMY|YMD|YDM|MYD|DYM)|'
                            r'TRANSACTION\s+ISOLATION\s+LEVEL\s+'
                            r'(?:READ\s+UNCOMMITTED|READ\s+COMMITTED|REPEATABLE\s+READ|SNAPSHOT|SERIALIZABLE))\b'),
        refused_anywhere=('BEGIN', 'COMMIT', 'ROLLBACK', 'SAVE', 'KILL', 'SHUTDOWN', 'BACKUP', 'RESTORE', 'DBCC',
                          'RECONFIGURE'))

    def connect(self, host: str, port: int, database: str, username: str, password: str):
        import pymssql
        return pymssql.connect(
            server=host,
            port=port,
            database=database,
            user=username,
            password=password,
            login_timeout=int(self.connect_timeout),
            # Stops a SELECT that waits for a lock for longer than the limit
            timeout=int(self.query_timeout)
        )
