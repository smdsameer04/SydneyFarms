"""One-time, operator-run bootstrap for the first production administrator."""

from __future__ import annotations

import getpass
import sys

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from app.auth import hash_password
from app.core.config import get_settings
from app.db.session import SessionLocal
from app.models import Role, User
from app.schemas import UserCreate

_BOOTSTRAP_LOCK_ID = 0x53465941524D53


class AdminBootstrapError(Exception):
    """Expected refusal to create an initial administrator."""


def _acquire_bootstrap_lock(db: Session) -> None:
    dialect = db.get_bind().dialect.name
    if dialect == "postgresql":
        db.execute(text("SELECT pg_advisory_xact_lock(:lock_id)"), {"lock_id": _BOOTSTRAP_LOCK_ID})
    elif dialect == "sqlite":
        db.connection().exec_driver_sql("BEGIN IMMEDIATE")
    else:
        raise AdminBootstrapError("Administrator bootstrap requires PostgreSQL or SQLite")


def create_initial_admin(
    db: Session,
    *,
    name: str,
    email: str,
    password: str,
    phone: str | None = None,
) -> User:
    """Create the sole initial admin, refusing promotion or repeated bootstrap."""
    if len(password) < 12:
        raise AdminBootstrapError("Administrator password must be at least 12 characters")
    try:
        payload = UserCreate(
            name=name.strip(),
            email=email.strip().lower(),
            phone=phone.strip() if phone else None,
            password=password,
        )
    except Exception as exc:
        raise AdminBootstrapError("Administrator name, email, phone, or password is invalid") from exc

    # Expensive password hashing is done before taking the database lock.
    password_hash = hash_password(payload.password)
    try:
        with db.begin():
            _acquire_bootstrap_lock(db)
            existing_admin = db.scalar(select(User.id).where(User.role == Role.admin).limit(1))
            if existing_admin:
                raise AdminBootstrapError("An administrator already exists; no account was changed")
            existing_user = db.scalar(select(User.id).where(func.lower(User.email) == str(payload.email).lower()))
            if existing_user:
                raise AdminBootstrapError("That email already belongs to an account; no account was changed")
            admin = User(
                name=payload.name,
                email=str(payload.email).lower(),
                phone=payload.phone,
                password_hash=password_hash,
                role=Role.admin,
            )
            db.add(admin)
            db.flush()
            db.refresh(admin)
            return admin
    except AdminBootstrapError:
        raise
    except Exception as exc:
        db.rollback()
        # Do not relay DB errors or any input values to the operator.
        raise AdminBootstrapError("Administrator bootstrap failed; no credentials or database details were displayed") from exc


def main() -> int:
    if get_settings().app_env != "production":
        print("Initial administrator bootstrap is available only with APP_ENV=production.", file=sys.stderr)
        return 2

    with SessionLocal() as db:
        if db.scalar(select(User.id).where(User.role == Role.admin).limit(1)):
            print("An administrator already exists; no account was changed.")
            return 0

    print("Create the first Sydney Farms administrator. Password input is hidden.")
    name = input("Administrator name: ").strip()
    email = input("Administrator email: ").strip()
    phone = input("Phone (optional): ").strip()
    password = getpass.getpass("Administrator password (minimum 12 characters): ")
    confirmation = getpass.getpass("Confirm administrator password: ")
    if password != confirmation:
        print("Passwords did not match; no account was created.", file=sys.stderr)
        return 2

    try:
        with SessionLocal() as db:
            admin = create_initial_admin(db, name=name, email=email, phone=phone or None, password=password)
    except AdminBootstrapError as exc:
        print(str(exc), file=sys.stderr)
        return 1

    print(f"Initial administrator created for {admin.email}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
