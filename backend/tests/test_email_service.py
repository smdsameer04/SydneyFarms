from datetime import datetime, timedelta, timezone
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from app import email_service
from app.core.config import Settings
from app.models import (ContactMessage, EmailNotification, Order, OrderItem,
                        OrderStatus, PaymentStatus, User)


def configured_settings():
    return Settings(jwt_secret_key="test-secret-long-enough-for-settings-validation", smtp_host="smtp.example.test",
                    smtp_port=587, smtp_username="test-user", smtp_password="test-password",
                    smtp_from_email="orders@sydneyfarms.example", smtp_from_name="Sydney Farms",
                    admin_notification_email="farm-admin@sydneyfarms.example")


def add_order(db, product_ids, suffix="1001", payment=PaymentStatus.paid):
    user = db.query(User).filter_by(email="customer@example.com").one()
    product_id, variant_id = product_ids
    order = Order(user_id=user.id, order_number=f"SF-{suffix}", subtotal=Decimal("80.00"),
        delivery_charge=Decimal("40.00"), total=Decimal("120.00"), payment_status=payment,
        order_status=OrderStatus.pending, shipping_name=user.name, shipping_phone=user.phone or "12345",
        shipping_email=user.email, address="8 Farm Lane", city="Sydney", state="NSW", postal_code="2000",
        country="Australia", created_at=datetime.now(timezone.utc))
    order.items = [OrderItem(product_id=product_id, variant_id=variant_id, product_name="Fresh Tomatoes",
        weight="500 g", quantity=1, price=Decimal("80.00"), subtotal=Decimal("80.00"))]
    db.add(order)
    db.commit()
    return order


def configure_test_delivery(monkeypatch, db_session, sender):
    settings = configured_settings()
    monkeypatch.setattr(email_service, "get_settings", lambda: settings)
    monkeypatch.setattr(email_service, "SessionLocal", sessionmaker(bind=db_session.get_bind(), expire_on_commit=False))
    monkeypatch.setattr(email_service, "_send_smtp", sender)
    return settings


def test_order_confirmation_payment_failure_status_and_admin_emails_are_branded(monkeypatch, db_session, product_ids):
    sent = []
    configure_test_delivery(monkeypatch, db_session, lambda *args: sent.append(args))
    paid = add_order(db_session, product_ids, "1001", PaymentStatus.paid)
    failed = add_order(db_session, product_ids, "1002", PaymentStatus.failed)
    email_service.notify_payment_success(paid.id)
    email_service.notify_payment_success(paid.id)
    email_service.notify_payment_failure(failed.id)
    email_service.notify_order_status(paid.id, "shipped")
    contact = ContactMessage(name="Jane Customer", email="jane@example.test", phone=None,
        subject="Delivery question", message="Please call after 4pm", status="new")
    db_session.add(contact)
    db_session.commit()
    email_service.notify_contact_admin(contact.id)

    subjects = [message[1] for message in sent]
    assert len(sent) == 5  # paid customer + admin, failed, status, contact
    assert any("Order confirmed" in value for value in subjects)
    assert any("Payment update" in value for value in subjects)
    assert any("Order shipped" in value for value in subjects)
    assert any("Contact message" in value for value in subjects)
    assert all("Sydney Farms" in message[3] and "Freshness You Can Trust" in message[3] for message in sent)
    failure_email = next(message for message in sent if "Payment update" in message[1])
    assert "not successful" in failure_email[3]
    assert "No payment is being reported as successful." in failure_email[3]
    assert "₹120.00" in failure_email[3]
    records = db_session.scalars(select(EmailNotification)).all()
    assert {record.notification_type for record in records} >= {
        "order_confirmation", "admin_paid_order", "payment_failure", "order_status_update", "admin_contact_message"}


def test_email_provider_failure_is_recorded_without_raising(monkeypatch, db_session):
    settings = configured_settings()
    monkeypatch.setattr(email_service, "SessionLocal", sessionmaker(bind=db_session.get_bind(), expire_on_commit=False))
    monkeypatch.setattr(email_service, "_send_smtp", lambda *args: (_ for _ in ()).throw(TimeoutError("private provider details")))
    result = email_service._deliver_once("provider-failure", None, "admin_contact_message", "x@example.test",
        "subject", "text", "html", settings=settings)
    record = db_session.scalar(select(EmailNotification).where(EmailNotification.dedupe_key == "provider-failure"))
    assert result == "failed"
    assert record.status == "failed"
    assert record.error == "TimeoutError"
    assert "private provider details" not in (record.error or "")


