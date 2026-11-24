from sqlalchemy import text


_MIGRATION_LOCK_KEY = 732104681029


def acquire_migration_lock(connection) -> bool:
    """Take a session lock, committing SQLAlchemy autobegin before Alembic runs."""
    if connection.dialect.name != "postgresql":
        return False
    connection.execute(text(f"SELECT pg_advisory_lock({_MIGRATION_LOCK_KEY})"))
    # execute() autobegins a transaction. If left open, Alembic treats it as
    # caller-owned and its migration context will not commit the DDL/version.
    connection.commit()
    return True


def release_migration_lock(connection) -> None:
    if connection.dialect.name == "postgresql":
        connection.execute(text(f"SELECT pg_advisory_unlock({_MIGRATION_LOCK_KEY})"))
        connection.commit()
