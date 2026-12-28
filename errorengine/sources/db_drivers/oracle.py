"""Oracle driver (thin mode)."""
from .base import DatabaseDriver
from .reading import Reading


class OracleDriver(DatabaseDriver):
    name = "oracle"
    label = 'Oracle'
    default_port = 1521
    database_label = 'Service Name'
    database_help = 'The Oracle service name (e.g. X3V11, ORCL)'
    library = 'oracledb'
    package = 'oracledb'
    reading = Reading(q_quotes=True)

    def connect(self, host: str, port: int, database: str, username: str, password: str):
        import oracledb
        dsn = f"{host}:{port}/{database}"
        params = dict(user=username, password=password, dsn=dsn)
        if self.connect_timeout:
            # Bounds only the TCP connection: the whole connection phase
            # is bounded by DatabaseDriver.open()
            params['tcp_connect_timeout'] = float(self.connect_timeout)
        connection = oracledb.connect(**params)
        if self.query_timeout:
            # Milliseconds for each call to the server (execute and fetch)
            connection.call_timeout = int(self.query_timeout * 1000)
        return connection

    def _fetch_rows(self, cursor) -> list:
        """Row by row, as each LOB is read before the next fetch."""
        import oracledb
        rows = []
        for row in cursor:
            rows.append([value.read() if isinstance(value, oracledb.LOB) else value for value in row])
            self._check_row_count(len(rows))
        return rows
