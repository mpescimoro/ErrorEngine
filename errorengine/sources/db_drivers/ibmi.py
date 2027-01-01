"""
IBM i (AS/400) driver, through the JDBC driver of IBM, JT400, which is open source (JTOpen). It needs Java 11 or later,
which jvm.py finds and starts, JPype, which lets Python use it, and lib/jt400.jar. Why all this mess? See
docs/ibmi-driver.md.
"""
from datetime import datetime
from decimal import Decimal

from . import jvm
from .base import DatabaseDriver
from .reading import DB2


def _attach_as_daemon():
    """
    Attaches the current thread to the JVM as a daemon, so that a JDBC call that never returns (a host that does not
    answer) does not keep the process from ending.
    """
    from java.lang import Thread
    if not Thread.isAttached():
        Thread.attachAsDaemon()


def _is_timestamp(val) -> bool:
    """A java.sql.Timestamp, or the class that JT400 builds on it (for more digits than nanoseconds)."""
    java_class = val.getClass()
    parent = java_class.getSuperclass()
    return 'java.sql.Timestamp' in (java_class.getName(), parent.getName() if parent is not None else None)


class IBMiDriver(DatabaseDriver):
    name = 'ibmi'
    label = 'IBM i (AS/400)'
    autocommit = True    # as JT400 opens the connection: every statement is saved as it runs
    # JT400 connects to the host servers of IBM i on their own ports: a port typed in the form would not be used
    port_field = False
    database_label = 'Library'
    database_help = 'Library of the tables that the query names without one, such as MYLIB'
    library = 'jpype'
    package = 'JPype1'
    guide = 'ibmi-driver.md'
    semicolon_free = ('host', 'database', 'username')
    reading = DB2

    @classmethod
    def needs(cls) -> list:
        return super().needs() or jvm.needs()

    def open(self, host: str, port: int, database: str, username: str, password: str):
        # Java starts in the calling thread. The thread of the connection, which can hang on a host that does not
        # answer, is attached as a daemon and does not keep the process alive. A ; is refused first: when Java does not
        # start, for example without the jar, that error would hide this one
        self.check_fields(host, database, username)
        jvm.ensure_started()
        return super().open(host, port, database, username, password)

    def connect(self, host: str, port: int, database: str, username: str, password: str):
        """Runs after open() has started Java."""
        _attach_as_daemon()
        from java.sql import DriverManager

        url = f"jdbc:as400://{host}"
        if database:
            url += f";libraries={database}"
        url += ";naming=sql;errors=full;date format=iso"
        url += f";login timeout={int(self.connect_timeout)}"
        # Without a socket timeout JT400 waits forever for a host that does not answer
        url += f";socket timeout={int((max(self.connect_timeout, self.query_timeout) + 30) * 1000)}"
        # Really stops the query when the time is up (the default only goes by estimates)
        url += ";query timeout mechanism=cancel"
        if not self.writes:
            # JT400 then sends only what starts with SELECT, WITH or VALUES, and refuses the rest, CALL included
            # (SQLSTATE 42505). Last in the URL because, when a property comes twice, the last one counts
            url += ";access=read only"
        return DriverManager.getConnection(url, username, password)

    def execute_query(self, connection, sql: str) -> tuple:
        _attach_as_daemon()
        stmt = connection.createStatement()
        try:
            stmt.setQueryTimeout(int(self.query_timeout))
            # execute, not executeQuery, which expects rows: an INSERT, where writes are allowed, has none
            if not stmt.execute(sql):
                return [], []
            rs = stmt.getResultSet()
            try:
                meta = rs.getMetaData()
                col_count = meta.getColumnCount()
                columns = [str(meta.getColumnName(i + 1)) for i in range(col_count)]
                rows = []
                while rs.next():
                    values = [self._java_to_python(rs.getObject(i + 1)) for i in range(col_count)]
                    rows.append(self._row(columns, values))
                    self._check_row_count(len(rows))
            finally:
                rs.close()
        finally:
            stmt.close()
        return columns, rows

    @staticmethod
    def _java_to_python(val):
        """A Java value as a Python one."""
        if val is None:
            return None
        class_name = val.getClass().getName()
        if class_name == 'java.lang.String':
            return str(val)
        if class_name in ('java.lang.Integer', 'java.lang.Long', 'java.lang.Short', 'java.lang.Byte'):
            return int(val)
        if class_name in ('java.lang.Float', 'java.lang.Double'):
            return float(val)
        if class_name == 'java.math.BigDecimal':
            stripped = val.stripTrailingZeros()
            if stripped.scale() <= 0:
                # toBigInteger, not longValue: a long keeps only the low 64 bits
                return int(str(stripped.toBigInteger()))
            return Decimal(str(stripped))
        if class_name == 'java.lang.Boolean':
            return bool(val)
        if class_name == '[B':
            # BINARY, VARBINARY and CHAR FOR BIT DATA (CCSID 65535) hold binary data, shown as in the other drivers
            return bytes(val)
        if _is_timestamp(val):
            # Microseconds at most, as in the other drivers
            return datetime.fromisoformat(str(val)[:26])

        # Large objects come as objects of JT400 (locators for the long ones), not as their values
        from java.sql import Blob, Clob, SQLXML
        if isinstance(val, Clob):
            # CLOB, DBCLOB and NCLOB
            length = int(val.length())
            return str(val.getSubString(1, length)) if length else ''
        if isinstance(val, SQLXML):
            return str(val.getString())
        if isinstance(val, Blob):
            # Binary data is not read (it shows as <binary>): its bytes stay on IBM i
            return b''
        return str(val)

    def probe(self, connection):
        """SELECT 1 FROM SYSIBM.SYSDUMMY1, which proves that a query works, not only the sign-on."""
        stmt = connection.createStatement()
        try:
            rs = stmt.executeQuery("SELECT 1 FROM SYSIBM.SYSDUMMY1")
            rs.next()
            rs.close()
        finally:
            stmt.close()
