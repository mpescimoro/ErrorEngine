"""Driver MySQL/MariaDB."""
from dataclasses import replace

from .base import DatabaseDriver
from .reading import Reading


class MySQLDriver(DatabaseDriver):
    name = "mysql"
    label = 'MySQL / MariaDB'
    default_port = 3306
    library = 'pymysql'
    package = 'PyMySQL'
    # As the server reads by default: "..." a string, \ an escape, # and -- followed by a space comments, and
    # /*! */ code. VALUES and TABLE read in MySQL 8.0.19+, VALUES in MariaDB 10.3+
    reading = Reading(backslash=True, backslash_outside=True, double_quotes='string', backticks=True,
                      hash_comments=True, dash_needs_space=True, code_in_comments=True,
                      reads=('SELECT', 'WITH', 'VALUES', 'TABLE'))

    def session_reading(self, connection):
        """
        sql_mode, read and not changed (changing it would change the meaning of the queries): ANSI_QUOTES makes
        "..." a name, NO_BACKSLASH_ESCAPES the backslash a character.
        """
        cursor = connection.cursor()
        try:
            cursor.execute('SELECT @@SESSION.sql_mode')
            modes = set(str(cursor.fetchone()[0] or '').upper().split(','))
        finally:
            cursor.close()
        return replace(self.reading, double_quotes='name' if 'ANSI_QUOTES' in modes else 'string',
                       backslash='NO_BACKSLASH_ESCAPES' not in modes)

    def read_only(self, connection):
        """
        START TRANSACTION READ ONLY: the server refuses a change to a table, also from a function, which the
        check of the text does not see. Not CREATE, DROP and the like, which end the transaction, nor the file of
        SELECT ... INTO OUTFILE: the check refuses them, a user without those privileges stops them.
        """
        cursor = connection.cursor()
        try:
            cursor.execute('START TRANSACTION READ ONLY')
        finally:
            cursor.close()

    def connect(self, host: str, port: int, database: str, username: str, password: str):
        import pymysql
        params = dict(
            host=host,
            port=port,
            database=database,
            user=username,
            password=password
        )
        if self.connect_timeout:
            params['connect_timeout'] = self.connect_timeout
        # connect_timeout covers only the TCP connection: without read_timeout
        # pymysql waits forever, even for the server greeting
        read_timeout = self.query_timeout or self.connect_timeout
        if read_timeout:
            params['read_timeout'] = read_timeout
            params['write_timeout'] = read_timeout
        return pymysql.connect(**params)