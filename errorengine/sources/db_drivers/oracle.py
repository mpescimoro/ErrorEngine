"""Oracle driver (thin mode)."""
from .base import DatabaseDriver
from .reading import COMMENT, LINE_COMMENT, NAME, Q_STRING, STRING, Reading


class OracleDriver(DatabaseDriver):
    name = 'oracle'
    label = 'Oracle'
    default_port = 1521
    database_label = 'Service Name'
    database_help = 'The Oracle service name (e.g. X3V11, ORCL)'
    library = 'oracledb'
    package = 'oracledb'
    reading = Reading(quoted=(LINE_COMMENT, COMMENT, Q_STRING, STRING, NAME))

    def connect(self, host: str, port: int, database: str, username: str, password: str):
        import oracledb
        dsn = f"{host}:{port}/{database}"
        # Limits only the TCP connection: DatabaseDriver.open() limits the whole connection phase
        connection = oracledb.connect(user=username, password=password, dsn=dsn,
                                      tcp_connect_timeout=float(self.connect_timeout))
        # Milliseconds for each call to the server (execute and fetch)
        connection.call_timeout = int(self.query_timeout * 1000)
        return connection

    def _fetch_rows(self, cursor) -> list:
        """Row by row, because each LOB must be read before the next fetch."""
        import oracledb
        rows = []
        for row in cursor:
            rows.append([value.read() if isinstance(value, oracledb.LOB) else value for value in row])
            self._check_row_count(len(rows))
        return rows
