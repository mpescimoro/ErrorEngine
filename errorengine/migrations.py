"""
Prepares the internal database at every start. A new one gets its tables, and one of an earlier version gets what it
lacks. One that is too old for that stops ErrorEngine before anything changes.
"""
import logging

from sqlalchemy import inspect, text

from errorengine.models import db, SchemaMigration

logger = logging.getLogger(__name__)

# What the versions up to 2.6.1 changed in the data, by number: a database without these changes must go through that
# version first. A new database records them as done. The next change that columns and indexes cannot make takes number
# 3
BASELINE = {1: 'active errors unique', 2: 'error identity v2'}


def prepare_database():
    """
    Creates the tables, then adds the columns and the indexes that an existing database lacks. The log names each of
    them.
    """
    new_database = not inspect(db.engine).has_table('monitored_queries')
    if not new_database:
        done = (db.session.scalars(db.select(SchemaMigration.number)).all()
                if inspect(db.engine).has_table('schema_migrations') else [])
        if not BASELINE.keys() <= set(done):
            logger.critical("The database is of an older version. Update to 2.6.1 first and start it once, then update "
                            "to this version (docs/installation.md, Updating). Nothing has changed in the database")
            raise SystemExit(1)
    db.create_all()
    if new_database:
        db.session.add_all(SchemaMigration(number=number, name=name) for number, name in BASELINE.items())
        db.session.commit()
    for added in _add_columns() + _add_indexes():
        logger.info(f"Database updated: added {added}")


def _add_columns() -> list:
    """
    Adds the columns of the models that the tables lack, all or none. The rows already there get 0, false or nothing.
    """
    added = []
    with db.engine.begin() as connection:
        for table in db.metadata.sorted_tables:
            existing = {column['name'] for column in inspect(connection).get_columns(table.name)}
            for column in table.columns:
                if column.name not in existing:
                    default = 'DEFAULT 0' if isinstance(column.type, (db.Boolean, db.Integer)) else ''
                    connection.execute(text(f'ALTER TABLE {table.name} ADD {column.name} {column.type} {default}'))
                    added.append(f'column {table.name}.{column.name}')
    return added


def _add_indexes() -> list:
    """Adds the indexes of the models that the tables lack. On a large database this makes the start longer."""
    added = []
    for table in db.metadata.sorted_tables:
        existing = {index['name'] for index in inspect(db.engine).get_indexes(table.name)}
        for index in table.indexes:
            if index.name not in existing:
                index.create(bind=db.engine)
                added.append(f'index {index.name}')
    return added
