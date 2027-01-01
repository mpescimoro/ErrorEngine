"""PostgreSQL driver (psycopg 3)."""
from .base import DatabaseDriver
from .reading import DOLLAR_STRING, ESCAPED_STRING, LINE_COMMENT, NAME, NESTED_COMMENT, STRING, Reading


class PostgresDriver(DatabaseDriver):
    name = 'postgres'
    label = 'PostgreSQL'
    default_port = 5432
    library = 'psycopg'
    package = 'psycopg[binary]'
    # E'...' has escapes with \
    reading = Reading(quoted=(LINE_COMMENT, NESTED_COMMENT, rf'\b[eE]{ESCAPED_STRING}', STRING, NAME, DOLLAR_STRING),
                      reads=('SELECT', 'WITH', 'VALUES', 'TABLE'))

    def connect(self, host: str, port: int, database: str, username: str, password: str):
        import psycopg
        connection = psycopg.connect(
            host=host,
            port=port,
            dbname=database,
            user=username,
            password=password,
            # libpq accepts at least 2 seconds
            connect_timeout=max(2, int(self.connect_timeout)),
            # A server that disappears while a query runs is noticed in a minute, not after the two hours of the system
            keepalives_idle=30,
            keepalives_interval=10,
            keepalives_count=3,
            # Nothing stays prepared on the server, where the next client of PgBouncer would find it
            prepare_threshold=None
        )
        _some_values_as_text(connection.adapters)
        return connection

    def read_only(self, connection):
        """
        BEGIN READ ONLY: PostgreSQL refuses every change, even those that the check of the text does not see, and says
        why. It is set on the transaction and not on the session, so it works through PgBouncer too.
        """
        connection.read_only = True

    def send(self, connection, cursor, sql: str):
        """
        In a pipeline, as one statement: a second one fails, even after a COMMIT, and nothing stays prepared on the
        server for the next client of PgBouncer. The time limit is set on this transaction only, because PgBouncer
        refuses it among the settings of the connection.
        """
        with connection.pipeline():
            connection.execute(f'SET LOCAL statement_timeout = {int(self.query_timeout * 1000)}')
            cursor.execute(sql)


def _some_values_as_text(adapters):
    """
    Reads some values as text, as the server writes them. These are the dates and times that Python does not have, such
    as infinity or 24:00, where psycopg would fail and the query with it, and the values that inside an array would show
    as Python objects, such as [UUID('...')].
    """
    from psycopg import DataError
    from psycopg.types import datetime as loaders
    from psycopg.types.string import TextLoader

    def or_text(loader):
        class Loader(loader):
            def load(self, data):
                try:
                    return super().load(data)
                except DataError:
                    return bytes(data).decode()
        return Loader

    for name, loader in (('date', loaders.DateLoader), ('timestamp', loaders.TimestampLoader),
                         ('timestamptz', loaders.TimestamptzLoader), ('time', loaders.TimeLoader),
                         ('timetz', loaders.TimetzLoader)):
        adapters.register_loader(name, or_text(loader))
    for name in ('uuid', 'inet', 'cidr'):
        adapters.register_loader(name, TextLoader)
