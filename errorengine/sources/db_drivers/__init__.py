"""
The database drivers: one line each in REGISTRY. A driver is a module of this folder with its class, which
declares what the form, the documentation and the check of writes need (see DatabaseDriver). Its library is
imported only to connect: a driver whose library is missing stays known, and is not offered.
"""
import importlib
import logging

from .base import TooManyRows  # noqa: F401 (for the callers: from db_drivers import TooManyRows)

logger = logging.getLogger(__name__)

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
# The drivers whose library is installed: the ones a connection can use
DRIVERS = {db_type: driver for db_type, driver in ALL_DRIVERS.items() if driver.installed()}
DRIVER_LABELS = {db_type: driver.label for db_type, driver in DRIVERS.items()}
for _missing in (driver for db_type, driver in ALL_DRIVERS.items() if db_type not in DRIVERS):
    logger.debug(f"{_missing.label} driver not available (pip install {_missing.package})")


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
    try:
        from flask import current_app
        cfg = current_app.config
    except RuntimeError:  # outside the Flask context: default values
        cfg = {}
    return {
        'connect_timeout': cfg.get('DB_CONNECT_TIMEOUT_SECONDS', 15),
        'query_timeout': cfg.get('DB_QUERY_TIMEOUT_SECONDS', 300),
    }


def row_limit():
    """Most rows a source may return (MAX_ROWS from the app configuration); None = no limit."""
    try:
        from flask import current_app
        limit = current_app.config.get('MAX_ROWS', 10000)
    except RuntimeError:  # outside the Flask context: the default value
        limit = 10000
    return limit or None


def get_driver(db_type: str, connect_timeout: float = None, query_timeout: float = None, max_rows: int = None,
               writes: bool = False):
    """An instance of the requested driver; writes: whether its connections may change data."""
    driver_class = DRIVERS.get(db_type.lower())
    if not driver_class:
        available = ', '.join(DRIVERS.keys())
        raise ValueError(
            f"Driver not supported or not installed: {db_type}. "
            f"Available: {available}"
        )
    return driver_class(connect_timeout=connect_timeout, query_timeout=query_timeout, max_rows=max_rows,
                        writes=writes)
