"""Expire overdue reservations; schedule every minute with the deployment scheduler."""
import logging

from app.db.session import SessionLocal
from app.reservations import expire_due_reservations

logger = logging.getLogger("sydneyfarms.jobs")


def main() -> None:
    with SessionLocal() as db:
        count = expire_due_reservations(db)
    logger.info("expired payment reservations count=%s", count)


if __name__ == "__main__":
    main()
