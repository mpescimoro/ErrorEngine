r"""
Manual check of the connection to IBM i (AS/400) with the JT400 driver.

Not an automated test: run it by hand. It holds no credentials and reads them
from the environment (or asks for them). From the project folder:

    set IBMI_HOST=192.168.x.x
    set IBMI_USER=USER
    set IBMI_LIBRARY=LIBRARY          (optional)
    venv\Scripts\python.exe scripts\check_ibmi.py

On Linux/macOS: export IBMI_HOST=... and python scripts/check_ibmi.py.
The password can be passed with IBMI_PASSWORD; if missing, it is asked without echo.

After the connection it tries the statements of PROBES, as ErrorEngine runs them on a connection that
does not allow writes, without the check of the text. They are safe: QTEMP.PROBE does not exist, so
nothing is written whatever happens.
"""
import getpass
import os
import sys

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE_DIR)

# (statement, writes allowed, SQLSTATE expected, what it shows)
PROBES = [
    ('INSERT INTO QTEMP.PROBE VALUES (1)', False, '42505', 'refused by JT400, before IBM i'),
    ('INSERT INTO QTEMP.PROBE VALUES (1)', True, '42704', 'with writes allowed it reaches IBM i: not found'),
    ('SELECT * FROM FINAL TABLE (INSERT INTO QTEMP.PROBE VALUES (1))', False, '42704',
     'it starts with SELECT, so it reaches IBM i: in ErrorEngine the check of the text stops it'),
    ('CALL QTEMP.PROBE()', False, '42505', 'refused by JT400, before IBM i'),
]


def sqlstate(error) -> str:
    """The SQLSTATE of a JDBC error ('' for any other error)."""
    try:
        return str(error.getSQLState())
    except Exception:
        return ''


def probe(host, user, password, library, sql, writes) -> str:
    """
    The SQLSTATE of the statement on a new connection; 'run' if it ran. execute_query, not run, so the check of
    the text (which run does when writes are off, and which is what these probes exist to justify) does not stop
    the statement before JT400 and IBM i: the connection stays read-only through its JDBC URL.
    """
    from db_drivers.ibmi import IBMiDriver
    driver = IBMiDriver(connect_timeout=15, query_timeout=30, writes=writes)
    connection = driver.open(host, None, library, user, password)
    try:
        driver.execute_query(connection, sql)
        return 'run'
    except Exception as e:
        print(f"    {e}")
        return sqlstate(e)
    finally:
        driver.close(connection)


def main() -> int:
    host = os.environ.get('IBMI_HOST') or input('IBM i host: ').strip()
    user = os.environ.get('IBMI_USER') or input('User: ').strip()
    password = os.environ.get('IBMI_PASSWORD') or getpass.getpass('Password: ')
    library = os.environ.get('IBMI_LIBRARY', '')

    from db_drivers.ibmi import IBMiDriver
    driver = IBMiDriver(connect_timeout=15, query_timeout=30)
    result = driver.test_connection(host, None, library, user, password)
    print(f"{result['status'].upper()}: {result['message']}")
    if result['status'] != 'ok':
        return 1

    unexpected = 0
    for sql, writes, expected, meaning in PROBES:
        print(f"\n{sql} ({'writes allowed' if writes else 'read only'})")
        got = probe(host, user, password, library, sql, writes)
        if got == expected:
            print(f"  OK: SQLSTATE {got}, {meaning}")
        else:
            unexpected += 1
            print(f"  UNEXPECTED: {got or 'no SQLSTATE'} instead of SQLSTATE {expected} ({meaning})")
    print(f"\n{len(PROBES) - unexpected} of {len(PROBES)} as expected")
    return 1 if unexpected else 0


if __name__ == '__main__':
    sys.exit(main())
