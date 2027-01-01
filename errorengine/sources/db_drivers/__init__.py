"""
The database drivers, one line each in REGISTRY. A driver is a module of this folder with a class, which declares what
the form, the documentation and the check of writes need (see DatabaseDriver). Its library is imported only to connect:
a driver whose library is missing is still known, and the pages say what it needs.
"""
import importlib

from flask import current_app

# What a connection saves as its type: the module of this folder, and the class of its driver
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
# The drivers whose library is installed: the ones that a connection can use
DRIVERS = {db_type: driver for db_type, driver in ALL_DRIVERS.items() if driver.installed()}


def driver_timeouts() -> dict:
    """Connection and query timeouts (seconds) from the app configuration."""
    return {'connect_timeout': current_app.config['DB_CONNECT_TIMEOUT_SECONDS'],
            'query_timeout': current_app.config['DB_QUERY_TIMEOUT_SECONDS']}


def row_limit():
    """Most rows a source may return (MAX_ROWS in the app configuration); None = no limit."""
    return current_app.config['MAX_ROWS'] or None


def get_driver(db_type: str, connect_timeout: float, query_timeout: float, max_rows: int = None,
               writes: bool = False):
    """An instance of the driver asked for; writes: whether its connections may change data."""
    driver_class = ALL_DRIVERS.get(db_type)
    if not driver_class:
        raise ValueError(f"Unknown type of database: {db_type}. The known ones: {', '.join(ALL_DRIVERS)}")
    if db_type not in DRIVERS:
        raise ValueError(f"The {driver_class.label} driver is not installed: it needs "
                         f"{', '.join(driver_class.needs())} (docs/{driver_class.guide})")
    return driver_class(connect_timeout=connect_timeout, query_timeout=query_timeout, max_rows=max_rows,
                        writes=writes)
