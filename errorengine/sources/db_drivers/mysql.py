"""MySQL and MariaDB driver."""
from .base import DatabaseDriver
from .reading import BACKTICKS, COMMENT, ESCAPED_STRING, LINE_COMMENT, Reading


class MySQLDriver(DatabaseDriver):
    name = 'mysql'
    label = 'MySQL / MariaDB'
    default_port = 3306
    library = 'pymysql'
    package = 'PyMySQL'
    # "..." is a string like '...', # also opens a comment, and /*! */ holds code: only its opening is left out
    reading = Reading(quoted=(LINE_COMMENT, r'#[^\n]*', r'/\*M?!\d*', COMMENT, ESCAPED_STRING,
                              ESCAPED_STRING.replace("'", '"'), BACKTICKS),
                      reads=('SELECT', 'WITH', 'VALUES', 'TABLE'))

    def read_only(self, connection):
        """
        START TRANSACTION READ ONLY: the server refuses every change to a table, even from a function, which the check
        of the text does not see. It does not refuse CREATE, DROP and the like, which end the transaction, nor the file
        written by SELECT ... INTO OUTFILE. The check of the text refuses those, and a user without the privileges
        cannot run them.
        """
        cursor = connection.cursor()
        try:
            cursor.execute('START TRANSACTION READ ONLY')
        finally:
            cursor.close()

    def connect(self, host: str, port: int, database: str, username: str, password: str):
        import pymysql
        # connect_timeout covers only the TCP connection: without read_timeout pymysql would wait forever, even for the
        # first message of the server
        return pymysql.connect(
            host=host,
            port=port,
            database=database,
            user=username,
            password=password,
            connect_timeout=self.connect_timeout,
            read_timeout=self.query_timeout,
            write_timeout=self.query_timeout
        )
