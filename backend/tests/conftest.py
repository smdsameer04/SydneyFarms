import os
import sys
from collections.abc import Generator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

os.environ.setdefault("JWT_SECRET_KEY", "test-only-signing-key-do-not-use-outside-test-suite")
os.environ.setdefault("APP_ENV", "test")
if os.getenv("RUN_POSTGRES_INTEGRATION") != "1":
    os.environ.setdefault("DATABASE_URL", "sqlite:///./test-unused.db")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.auth import hash_password  # noqa: E402
from app.db.session import Base, get_db  # noqa: E402
from app.main import app  # noqa: E402
from app.models import Category, Product, ProductVariant, Role, User  # noqa: E402


@pytest.fixture()
def db_session() -> Generator:
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    TestingSession = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    Base.metadata.create_all(engine)
    with TestingSession() as session:
        session.add_all([
            Category(name="Vegetables", slug="vegetables", description="Farm vegetables", image="", active=True),
            Category(name="Fruits", slug="fruits", description="Fresh fruits", image="", active=True),
            Category(name="Dairy", slug="dairy", description="Dairy", image="", active=True),
        ])
        customer = User(name="Test Customer", email="customer@example.com", phone="+61000000000", password_hash=hash_password("CustomerPass123!"), role=Role.customer)
        admin = User(name="Test Admin", email="admin@example.com", password_hash=hash_password("AdminPass123!"), role=Role.admin)
        session.add_all([customer, admin])
        session.flush()
        product = Product(name="Fresh Tomatoes", slug="fresh-tomatoes", description="Test farm tomatoes", category="Vegetables", price=80, stock=3, image="https://example.com/tomatoes.jpg", active=True)
        session.add(product)
        session.flush()
        variant = ProductVariant(product_id=product.id, weight="500 g", price=80, stock=3, active=True)
        session.add(variant)
        session.commit()
        yield session
    Base.metadata.drop_all(engine)
    engine.dispose()


@pytest.fixture()
def client(db_session) -> Generator:
    app.state.rate_limiter.clear()
    def override_get_db():
        yield db_session
    app.dependency_overrides[get_db] = override_get_db
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()


@pytest.fixture(autouse=True)
def disable_email_network_in_tests(monkeypatch):
    import app.api.payments as payment_routes
    import app.api.routes as store_routes
    monkeypatch.setattr(payment_routes, "notify_payment_success", lambda *args: None)
    monkeypatch.setattr(payment_routes, "notify_payment_failure", lambda *args: None)
    monkeypatch.setattr(store_routes, "notify_contact_admin", lambda *args: None)
    monkeypatch.setattr(store_routes, "notify_order_status", lambda *args: None)


def csrf_headers(client: TestClient) -> dict[str, str]:
    token = client.get("/api/auth/csrf").json()["csrf_token"]
    return {"X-CSRF-Token": token}


def bearer(client: TestClient, db_session, email="customer@example.com", password="CustomerPass123!") -> dict[str, str]:
    from app.auth import create_access_token
    from app.models import User
    client.cookies.clear()
    response = client.post("/api/auth/login", headers=csrf_headers(client), json={"email": email, "password": password})
    assert response.status_code == 200
    user = db_session.query(User).filter_by(email=email).one()
    token = create_access_token(user)
    client.cookies.clear()
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture()
def customer_headers(client, db_session):
    return bearer(client, db_session)


@pytest.fixture()
def admin_headers(client, db_session):
    return bearer(client, db_session, "admin@example.com", "AdminPass123!")


@pytest.fixture()
def product_ids(db_session):
    product = db_session.query(Product).filter_by(slug="fresh-tomatoes").one()
    variant = db_session.query(ProductVariant).filter_by(product_id=product.id).one()
    return product.id, variant.id