def test_missing_smtp_configuration_skips_without_sending(monkeypatch, db_session):
    settings = Settings(jwt_secret_key="test-secret-long-enough-for-settings-validation")
    monkeypatch.setattr(email_service, "SessionLocal", sessionmaker(bind=db_session.get_bind(), expire_on_commit=False))
    called = []
    result = email_service._deliver_once("missing-smtp", None, "order_confirmation", "x@example.test",
        "subject", "text", "html", settings=settings, sender=lambda *args: called.append(args))
    record = db_session.scalar(select(EmailNotification).where(EmailNotification.dedupe_key == "missing-smtp"))
    assert result == "skipped"
    assert record.status == "skipped"
    assert called == []


def test_notification_dedupe_prevents_repeat_smtp_delivery(monkeypatch, db_session):
    settings = configured_settings()
    monkeypatch.setattr(email_service, "SessionLocal", sessionmaker(bind=db_session.get_bind(), expire_on_commit=False))
    sent = []
    sender = lambda *args: sent.append(args)
    for _ in range(2):
        email_service._deliver_once("same-event", None, "order_confirmation", "x@example.test",
            "subject", "text", "html", settings=settings, sender=sender)
    assert len(sent) == 1
    assert db_session.scalars(select(EmailNotification).where(EmailNotification.dedupe_key == "same-event")).all().__len__() == 1


def test_failed_notification_retries_when_due_then_success_is_not_resent(monkeypatch, db_session, product_ids):
    settings = configure_test_delivery(monkeypatch, db_session, lambda *args: None)
    order = add_order(db_session, product_ids, "retry-1")
    sent = []
    attempts = {"count": 0}
    def sender(*args):
        attempts["count"] += 1
        if attempts["count"] == 1:
            raise TimeoutError("temporary relay failure")
        sent.append(args)
    monkeypatch.setattr(email_service, "_send_smtp", sender)
    email_service.notify_payment_failure(order.id)
    record = db_session.scalar(select(EmailNotification).where(EmailNotification.dedupe_key == f"order:{order.id}:payment-failure"))
    assert record.status == "failed" and record.attempt_count == 1 and record.next_attempt_at
    record.next_attempt_at = datetime.now(timezone.utc) - timedelta(seconds=1)
    db_session.commit()
    assert email_service.retry_due_notifications() >= 1
    db_session.refresh(record)
    assert record.status == "sent" and record.attempt_count == 2 and record.next_attempt_at is None
    email_service.notify_payment_failure(order.id)
    assert record.attempt_count == 2


def test_email_retry_stops_at_max_and_permanent_recipient_error(monkeypatch, db_session):
    settings = configured_settings()
    monkeypatch.setattr(email_service, "SessionLocal", sessionmaker(bind=db_session.get_bind(), expire_on_commit=False))
    count = {"calls": 0}
    def sender(*args):
        count["calls"] += 1
        raise TimeoutError("temporary")
    for attempt in range(email_service.MAX_EMAIL_ATTEMPTS):
        result = email_service._deliver_once("bounded-retry", None, "admin_contact_message", "x@example.test",
            "subject", "text", "html", settings=settings, sender=sender)
        assert result == "failed"
        row = db_session.scalar(select(EmailNotification).where(EmailNotification.dedupe_key == "bounded-retry"))
        row.next_attempt_at = datetime.now(timezone.utc) - timedelta(seconds=1)
        db_session.commit()
    assert count["calls"] == email_service.MAX_EMAIL_ATTEMPTS
    assert email_service._deliver_once("bounded-retry", None, "admin_contact_message", "x@example.test",
        "subject", "text", "html", settings=settings, sender=sender) == "max_attempts"
    assert count["calls"] == email_service.MAX_EMAIL_ATTEMPTS


def test_permanent_smtp_recipient_error_is_not_retried(monkeypatch, db_session):
    import smtplib
    settings = configured_settings()
    monkeypatch.setattr(email_service, "SessionLocal", sessionmaker(bind=db_session.get_bind(), expire_on_commit=False))
    def reject(*args):
        raise smtplib.SMTPRecipientsRefused({"x@example.test": (550, b"no such recipient")})
    result = email_service._deliver_once("permanent-recipient", None, "admin_contact_message", "x@example.test",
        "subject", "text", "html", settings=settings, sender=reject)
    row = db_session.scalar(select(EmailNotification).where(EmailNotification.dedupe_key == "permanent-recipient"))
    assert result == "failed" and row.status == "failed"
    assert row.attempt_count == email_service.MAX_EMAIL_ATTEMPTS and row.next_attempt_at is None
