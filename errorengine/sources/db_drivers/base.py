"""
What the database drivers share: a plain form for the values, the time limits, and the class that each driver extends.
"""
import importlib.util
import logging
import math
import threading
from abc import ABC, abstractmethod
from datetime import date, datetime, time
from decimal import Decimal

from errorengine import ROOT
from errorengine.utils import redact_secrets

logger = logging.getLogger(__name__)

# How long to wait beyond the connection timeout of the driver before giving up
CONNECT_GRACE_SECONDS = 5
# The same for a query, beyond the limit that the database applies: the error of the database comes first, and says more
QUERY_GRACE_SECONDS = 60
# Beyond this a whole number loses digits in JavaScript, which many receivers of the webhooks use: it stays text
JS_SAFE_INTEGER = 2 ** 53 - 1
# In place of binary data, which is not read
BINARY = '<binary>'


def plain_value(value):
    """
    A value in the form that every driver gives. A number has one form whatever the type of its column (12.000 and 12.0
    are 12, 1.500 is 1.5), dates and times are in ISO 8601 (2026-11-27T10:00:00), and the rest is text. A number that a
    float or JavaScript would change, such as a long DECIMAL, stays text.
    """
    if value is None or isinstance(value, (bool, str)):
        return value
    if isinstance(value, float) and math.isfinite(value) and value.is_integer():
        value = int(value)
    elif isinstance(value, Decimal) and value.is_finite():
        if value == value.to_integral_value():
            value = int(value)
        elif Decimal(repr(float(value))) == value:
            return float(value)
        else:
            # Every digit: normalize() would round beyond 28 of them
            return format(value, 'f').rstrip('0').rstrip('.')
    if isinstance(value, int):
        return value if abs(value) <= JS_SAFE_INTEGER else str(value)
    if isinstance(value, float):
        return value if math.isfinite(value) else str(value)
    if isinstance(value, (datetime, date, time)):
        return value.isoformat()
    if isinstance(value, (bytes, bytearray, memoryview)):
        return BINARY
    return str(value)


def call_with_deadline(fn, seconds: float, what: str = 'Operation', on_late_result=None):
    """
    Runs fn() and waits at most `seconds` seconds.

    It is for the libraries that do not limit the whole connection phase: oracledb in thin mode, for example, limits
    only the TCP connection. After the limit the attempt is abandoned with TimeoutError. If fn() finishes later, its
    result goes to on_late_result (to close the connection).
    """
    outcome = {}
    done = threading.Event()
    lock = threading.Lock()
    state = {'abandoned': False}

    def run():
        try:
            value, error = fn(), None
        except BaseException as exc:  # reported to the caller
            value, error = None, exc
        with lock:
            if state['abandoned']:
                if value is not None and on_late_result:
                    try:
                        on_late_result(value)
                    except Exception:
                        pass
                return
            outcome['value'], outcome['error'] = value, error
            done.set()

    worker = threading.Thread(target=run, name=f'deadline-{what}', daemon=True)
    worker.start()
    if not done.wait(seconds):
        with lock:
            if not done.is_set():
                state['abandoned'] = True
                raise TimeoutError(f"{what}: no response within {seconds:g} seconds")
    if outcome['error'] is not None:
        raise outcome['error']
    return outcome['value']


class TooManyRows(Exception):
    """A source returned more rows than MAX_ROWS: the check fails, and creates or resolves no error."""

    def __init__(self, limit: int):
        super().__init__(f"The source returned more than {limit} rows, the most MAX_ROWS allows: no error was "
                         "created or resolved. Narrow the query, or raise MAX_ROWS in .env")


