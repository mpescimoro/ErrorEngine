"""
Numbered migrations of ErrorEngine's database: the changes that ensure_schema and ensure_indexes cannot make,
as those only add what is missing. Each runs once, in order, at the start, in one transaction with the record
that it ran (the schema_migrations table): a migration that fails leaves the database as it was, and
ErrorEngine does not start. A new database runs them too, on its empty tables.

A migration is written once and then never changed: it works with SQL and the rules of its time, not with the
models, which keep changing. A new one takes the next number, at the end of MIGRATIONS.
"""
import logging

from sqlalchemy import inspect, text

from errorengine.utils import get_utc_now

logger = logging.getLogger(__name__)

# Numbers of migrations that no longer exist: a new database records them as done, so they are not used again,
# and one with tables but without them stops ErrorEngine (database_is_new)
BASELINE = [(1, 'active errors unique'), (2, 'error identity v2')]

# (number, name, function of the session): in order, the last one at the end
MIGRATIONS = []


def database_is_new() -> bool:
    """
    Before db.create_all(): True when the database has no tables yet. One with tables but without the migrations of
    BASELINE stops ErrorEngine here, before anything changes; the log says what to do.
    """
    from errorengine.models import db

    inspector = inspect(db.engine)
    if not inspector.has_table('monitored_queries'):
        return True
    applied = set()
    if inspector.has_table('schema_migrations'):
        with db.engine.connect() as connection:
            applied = set(connection.execute(text('SELECT number FROM schema_migrations')).scalars())
    if not {number for number, _ in BASELINE} <= applied:
        db.engine.dispose()
        logger.critical("The database is of an older version: update to 2.6.1 first and start it once, then to "
                        "this version. The database was left as it was")
        raise SystemExit(1)
    return False


def run_migrations(new_database: bool = False) -> list:
    """
    Runs the migrations not yet applied, in order of number; returns their names ('003 name'). A new database
    first records those of BASELINE.
    """
    from errorengine.models import db, SchemaMigration

    if new_database:
        db.session.add_all(SchemaMigration(number=number, name=name, applied_at=get_utc_now())
                           for number, name in BASELINE)
        db.session.commit()
    applied = {number for (number,) in db.session.query(SchemaMigration.number)}
    done = []
    for number, name, migrate in sorted(MIGRATIONS, key=lambda migration: migration[0]):
        if number in applied:
            continue
        try:
            migrate(db.session)
            db.session.add(SchemaMigration(number=number, name=name, applied_at=get_utc_now()))
            db.session.commit()
        except Exception:
            db.session.rollback()
            logger.error(f"Migration {number:03d} {name} of the database failed: the database is as it was")
            raise
        done.append(f'{number:03d} {name}')
    return done
