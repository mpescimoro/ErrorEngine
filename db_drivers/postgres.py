"""Driver PostgreSQL."""
import psycopg2
from .base import DatabaseDriver


class PostgresDriver(DatabaseDriver):
    name = "postgres"
    default_port = 5432

    def connect(self, host: str, port: int, database: str, username: str, password: str):
        params = dict(
            host=host,
            port=port,
            dbname=database,
            user=username,
            password=password
        )
        if self.connect_timeout:
            # libpq accepts at least 2 seconds
            params['connect_timeout'] = max(2, int(self.connect_timeout))
        if self.query_timeout:
            # The server stops the query past the limit
            params['options'] = f'-c statement_timeout={int(self.query_timeout * 1000)}'
        return psycopg2.connect(**params)

    def read_only(self, connection):
        """
        BEGIN READ ONLY: PostgreSQL refuses the changes, also those the check of the text does not see, with
        the reason. Asked for the transaction and not for the session, so it holds through PgBouncer too.
        """
        connection.set_session(readonly=True)