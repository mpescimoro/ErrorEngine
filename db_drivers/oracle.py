"""Driver Oracle (thin mode)."""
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

    def execute_query(self, connection, sql: str) -> tuple:
        import oracledb
        cursor = connection.cursor()
        try:
            cursor.execute(sql)
            if not cursor.description:
                return [], []   # nothing to read, as after an INSERT where writes are allowed: some drivers fail on fetch
            columns = [desc[0] for desc in cursor.description]
            rows = []
            for row in cursor:
                rows.append(self._row(columns, [value.read() if isinstance(value, oracledb.LOB) else value
                                                for value in row]))
                # Row by row, as each LOB is read before the next fetch: past MAX_ROWS the rest is not read
                self._check_row_count(len(rows))
            return columns, rows
        finally:
            cursor.close()