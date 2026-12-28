"""Base class for all database drivers."""
from abc import ABC, abstractmethod
from datetime import date, datetime, time
from decimal import Decimal
import importlib.util
import logging
import math
import threading

from errorengine import ROOT
from errorengine.utils import redact_secrets

logger = logging.getLogger(__name__)

# Margin beyond the driver's connection timeout before giving up on the attempt
CONNECT_GRACE_SECONDS = 5
# The same for a query, beyond the limit that the database applies: its own error comes first, and says more
QUERY_GRACE_SECONDS = 60
# Past this a whole number loses digits in JavaScript, which many readers of the webhooks use: it stays text
JS_SAFE_INTEGER = 2 ** 53 - 1


def plain_value(value):
    """
    A value as every driver gives it: a number in one form whatever the column type (12.000 and 12.0 are 12,
    1.500 is 1.5), dates and times in ISO 8601 (2026-11-27T10:00:00), text otherwise. A number that a float or
    JavaScript would change, as a long DECIMAL, stays text; binary data is not read.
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
            # Every digit: normalize() would round past 28 of them
            return format(value, 'f').rstrip('0').rstrip('.')
    if isinstance(value, int):
        return value if abs(value) <= JS_SAFE_INTEGER else str(value)
    if isinstance(value, float):
        return value if math.isfinite(value) else str(value)
    if isinstance(value, (datetime, date, time)):
        return value.isoformat()
    if isinstance(value, (bytes, bytearray, memoryview)):
        return '<binary>'
    return str(value)


class Row(dict):
    """A row of a database, column: plain value. binary: the columns with binary data."""
    binary = ()


def call_with_deadline(fn, seconds: float, what: str = 'Operation', on_late_result=None):
    """
    Runs fn() and waits at most `seconds` seconds.

    For libraries that do not bound the whole connection phase (for example
    oracledb thin mode only bounds the TCP connection): past the limit the
    attempt is abandoned with TimeoutError and, if fn() finishes later,
    its result is passed to on_late_result (to close the connection).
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
        self.limit = limit


