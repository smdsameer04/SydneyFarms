"""Fail startup with safe database/schema diagnostics if migrations did not persist."""
from pathlib import Path

from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import text

from app.db.session import engine


def main() -> None:
    alembic_ini = Path(__file__).resolve().parents[2] / "alembic.ini"
    scripts = ScriptDirectory.from_config(Config(str(alembic_ini)))
    expected_heads = set(scripts.get_heads())

    with engine.connect() as connection:
        database, schema, search_path, products = connection.execute(text(
            "SELECT current_database(), current_schema(), current_schemas(true)::text, "
            "to_regclass('products')::text"
        )).one()
        versions = set(connection.execute(text("SELECT version_num FROM alembic_version")).scalars())

    print(f"Database migration check: database={database} schema={schema} search_path={search_path}")
    print(f"Database migration check: revisions={sorted(versions)} products={products or 'missing'}")
    if versions != expected_heads or products is None:
        raise SystemExit(
            "Database schema verification failed: migration head or products table is missing "
            "from the API connection's active PostgreSQL schema."
        )


if __name__ == "__main__":
    main()
