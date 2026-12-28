"""
The database drivers: one line each in REGISTRY. A driver is a module of this folder with its class, which
declares what the form, the documentation and the check of writes need (see DatabaseDriver). Its library is
imported only to connect: a driver whose library is missing stays known, and the pages say what it needs.
"""
import importlib

from flask import current_app

# The type a connection saves: the module of this folder and the class of its driver
REGISTRY = {
    'sqlite': 'sqlite.SQLiteDriver',
    'oracle': 'oracle.OracleDriver',
    'postgres': 'postgres.PostgresDriver',
    'mysql': 'mysql.MySQLDriver',
    'sqlserver': 'sqlserver.SQLServerDriver',
    'as400': 'as400.AS400Driver',
    'ibmi': 'ibmi.IBMiDriver',
}


def _driver_class(path: str):
    module, name = path.rsplit('.', 1)
    return getattr(importlib.import_module(f'.{module}', __name__), name)


ALL_DRIVERS = {db_type: _driver_class(path) for db_type, path in REGISTRY.items()}
DRIVER_LABELS = {db_type: driver.label for db_type, driver in ALL_DRIVERS.items()}
# The drivers whose library is installed: the ones a connection can use
DRIVERS = {db_type: driver for db_type, driver in ALL_DRIVERS.items() if driver.installed()}


def write_keyword(sql: str, db_type: str = None):
    """
    The word that lets the statement change data, as the database of db_type reads it; None for a read query.
    Without a known type, as any database could read it: the first word one of the readings finds.
    """
    if db_type in ALL_DRIVERS:
        return ALL_DRIVERS[db_type].reading.write_keyword(sql)
    return next(filter(None, (driver.reading.write_keyword(sql) for driver in ALL_DRIVERS.values())), None)


def driver_timeouts() -> dict:
    """Connection and query timeouts (seconds) from the app configuration."""
    return {'connect_timeout': current_app.config['DB_CONNECT_TIMEOUT_SECONDS'],
            'query_timeout': current_app.config['DB_QUERY_TIMEOUT_SECONDS']}


def row_limit():
    """Most rows a source may return (MAX_ROWS from the app configuration); None = no limit."""
    return current_app.config['MAX_ROWS'] or None


def get_driver(db_type: str, connect_timeout: float = None, query_timeout: float = None, max_rows: int = None,
               writes: bool = False):
    """An instance of the requested driver; writes: whether its connections may change data."""
    driver_class = ALL_DRIVERS.get(db_type.lower())
    if not driver_class:
        raise ValueError(f"Unknown type of database: {db_type}. The known ones: {', '.join(ALL_DRIVERS)}")
    if db_type.lower() not in DRIVERS:
        raise ValueError(f"The {driver_class.label} driver is not installed: it needs "
                         f"{', '.join(driver_class.needs())} (docs/{driver_class.guide})")
    return driver_class(connect_timeout=connect_timeout, query_timeout=query_timeout, max_rows=max_rows,
                        writes=writes)