class DatabaseDriver(ABC):
    """
    Common interface for all databases. Each driver declares what the form, the documentation and the check of
    writes need to know of it: the attributes below, every one where its database differs from the default.
    """

    name = "base"
    label = ''
    default_port = None
    # The fields of the connection form: host (and port, unless port_field is False), username and password
    network = True
    port_field = True
    credentials = True
    database_label = 'Database'
    database_help = 'Database name'
    # The module it connects with, imported only to connect, and what pip installs for it ('' if nothing)
    library = ''
    package = ''
    # The document that says how to get what the driver needs, and its heading
    guide = 'configuration.md#database-drivers'
    # The fields the driver joins into the text of the connection: a ; there would add a setting of its own
    semicolon_free = ()
    # How its database reads the text of a query (reading.Reading): every driver declares it
    reading = None
    # True where the connection saves each statement as it runs: then run has nothing to commit or roll back
    autocommit = False

    def __init__(self, connect_timeout: float = None, query_timeout: float = None, max_rows: int = None,
                 writes: bool = False):
        # Seconds; None = no limit (the library's behaviour)
        self.connect_timeout = connect_timeout or None
        self.query_timeout = query_timeout or None
        # Most rows a query may return (MAX_ROWS); None = no limit
        self.max_rows = max_rows or None
        # Whether the connection allows statements that change data: known when connecting, as JT400 needs it then
        self.writes = writes

    @abstractmethod
    def connect(self, host: str, port: int, database: str, username: str, password: str):
        """Creates and returns a connection."""

    def execute_query(self, connection, sql: str) -> tuple:
        """Runs a query and returns (columns, rows), rows a list of Row. IBM i and AS/400 read their own way."""
        cursor = connection.cursor()
        try:
            self.send(connection, cursor, sql)
            if not cursor.description:
                # Nothing to read, as after an INSERT where writes are allowed: some drivers fail on fetch
                return [], []
            columns = [desc[0] for desc in cursor.description]
            return columns, [self._row(columns, row) for row in self._fetch_rows(cursor)]
        finally:
            cursor.close()

    def send(self, connection, cursor, sql: str):
        """Runs the statement on the cursor of execute_query, where the driver sends it its own way."""
        cursor.execute(sql)

    @classmethod
    def installed(cls) -> bool:
        return not cls.library or importlib.util.find_spec(cls.library) is not None

    @classmethod
    def needs(cls) -> list:
        """What the driver still needs on this computer, for the pages: its line for pip, if it is not installed."""
        if cls.installed():
            return []
        lines = (ROOT / 'requirements-drivers.txt').read_text(encoding='utf-8').splitlines()
        # Also the one that is not installed by default, with a # in front
        return [line.lstrip('# ') for line in lines if line.lstrip('# ').startswith(f'{cls.package}==')]

    def read(self, host: str, port: int, database: str, username: str, password: str, sql: str) -> tuple:
        """
        Connects, runs the query and closes. The database stops a query at its time limit, but one that has stopped
        answering stops nothing: past the limit the check goes on without it, and the connection is closed when the
        library lets go of it.
        """
        connection = self.open(host, port, database, username, password)

        def run_and_close():
            try:
                return self.run(connection, sql)
            finally:
                self.close(connection)
        if not (self.network and self.query_timeout):
            return run_and_close()
        return call_with_deadline(run_and_close, self.query_timeout + QUERY_GRACE_SECONDS,
                                  what=f'Query on {self.label}')

    def run(self, connection, sql: str) -> tuple:
        """
        execute_query, then commit where the connection allows writes; elsewhere roll back, for what gets
        past the check of the text (a function that writes, called from a SELECT), after asking the database
        to refuse it where the driver can (read_only). Every driver goes through here, autocommit ones too.
        """
        if not self.writes:
            # The text again, as this session reads it: MySQL reads " and \ as its sql_mode says
            keyword = self.session_reading(connection).write_keyword(sql)
            if keyword:
                raise ValueError(f"The query contains {keyword}, which can change data as this session of the "
                                 "database reads it, and the connection does not allow it")
            self.read_only(connection)
        columns, rows = self.execute_query(connection, sql)
        # Two columns with the same name would be one in the rows, with the value of the last: say it instead
        repeated = next((name for i, name in enumerate(columns) if name in columns[:i]), None)
        if repeated is not None:
            raise ValueError(f"The query returns more than one column named {repeated}: give each its own name, "
                             f"with AS")
        if not self.autocommit:
            if self.writes:
                connection.commit()
            else:
                connection.rollback()
        if not columns and not self.writes:
            # As from a text of comments alone: read as no rows, it would resolve every open error
            raise ValueError('The query gives no columns: it needs a SELECT that returns a row for each problem')
        return columns, rows

    def read_only(self, connection):
        """
        Before the query of a connection that does not allow writes: makes the database refuse what changes
        data, where the driver can. Here nothing, and the rollback of run undoes what gets through.
        """

    def session_reading(self, connection):
        """How this session of the database reads the text, where a setting of the server can change it."""
        return self.reading

    def check_fields(self, host: str, database: str, username: str):
        """
        A ; in a field joined into the text of the connection would add a setting of its own, as another host
        where the saved password goes. Refused before connecting, also for a connection saved before.
        """
        fields = {'host': ('Host', host), 'database': (self.database_label, database),
                  'username': ('Username', username)}
        for label, value in (fields[name] for name in self.semicolon_free):
            if value and ';' in str(value):
                raise ValueError(f"{label}: the character ; is not allowed")

    def open(self, host: str, port: int, database: str, username: str, password: str):
        """connect() with a guaranteed time limit for the whole connection phase."""
        self.check_fields(host, database, username)
        # A connection saved without a port uses the driver's, as the test in the form does
        port = port or self.default_port
        if not self.connect_timeout:
            return self.connect(host, port, database, username, password)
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
        """Tests the connection, whatever the driver; the error with the secrets of its text hidden."""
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
        """What the test of a connection runs once connected, where connecting alone proves little."""

    def _fetch_rows(self, cursor) -> list:
        """The rows of a DB-API cursor: past max_rows TooManyRows, without reading the rest. Oracle reads its LOBs."""
        if not self.max_rows:
            return cursor.fetchall()
        rows = cursor.fetchmany(self.max_rows + 1)
        self._check_row_count(len(rows))
        return rows

    def _check_row_count(self, count: int):
        """For the drivers that read the rows one at a time: TooManyRows once count is past max_rows."""
        if self.max_rows and count > self.max_rows:
            raise TooManyRows(self.max_rows)

    def _row(self, columns: list, values) -> Row:
        """A row of plain values from what the database library gives."""
        row = Row()
        for column, value in zip(columns, values):
            row[column] = plain_value(value)
            if isinstance(value, (bytes, bytearray, memoryview)):
                row.binary += (column,)
        return row
