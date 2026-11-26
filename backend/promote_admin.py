"""Safely promote one existing Sydney Farms customer account to admin."""

from __future__ import annotations

import getpass
import os
import secrets
import sys

# app.db.session creates its module-level default engine during import. Keep
# that unused engine isolated from any configured local or production database;
# the URL entered below is passed explicitly to make_engine().
os.environ["APP_ENV"] = "test"
os.environ["DATABASE_URL"] = "sqlite:///:memory:"
os.environ["JWT_SECRET_KEY"] = secrets.token_urlsafe(32)

from sqlalchemy import select  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402

from app.db.session import make_engine  # noqa: E402
from app.models import Role, User  # noqa: E402


def main() -> int:
    email = input("Email address of the existing account to promote: ").strip().lower()
    if not email or len(email) > 254 or "@" not in email or any(ch.isspace() for ch in email):
        print("Enter the valid email address used by the existing Sydney Farms account.", file=sys.stderr)
        return 2

    database_url = input("Render External PostgreSQL URL: ").strip()
    if not database_url:
        print("No database URL entered; no account was changed.", file=sys.stderr)
        return 2

    engine = None
    try:
        engine = make_engine(database_url)
        if engine.dialect.name != "postgresql":
            print("The supplied URL is not PostgreSQL; no account was changed.", file=sys.stderr)
            return 2

        user_id: str | None = None
        already_admin = False
        with Session(engine) as session:
            with session.begin():
                user = session.scalar(
                    select(User).where(User.email == email).with_for_update()
                )
                if user is None:
                    print("No existing account matched that email; no account was changed.", file=sys.stderr)
                    return 1
                if user.role == Role.admin:
                    user_id = user.id
                    already_admin = True
                elif user.role == Role.customer:
                    user.role = Role.admin
                    session.flush()
                    user_id = user.id
                else:
                    print("The account has an unsupported role; no account was changed.", file=sys.stderr)
                    return 1

        # Verify in a fresh session after the transaction has committed.
        with Session(engine) as verification_session:
            persisted_role = verification_session.scalar(
                select(User.role).where(User.id == user_id)
            )

        if persisted_role != Role.admin:
            print("Role verification failed; contact your database administrator.", file=sys.stderr)
            return 1

        if already_admin:
            print("That existing account is already an administrator; no change was needed.")
        else:
            print("The existing customer account was promoted to administrator and verified.")
        return 0
    except Exception as exc:
        print(f"Operation failed safely. Error type: {type(exc).__name__}. No credentials displayed.", file=sys.stderr)
        return 1
    finally:
        if engine is not None:
            engine.dispose()


if __name__ == "__main__":
    raise SystemExit(main())