class DatabaseDriver(ABC):
    """
    The interface of every driver. Its attributes declare what the form, the documentation and the check of writes need
    to know about the driver, which changes only those where its database differs.
    """

    name = 'base'
    label = ''
    default_port = None
    # The fields of the connection form: host (and port, unless port_field is False), username and password
    network = True
    port_field = True
    credentials = True
    database_label = 'Database'
    database_help = 'Database name'
    # The module it connects with, imported only to connect, and the package that installs it ('' if none)
    library = ''
    package = ''
    # The page of docs/ that says how to get what the driver needs
    guide = 'configuration.md#database-drivers'
    # The fields that the driver joins into the text of the connection: a ; in one of them would add another setting
    semicolon_free = ()
    # How its database reads the text of a query (reading.Reading): every driver declares it
    reading = None
    # True when the connection saves every statement as it runs: then run has nothing to commit or roll back
    autocommit = False

    def __init__(self, connect_timeout: float, query_timeout: float, max_rows: int = None, writes: bool = False):
        # Seconds
        self.connect_timeout = connect_timeout
        self.query_timeout = query_timeout
        # Most rows a query may return (MAX_ROWS); None = no limit
        self.max_rows = max_rows
        # Whether the connection allows statements that change data. Known when connecting, because JT400 needs it then
        self.writes = writes

    @abstractmethod
    def connect(self, host: str, port: int, database: str, username: str, password: str):
        """Creates and returns a connection."""

    def execute_query(self, connection, sql: str) -> tuple:
        """Runs a query: (columns, rows), each row {column: plain value}. IBM i and AS/400 have their own."""
        cursor = connection.cursor()
        try:
            self.send(connection, cursor, sql)
            if not cursor.description:
                # Nothing to read, for example after an INSERT where writes are allowed: some drivers fail on fetch
                return [], []
            columns = [desc[0] for desc in cursor.description]
            return columns, [self._row(columns, row) for row in self._fetch_rows(cursor)]
        finally:
            cursor.close()

    def send(self, connection, cursor, sql: str):
        """Runs the statement on the cursor of execute_query, where a driver has its own way to send it."""
        cursor.execute(sql)

    @classmethod
    def installed(cls) -> bool:
        return not cls.library or importlib.util.find_spec(cls.library) is not None

    @classmethod
    def needs(cls) -> list:
        """
        What the driver still needs on this computer, for the pages: the line for pip, when its library is not
        installed.
        """
        if cls.installed():
            return []
        lines = (ROOT / 'requirements-drivers.txt').read_text(encoding='utf-8').splitlines()
        # Also the library that is not installed by default, which has a # in front
        return [line.lstrip('# ') for line in lines if line.lstrip('# ').startswith(f'{cls.package}==')]

    def read(self, host: str, port: int, database: str, username: str, password: str, sql: str) -> tuple:
        """
        Connects, runs the query and closes. The database stops a query at its time limit, but one that no longer
        answers stops nothing: after the limit the check goes on without it, and the connection is closed when the
        library returns.
        """
        connection = self.open(host, port, database, username, password)

        def run_and_close():
            try:
                return self.run(connection, sql)
            finally:
                self.close(connection)
        if not self.network:
            return run_and_close()
        return call_with_deadline(run_and_close, self.query_timeout + QUERY_GRACE_SECONDS,
                                  what=f'Query on {self.label}')

    def run(self, connection, sql: str) -> tuple:
        """
        Runs execute_query, then commits where the connection allows writes. Elsewhere it first asks the database to
        refuse changes, if the driver can (read_only), and then rolls back what got past the check of the text (a
        function that writes, called from a SELECT). Every driver goes through here, those with autocommit too.
        """
        if not self.writes:
            self.read_only(connection)
        columns, rows = self.execute_query(connection, sql)
        # Two columns with the same name would become one in the rows, with the value of the last: say so instead
        repeated = next((name for i, name in enumerate(columns) if name in columns[:i]), None)
        if repeated is not None:
            raise ValueError(f"The query returns more than one column named {repeated}: give each its own name, "
                             "with AS")
        if not self.autocommit:
            if self.writes:
                connection.commit()
            else:
                connection.rollback()
        if not columns and not self.writes:
            # For example from a text with only comments. Read as no rows, it would resolve every open error
            raise ValueError('The query gives no columns: it needs a SELECT that returns a row for each problem')
        return columns, rows

    def read_only(self, connection):
        """
        Before a query on a connection that does not allow writes, makes the database refuse what changes data, if the
        driver can. Here it does nothing, and the rollback in run undoes what gets through.
        """

    def check_fields(self, host: str, database: str, username: str):
        """
        A ; in a field that is joined into the text of the connection would add another setting, such as another host,
        which would get the saved password. It is refused before connecting, so for a saved connection too.
        """
        fields = {'host': ('Host', host), 'database': (self.database_label, database),
                  'username': ('Username', username)}
        for label, value in (fields[name] for name in self.semicolon_free):
            if value and ';' in str(value):
                raise ValueError(f"{label}: the character ; is not allowed")

    def open(self, host: str, port: int, database: str, username: str, password: str):
        """connect() with a time limit for the whole connection phase."""
        self.check_fields(host, database, username)
        # A connection saved without a port uses the port of the driver, as the test in the form does
        port = port or self.default_port
        return call_with_deadline(
            lambda: self.connect(host, port, database, username, password),
            self.connect_timeout + CONNECT_GRACE_SECONDS,
            what=f'Connection {self.name}',
            on_late_result=self.close,
        )

    def close(self, connection):
        """Closes a connection. Override if the driver needs it."""
        connection.close()

    def test_connection(self, host: str, port: int, database: str, username: str, password: str) -> dict:
        """Tests the connection, with any driver. The error hides the secrets of the connection."""
        try:
            conn = self.open(host, port, database, username, password)
            try:
                self.probe(conn)
            finally:
                self.close(conn)
            return {'status': 'ok', 'message': 'Connection successful'}
        except Exception as e:
            return {'status': 'error', 'message': redact_secrets(str(e))}

    def probe(self, connection):
        """What the test of a connection runs once connected, for a driver where connecting alone proves little."""

    def _fetch_rows(self, cursor) -> list:
        """
        The rows of a DB-API cursor; beyond max_rows raises TooManyRows, without reading the rest. Oracle has its own,
        for the LOBs.
        """
        if not self.max_rows:
            return cursor.fetchall()
        rows = cursor.fetchmany(self.max_rows + 1)
        self._check_row_count(len(rows))
        return rows

    def _check_row_count(self, count: int):
        """For the drivers that read one row at a time: raises TooManyRows when count is beyond max_rows."""
        if self.max_rows and count > self.max_rows:
            raise TooManyRows(self.max_rows)

    def _row(self, columns: list, values) -> dict:
        """A row of plain values, from what the database library gives."""
        return {column: plain_value(value) for column, value in zip(columns, values)}
