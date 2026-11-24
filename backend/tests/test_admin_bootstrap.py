import pytest
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session

from app.auth import verify_password
from app.bootstrap_admin import AdminBootstrapError, create_initial_admin
from app.db.session import Base
from app.main import app
from app.models import Role, User


@pytest.fixture()
def bootstrap_db():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False})
    Base.metadata.create_all(engine)
    with Session(engine, expire_on_commit=False) as db:
        yield db
    Base.metadata.drop_all(engine)
    engine.dispose()


def test_initial_admin_is_created_with_hashed_password_and_admin_role(bootstrap_db):
    password = "Strong-Initial-Admin-Password-42!"
    admin = create_initial_admin(
        bootstrap_db,
        name="Sydney Farms Admin",
        email="ADMIN@example.com",
        password=password,
    )

    assert admin.role == Role.admin
    assert admin.email == "admin@example.com"
    assert admin.password_hash != password
    assert verify_password(password, admin.password_hash)
    assert bootstrap_db.scalar(select(func.count()).select_from(User).where(User.role == Role.admin)) == 1


def test_repeated_bootstrap_does_not_create_another_admin(bootstrap_db):
    create_initial_admin(
        bootstrap_db,
        name="First Admin",
        email="first@example.com",
        password="Strong-Initial-Admin-Password-42!",
    )

    with pytest.raises(AdminBootstrapError, match="administrator already exists"):
        create_initial_admin(
            bootstrap_db,
            name="Second Admin",
            email="second@example.com",
            password="Another-Strong-Admin-Password-42!",
        )

    assert bootstrap_db.scalar(select(func.count()).select_from(User).where(User.role == Role.admin)) == 1


def test_existing_customer_cannot_be_promoted_by_bootstrap(bootstrap_db):
    customer = User(
        name="Existing Customer",
        email="Customer@Example.com",
        password_hash="already-hashed",
        role=Role.customer,
    )
    bootstrap_db.add(customer)
    bootstrap_db.commit()

    with pytest.raises(AdminBootstrapError, match="already belongs to an account"):
        create_initial_admin(
            bootstrap_db,
            name="Attempted Promotion",
            email="customer@example.com",
            password="Strong-Initial-Admin-Password-42!",
        )

    bootstrap_db.refresh(customer)
    assert customer.role == Role.customer
    assert bootstrap_db.scalar(select(func.count()).select_from(User).where(User.role == Role.admin)) == 0


def test_public_registration_cannot_assign_admin_role(client):
    csrf = client.get("/api/auth/csrf").json()["csrf_token"]
    response = client.post(
        "/api/auth/register",
        headers={"X-CSRF-Token": csrf},
        json={
            "name": "Attempted Admin",
            "email": "attempted-admin@example.com",
            "password": "CustomerPass123!",
            "role": "admin",
        },
    )

    assert response.status_code == 201
    assert response.json()["user"]["role"] == "customer"


def test_bootstrap_has_no_public_api_route():
    assert not any("bootstrap" in route.path.lower() for route in app.routes)
