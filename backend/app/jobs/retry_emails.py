"""Retry due transactional emails; schedule every five minutes."""
import logging

from app.email_service import retry_due_notifications

logger = logging.getLogger("sydneyfarms.jobs")


def main() -> None:
    attempted = retry_due_notifications()
    logger.info("transactional email retry batch completed count=%s", attempted)


if __name__ == "__main__":
    main()
