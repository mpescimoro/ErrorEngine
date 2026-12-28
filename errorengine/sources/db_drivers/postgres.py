"""PostgreSQL driver (psycopg 3)."""
from dataclasses import replace
from datetime import date, datetime, timezone

from .base import DatabaseDriver
from .reading import Reading


class PostgresDriver(DatabaseDriver):
    name = "postgres"
    label = 'PostgreSQL'
    default_port = 5432
    library = 'psycopg'
    package = 'psycopg[binary]'
    # As the server reads with standard_conforming_strings on, its default: the backslash a character in '...'
    reading = Reading(dollar_quotes=True, nested_comments=True, reads=('SELECT', 'WITH', 'VALUES', 'TABLE'))

    def connect(self, host: str, port: int, database: str, username: str, password: str):
        import psycopg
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
        # A server that disappears while a query runs is noticed in a minute, not in the two hours of the system
        params.update(keepalives_idle=30, keepalives_interval=10, keepalives_count=3)
        # Nothing prepared on the server, where the next client of PgBouncer would find it
        connection = psycopg.connect(**params, prepare_threshold=None)
        _values_as_psycopg2(connection.adapters)
        return connection

    def session_reading(self, connection):
        """standard_conforming_strings off: the backslash escapes in '...' too, as the server reads it then."""
        conforming = connection.info.parameter_status('standard_conforming_strings')
        return replace(self.reading, backslash=conforming != 'on')

    def read_only(self, connection):
        """
        BEGIN READ ONLY: PostgreSQL refuses the changes, also those the check of the text does not see, with
        the reason. Asked for the transaction and not for the session, so it holds through PgBouncer too.
        """
        connection.read_only = True

    def send(self, connection, cursor, sql: str):
        """
        In a pipeline, as one statement: a second one fails, after a COMMIT too, and nothing stays prepared on
        the server for the next client of PgBouncer. The time limit for this transaction only: PgBouncer refuses
        it among the settings of the connection.
        """
        with connection.pipeline():
            if self.query_timeout:
                connection.execute(f'SET LOCAL statement_timeout = {int(self.query_timeout * 1000)}')
            cursor.execute(sql)


def _values_as_psycopg2(adapters):
    """
    The values as psycopg2 read them, where psycopg 3 differs: the key fields of the open errors keep their
    identity, and a query that ran does not fail. infinity is the last date and time Python has (-infinity the
    first), 24:00 is midnight, a time zone its offset, records and multiranges the text of the server.
    """
    from psycopg.types.datetime import DateLoader, TimeLoader, TimestampLoader, TimestamptzLoader, TimetzLoader
    from psycopg.types.string import TextLoader

    def with_ends(loader, last, first):
        class Loader(loader):
            def load(self, data):
                if data == b'infinity':
                    return last
                if data == b'-infinity':
                    return first
                return super().load(data)
        return Loader

    class TimestamptzLoaderWithOffset(with_ends(TimestamptzLoader, datetime.max.replace(tzinfo=timezone.utc),
                                                datetime.min.replace(tzinfo=timezone.utc))):
        def load(self, data):
            value = super().load(data)
            return value.replace(tzinfo=timezone(value.utcoffset()))

    def midnight(loader):
        class Loader(loader):
            def load(self, data):
                if bytes(data[:8]) == b'24:00:00':
                    data = b'00:00:00' + bytes(data[8:])
                return super().load(data)
        return Loader

    adapters.register_loader('date', with_ends(DateLoader, date.max, date.min))
    adapters.register_loader('timestamp', with_ends(TimestampLoader, datetime.max, datetime.min))
    adapters.register_loader('timestamptz', TimestamptzLoaderWithOffset)
    adapters.register_loader('time', midnight(TimeLoader))
    adapters.register_loader('timetz', midnight(TimetzLoader))
    for name in ('record', 'int4multirange', 'int8multirange', 'nummultirange', 'datemultirange', 'tsmultirange',
                 'tstzmultirange'):
        adapters.register_loader(adapters.types[name].oid, TextLoader)
        adapters.register_loader(adapters.types[name].array_oid, TextLoader)
    # psycopg 3 reads an array of these into objects ([UUID('..'), ..]); psycopg2 gave the server's text of the
    # whole array, which the key fields of the open errors are built from. As that text, so their identity holds.
    for name in ('uuid', 'money', 'bit', 'varbit', 'regclass', 'xml', 'pg_lsn', 'point', 'line', 'lseg', 'box',
                 'path', 'polygon', 'circle', 'tsvector', 'tsquery', 'macaddr8'):
        adapters.register_loader(adapters.types[name].array_oid, TextLoader)
    # inet and cidr: psycopg2 read them and their array's items as text; psycopg 3 as ipaddress objects, whose
    # text can even differ by Python version (an IPv4-mapped address). As text, the server's, on the item too.
    for name in ('inet', 'cidr'):
        adapters.register_loader(adapters.types[name].oid, TextLoader)
