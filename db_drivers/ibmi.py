"""IBM i (AS/400) driver via JT400 JDBC.

Uses JTOpen (open source) to connect to IBM i.
Requires: Java 11+, JPype1 1.8.1 (requirements.txt), jt400.jar in lib/

Why all this mess? See docs/ibmi-driver.md
"""
import os
import logging
import threading
from .base import DatabaseDriver
from .reading import DB2
from datetime import datetime
from decimal import Decimal

logger = logging.getLogger(__name__)

_jvm_started = False
# Queries run in parallel: only one thread may start the JVM, the others wait for it
_jvm_lock = threading.Lock()
# Why the JVM did not start: it does not start twice in a process, so every check says why until a restart
_jvm_failure = None


def _ensure_jvm():
    """Starts the JVM if it is not running yet (once, even with threads in parallel)."""
    if _jvm_started:
        return
    with _jvm_lock:
        if not _jvm_started:
            _start_jvm()


def _start_jvm():
    global _jvm_started, _jvm_failure
    import jpype
    
    if _jvm_failure:
        raise RuntimeError(_jvm_failure)
    if jpype.isJVMStarted():
        _jvm_started = True
        return
    
    # Find jt400.jar
    base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    jar_path = os.path.join(base_dir, 'lib', 'jt400.jar')
    
    if not os.path.exists(jar_path):
        raise FileNotFoundError(
            f"jt400.jar not found at {jar_path}\n"
            "Download it from: https://repo1.maven.org/maven2/net/sf/jt400/jt400/20.0.7/jt400-20.0.7.jar\n"
            "Rename it to jt400.jar and put it in the lib/ folder"
        )
    
    try:
        jpype.startJVM(classpath=[jar_path])
    except Exception as e:
        # As with Java 8, which JPype refuses once started: the next checks said only "No module named 'java'"
        _jvm_failure = (f"Java did not start: {str(e).rstrip('.')}. IBM i needs Java 11 or later "
                        "(docs/ibmi-driver.md); restart ErrorEngine once it is fixed")
        raise RuntimeError(_jvm_failure) from e
    import jpype.imports  # Enables Java imports
    _jvm_started = True
    logger.info("JVM started for the IBM i driver")


def _attach_as_daemon():
    """
    Attaches the current thread to the JVM as a daemon: a stuck JDBC call
    (a host that does not answer) must not keep the process from exiting.
    JPype 1.8 and later detach it when the thread ends. Each connection opens
    in a thread of its own (call_with_deadline): with an older JPype, every
    one of them stayed attached, and the memory grew at every check.
    """
    from java.lang import Thread
    if not Thread.isAttached():
        Thread.attachAsDaemon()


def _is_timestamp(val) -> bool:
    """A java.sql.Timestamp, or JT400's own class built on it (for more digits than nanoseconds)."""
    java_class = val.getClass()
    parent = java_class.getSuperclass()
    return 'java.sql.Timestamp' in (java_class.getName(), parent.getName() if parent is not None else None)


class IBMiDriver(DatabaseDriver):
    """IBM i (AS/400) driver via JT400 JDBC."""
    
    name = "ibmi"
    label = 'IBM i (AS/400)'
    autocommit = True    # as JT400 opens the connection: each statement is saved as it runs
    # JT400 connects to the host servers of IBM i on their own ports: a port typed in the form would not be used
    port_field = False
    library = 'jpype'
    package = 'JPype1'
    semicolon_free = ('host', 'database', 'username')
    reading = DB2

    def open(self, host: str, port: int, database: str, username: str, password: str):
        # The JVM starts in the calling thread: the connection thread, which can
        # hang on a silent host, attaches as a daemon and does not keep the process alive.
        # A ; is refused first: without the jar the JVM would fail and hide the reason
        self.check_fields(host, database, username)
        _ensure_jvm()
        return super().open(host, port, database, username, password)

    def connect(self, host: str, port: int, database: str, username: str, password: str):
        """Connection via JT400 JDBC."""
        _ensure_jvm()
        _attach_as_daemon()
        
        from java.sql import DriverManager
        
        # database = library
        url = f"jdbc:as400://{host}"
        if database:
            url += f";libraries={database}"
        url += ";naming=sql;errors=full;date format=iso"
        if self.connect_timeout:
            url += f";login timeout={int(self.connect_timeout)}"
        limit = max(self.connect_timeout or 0, self.query_timeout or 0)
        if limit:
            # Without a socket timeout JT400 waits forever for a host that does not answer
            url += f";socket timeout={int((limit + 30) * 1000)}"
        if self.query_timeout:
            # Really stops the query when the time is up (the default relies on estimates)
            url += ";query timeout mechanism=cancel"
        if not self.writes:
            # JT400 then sends only what starts with SELECT, WITH or VALUES, and refuses the rest, CALL included
            # (SQLSTATE 42505). Last in the URL: where a property comes twice, the last one counts
            url += ";access=read only"
        
        return DriverManager.getConnection(url, username, password)

    def execute_query(self, connection, sql: str) -> tuple:
        """Runs a query and returns (columns, rows)."""
        _attach_as_daemon()
        stmt = connection.createStatement()
        try:
            if self.query_timeout:
                stmt.setQueryTimeout(int(self.query_timeout))
            # execute and not executeQuery, which wants rows: an INSERT, where writes are allowed, has none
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

    def _java_to_python(self, val):
        """Converts Java objects to native Python types."""
        if val is None:
            return None
        class_name = val.getClass().getName()

        if class_name == 'java.lang.String':
            return str(val)

        elif class_name in (
            'java.lang.Integer',
            'java.lang.Long',
            'java.lang.Short',
            'java.lang.Byte'
        ):
            return int(val)

        elif class_name in ('java.lang.Float', 'java.lang.Double'):
            return float(val)
        elif class_name == 'java.math.BigDecimal':
            stripped = val.stripTrailingZeros()
            if stripped.scale() <= 0:
                # toBigInteger, not longValue: a long keeps only the low 64 bits
                return int(str(stripped.toBigInteger()))
            return Decimal(str(stripped))
        elif class_name == 'java.lang.Boolean':
            return bool(val)
        elif class_name == '[B':
            # BINARY, VARBINARY and CHAR FOR BIT DATA (CCSID 65535): binary data, as the other drivers give it
            return bytes(val)
        elif _is_timestamp(val):
            # Microseconds at most, as the other drivers read them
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

    def close(self, connection):
        """Closes the connection."""
        connection.close()

    def probe(self, connection):
        """SELECT 1 FROM SYSIBM.SYSDUMMY1: the test proves that a query goes through, not only the sign-on."""
        stmt = connection.createStatement()
        try:
            rs = stmt.executeQuery("SELECT 1 FROM SYSIBM.SYSDUMMY1")
            rs.next()
            rs.close()
        finally:
            stmt.close()