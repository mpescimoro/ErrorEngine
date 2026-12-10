"""Driver AS/400 (DB2 for i)."""
import logging
import os
import sys
import site
from decimal import Decimal, InvalidOperation

from .base import DatabaseDriver
from .reading import DB2

logger = logging.getLogger(__name__)

# Imported at the first connection, so the driver is known also where ibm_db is not installed
ibm_db = None


def _ibm_db():
    global ibm_db
    if ibm_db is None:
        if sys.platform == 'win32':
            # The DLLs of ibm_db are in the clidriver that pip downloads into site-packages: Windows looks there
            # only when told, before the import. Ugly code for an ugly problem
            for sp in site.getsitepackages() + [site.getusersitepackages()]:
                clidriver_bin = os.path.join(sp, 'clidriver', 'bin')
                if os.path.isdir(clidriver_bin):
                    os.add_dll_directory(clidriver_bin)
                    os.environ['PATH'] = clidriver_bin + ';' + os.environ.get('PATH', '')
                    break
        import ibm_db as library
        ibm_db = library
    return ibm_db


def _number(value):
    """A DECIMAL, NUMERIC or DECFLOAT, which ibm_db gives as text, as a number; text it cannot read stays text."""
    try:
        return Decimal(value) if isinstance(value, str) else value
    except InvalidOperation:
        return value


class AS400Driver(DatabaseDriver):
    name = "as400"
    label = 'AS/400 (DB2)'
    default_port = 446   # DRDA on IBM i
    autocommit = True    # as ibm_db opens the connection: each statement is saved as it runs
    library = 'ibm_db'
    package = 'ibm_db'
    semicolon_free = ('host', 'database', 'username')
    reading = DB2

    def connect(self, host: str, port: int, database: str, username: str, password: str):
        """Creates and returns an ibm_db connection."""
        ibm_db = _ibm_db()
        conn_str = (
            f"DATABASE={database};"
            f"HOSTNAME={host};"
            f"PORT={port};"
            f"PROTOCOL=TCPIP;"
            f"UID={username};"
            f"PWD={password};"
        )
        if self.connect_timeout:
            # CLI ConnectTimeout keyword: maximum wait for the connection
            conn_str += f"CONNECTTIMEOUT={int(self.connect_timeout)};"
        conn = ibm_db.connect(conn_str, "", "")
        if not conn:
            raise ConnectionError("Cannot connect to the AS/400 database")
        return conn

    def execute_query(self, connection, sql: str) -> tuple:
        """Runs a query and returns (columns, rows) as a list of dictionaries."""
        ibm_db = _ibm_db()
        if self.query_timeout:
            stmt = ibm_db.prepare(connection, sql)
            if not stmt:
                raise RuntimeError("Error preparing the query")
            try:
                ibm_db.set_option(stmt, {ibm_db.SQL_ATTR_QUERY_TIMEOUT: int(self.query_timeout)}, 0)
            except Exception as e:
                logger.warning(f"AS/400: query timeout not set ({e})")
            if not ibm_db.execute(stmt):
                raise RuntimeError("Error running the query")
        else:
            stmt = ibm_db.exec_immediate(connection, sql)
        if not stmt:
            raise RuntimeError("Error running the query")

        # Column names
        num_fields = ibm_db.num_fields(stmt)
        if not num_fields:
            ibm_db.free_stmt(stmt)
            return [], []   # nothing to read, as after an INSERT where writes are allowed: fetching would fail
        columns = [ibm_db.field_name(stmt, i) for i in range(num_fields)]
        # As the other drivers give them: 12.000 is 12 here too
        numbers = [ibm_db.field_type(stmt, i) in ('decimal', 'real') for i in range(num_fields)]

        rows = []
        try:
            row = ibm_db.fetch_assoc(stmt)
            while row:
                values = [row.get(col) for col in columns]
                rows.append(self._row(columns, [_number(value) if number else value
                                                for value, number in zip(values, numbers)]))
                self._check_row_count(len(rows))
                row = ibm_db.fetch_assoc(stmt)
        finally:
            ibm_db.free_stmt(stmt)

        return columns, rows

    def close(self, connection):
        """Closes the ibm_db connection."""
        _ibm_db().close(connection)
