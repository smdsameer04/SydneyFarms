from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, inspect, text


def test_standard_postgres_urls_select_installed_psycopg_driver():
    from app.db.session import normalize_database_url

    assert normalize_database_url("postgresql://user:pass@host/db") == "postgresql+psycopg://user:pass@host/db"
    assert normalize_database_url("postgres://user:pass@host/db") == "postgresql+psycopg://user:pass@host/db"
    assert normalize_database_url("postgresql+psycopg://user:pass@host/db") == "postgresql+psycopg://user:pass@host/db"


def test_migration_history_has_one_head_and_ini_is_present():
    config = Config("alembic.ini")
    scripts = ScriptDirectory.from_config(config)

    assert config.config_file_name
    assert len(scripts.get_heads()) == 1
    assert scripts.get_current_head() == "c71a2f9d8e40"


def test_upgrade_head_initializes_all_models_and_is_safe_to_retry(tmp_path, monkeypatch):
    from app.core.config import get_settings

    database_file = tmp_path / "migration.sqlite3"
    monkeypatch.setenv("APP_ENV", "test")
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{database_file.as_posix()}")
    monkeypatch.setenv("JWT_SECRET_KEY", "migration-test-secret-value-long-enough")
    get_settings.cache_clear()
    try:
        config = Config("alembic.ini")
        command.upgrade(config, "head")

        engine = create_engine(f"sqlite:///{database_file.as_posix()}")
        expected_tables = {
            "users", "categories", "products", "product_variants", "carts", "cart_items",
            "orders", "order_items", "reviews", "contact_messages", "payment_webhook_events",
            "payment_attempts", "email_notifications", "alembic_version",
        }
        assert expected_tables <= set(inspect(engine).get_table_names())

        # A second deployment/startup must leave the applied schema and data intact.
        with engine.begin() as connection:
            connection.execute(text("INSERT INTO categories (id, name, slug, description, image, active) VALUES ('keep-me', 'Vegetables', 'vegetables', '', '', 1)"))
        command.upgrade(config, "head")
        with engine.connect() as connection:
            assert connection.execute(text("SELECT name FROM categories WHERE id = 'keep-me'")).scalar_one() == "Vegetables"
            assert connection.execute(text("SELECT version_num FROM alembic_version")).scalar_one() == "c71a2f9d8e40"
        engine.dispose()
    finally:
        get_settings.cache_clear()
