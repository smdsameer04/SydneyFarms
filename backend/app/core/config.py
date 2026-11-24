from functools import lru_cache
from typing import Annotated, Literal
from urllib.parse import urlsplit

from pydantic import Field, field_validator, model_validator
from decimal import Decimal
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict


class Settings(BaseSettings):
    app_env: Literal["development", "test", "production"]
    database_url: str = "sqlite:///./sydney_farms.db"
    jwt_secret_key: str
    jwt_algorithm: str = "HS256"
    access_token_expire_minutes: int = Field(default=30, gt=0, le=10080)
    cors_origins: list[str] = Field(default_factory=lambda: ["http://localhost:5173", "http://127.0.0.1:5173"])
    payment_reservation_minutes: int = Field(default=15, ge=5, le=60)
    razorpay_key_id: str | None = None
    razorpay_key_secret: str | None = None
    razorpay_webhook_secret: str | None = None
    smtp_host: str | None = None
    smtp_port: int = 587
    smtp_username: str | None = None
    smtp_password: str | None = None
    smtp_from_email: str | None = None
    smtp_from_name: str = "Sydney Farms"
    admin_notification_email: str | None = None
    api_docs_enabled: bool | None = None
    login_rate_limit: int = Field(default=5, ge=1, le=1000)
    login_rate_window_seconds: int = Field(default=900, ge=1, le=86400)
    registration_rate_limit: int = Field(default=5, ge=1, le=1000)
    registration_rate_window_seconds: int = Field(default=3600, ge=1, le=86400)
    contact_rate_limit: int = Field(default=5, ge=1, le=1000)
    contact_rate_window_seconds: int = Field(default=3600, ge=1, le=86400)
    otp_rate_limit: int = Field(default=3, ge=1, le=100)
    otp_rate_window_seconds: int = Field(default=3600, ge=1, le=86400)
    otp_hmac_secret: str | None = None
    twilio_account_sid: str | None = None
    twilio_auth_token: str | None = None
    twilio_from_number: str | None = None
    fresh_anjeer_serviceable_pin_codes: Annotated[list[str], NoDecode] = Field(default_factory=list)
    dried_anjeer_serviceable_pin_codes: Annotated[list[str], NoDecode] = Field(default_factory=list)
    kurnool_city_pin_codes: Annotated[list[str], NoDecode] = Field(default_factory=list)
    dried_delivery_exact_1000: Decimal | None = Field(default=None, ge=0)
    dried_delivery_exact_2000: Decimal | None = Field(default=None, ge=0)
    combined_delivery_exact_1000: Decimal | None = Field(default=None, ge=0)
    combined_delivery_exact_2000: Decimal | None = Field(default=None, ge=0)

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        hide_input_in_errors=True,
    )

    @model_validator(mode="before")
    @classmethod
    def require_explicit_app_env(cls, values: object) -> object:
        if isinstance(values, dict) and not values.get("app_env"):
            raise ValueError("APP_ENV must be explicitly set to development, test, or production")
        return values

    @field_validator("jwt_secret_key")
    @classmethod
    def validate_secret(cls, value: str) -> str:
        if len(value) < 32:
            raise ValueError("JWT_SECRET_KEY must contain at least 32 characters")
        return value

    @field_validator("jwt_algorithm")
    @classmethod
    def pin_jwt_algorithm(cls, value: str) -> str:
        if value != "HS256":
            raise ValueError("JWT_ALGORITHM must be HS256")
        return value

    @field_validator("cors_origins")
    @classmethod
    def reject_wildcard_origins(cls, value: list[str]) -> list[str]:
        if any(origin.strip() == "*" for origin in value):
            raise ValueError("CORS_ORIGINS must list explicit origins")
        return value

    @field_validator("cors_origins", mode="before")
    @classmethod
    def parse_origins(cls, value: object) -> object:
        if isinstance(value, str):
            return [origin.strip() for origin in value.split(",") if origin.strip()]
        return value

    @field_validator("fresh_anjeer_serviceable_pin_codes", "dried_anjeer_serviceable_pin_codes", "kurnool_city_pin_codes", mode="before")
    @classmethod
    def parse_pin_codes(cls, value: object) -> object:
        if value is None or value == "":
            return []
        if isinstance(value, str):
            return [pin.strip() for pin in value.split(",") if pin.strip()]
        return value

    @field_validator("fresh_anjeer_serviceable_pin_codes", "dried_anjeer_serviceable_pin_codes", "kurnool_city_pin_codes")
    @classmethod
    def validate_pin_codes(cls, value: list[str]) -> list[str]:
        normalized = [pin.strip() for pin in value]
        if any(len(pin) != 6 or not pin.isdigit() for pin in normalized):
            raise ValueError("Configured serviceability PIN codes must be six digits")
        return normalized

    @model_validator(mode="after")
    def validate_deployment_configuration(self) -> "Settings":
        production_like = self.app_env == "production"
        if not production_like:
            return self
        if "database_url" not in self.model_fields_set or not self.database_url.startswith(("postgresql://", "postgresql+psycopg://")):
            raise ValueError("DATABASE_URL must explicitly configure PostgreSQL outside development/test")
        if "cors_origins" not in self.model_fields_set or not self.cors_origins:
            raise ValueError("CORS_ORIGINS must explicitly list frontend origins outside development/test")
        for origin in self.cors_origins:
            parsed = urlsplit(origin)
            if parsed.scheme != "https" or not parsed.netloc or parsed.path not in {"", "/"} or parsed.username or parsed.password:
                raise ValueError("Production CORS_ORIGINS must be explicit HTTPS origins without paths or credentials")
        normalized_secret = self.jwt_secret_key.casefold()
        if any(marker in normalized_secret for marker in ("replace-with", "test-only", "example-secret", "change-me")):
            raise ValueError("JWT_SECRET_KEY must be replaced with a production secret")
        if not self.razorpay_key_id or not self.razorpay_key_secret or not self.razorpay_webhook_secret:
            raise ValueError("Razorpay key and webhook configuration is required outside development/test")
        if not self.razorpay_key_id.startswith(("rzp_test_", "rzp_live_")):
            raise ValueError("RAZORPAY_KEY_ID is not a recognized Razorpay key ID")
        if self.app_env.casefold() == "production" and not self.razorpay_key_id.startswith("rzp_live_"):
            raise ValueError("Production requires a live Razorpay key ID")
        if not self.smtp_host or not self.smtp_from_email:
            raise ValueError("SMTP_HOST and SMTP_FROM_EMAIL are required outside development/test")
        if bool(self.smtp_username) != bool(self.smtp_password):
            raise ValueError("SMTP_USERNAME and SMTP_PASSWORD must be configured together")
        if bool(self.twilio_account_sid) != bool(self.twilio_auth_token) or bool(self.twilio_account_sid) != bool(self.twilio_from_number):
            raise ValueError("TWILIO_ACCOUNT_SID, TWILIO_AUTH_TOKEN and TWILIO_FROM_NUMBER must be configured together")
        if self.twilio_account_sid and (not self.otp_hmac_secret or len(self.otp_hmac_secret) < 32):
            raise ValueError("OTP_HMAC_SECRET must contain at least 32 characters when SMS OTP is enabled")
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()
