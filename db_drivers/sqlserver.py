"""Driver SQL Server."""
import pymssql
from .base import DatabaseDriver


class SQLServerDriver(DatabaseDriver):
    name = "sqlserver"
    default_port = 1433

    def connect(self, host: str, port: int, database: str, username: str, password: str):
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