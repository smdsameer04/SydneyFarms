import pytest
from pydantic import ValidationError

from app.core.config import Settings


BASE = {
    "app_env": "production",
    "database_url": "postgresql+psycopg://app:secret@db.example.com/farms",
    "jwt_secret_key": "a-production-secret-that-is-over-thirty-two-characters",
    "cors_origins": ["https://shop.example.com"],
    "razorpay_key_id": "rzp_live_dummy_key_id",
    "razorpay_key_secret": "provider-secret",
    "razorpay_webhook_secret": "webhook-secret",
    "smtp_host": "smtp.example.com",
    "smtp_from_email": "orders@example.com",
}


def test_production_configuration_requires_explicit_secure_values():
    assert Settings(_env_file=None, **BASE).app_env == "production"
    with pytest.raises(ValidationError):
        Settings(_env_file=None, **{**BASE, "cors_origins": ["*"]})
    with pytest.raises(ValidationError):
        Settings(_env_file=None, **{key: value for key, value in BASE.items() if key != "database_url"})
    with pytest.raises(ValidationError):
        Settings(_env_file=None, **{**BASE, "database_url": "mysql+pymysql://app:secret@db.example.com/farms"})
    with pytest.raises(ValidationError):
        Settings(_env_file=None, **{**BASE, "cors_origins": ["http://shop.example.com"]})
    with pytest.raises(ValidationError):
        Settings(_env_file=None, **{**BASE, "razorpay_key_id": "rzp_test_key"})
    with pytest.raises(ValidationError):
        Settings(_env_file=None, **{key: value for key, value in BASE.items() if key != "smtp_host"})
    with pytest.raises(ValidationError):
        Settings(_env_file=None, **{**BASE, "smtp_username": "relay-user"})


def test_jwt_algorithm_and_expiry_are_bounded():
    with pytest.raises(ValidationError):
        Settings(_env_file=None, jwt_secret_key="a" * 40, jwt_algorithm="none")
    with pytest.raises(ValidationError):
        Settings(_env_file=None, jwt_secret_key="a" * 40, access_token_expire_minutes=0)


def test_only_supported_app_environments_are_accepted():
    for environment in ("development", "test"):
        assert Settings(_env_file=None, jwt_secret_key="a" * 40, app_env=environment).app_env == environment
    with pytest.raises(ValidationError):
        Settings(_env_file=None, jwt_secret_key="a" * 40, app_env="staging")


def test_app_env_is_required_and_cannot_be_empty(monkeypatch):
    monkeypatch.delenv("APP_ENV", raising=False)
    with pytest.raises(ValidationError) as missing:
        Settings(_env_file=None, jwt_secret_key="a" * 40)
    assert "APP_ENV must be explicitly set" in str(missing.value)
    assert "a" * 40 not in str(missing.value)
    with pytest.raises(ValidationError):
        Settings(_env_file=None, jwt_secret_key="a" * 40, app_env="")


def test_explicit_development_configuration_remains_available():
    settings = Settings(_env_file=None, jwt_secret_key="a" * 40, app_env="development")
    assert settings.app_env == "development"


def test_api_docs_default_to_nonproduction_environments():
    from types import SimpleNamespace
    from app.main import api_docs_enabled_for

    development = SimpleNamespace(app_env="development", api_docs_enabled=None)
    test = SimpleNamespace(app_env="test", api_docs_enabled=None)
    production = SimpleNamespace(app_env="production", api_docs_enabled=None)
    assert api_docs_enabled_for(development) is True
    assert api_docs_enabled_for(test) is True
    assert api_docs_enabled_for(production) is False
    assert api_docs_enabled_for(SimpleNamespace(app_env="production", api_docs_enabled=True)) is True

