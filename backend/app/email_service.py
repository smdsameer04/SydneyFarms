"""Best-effort SMTP delivery for transactional Sydney Farms notifications."""
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from email.utils import formataddr
from html import escape
import logging
import smtplib
import ssl
from typing import Callable

from sqlalchemy import or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, joinedload

from app.core.config import Settings, get_settings
from app.db.session import SessionLocal
from app.models import ContactMessage, EmailNotification, Order

logger = logging.getLogger("sydneyfarms.email")
MAX_EMAIL_ATTEMPTS = 5
RETRY_BASE_SECONDS = 300


def _header_value(value: str, limit: int = 240) -> str:
    """Strip control characters before values reach RFC 5322 headers."""
    return "".join(char if char >= " " and char != "\x7f" else " " for char in value).strip()[:limit]


def smtp_is_configured(settings: Settings | None = None) -> bool:
    config = settings or get_settings()
    return bool(config.smtp_host and config.smtp_from_email)


def _send_smtp(recipient: str, subject: str, text_body: str, html_body: str,
               settings: Settings | None = None) -> None:
    config = settings or get_settings()
    if not smtp_is_configured(config):
        raise RuntimeError("SMTPNotConfigured")
    message = EmailMessage()
    message["Subject"] = _header_value(subject)
    message["From"] = formataddr((_header_value(config.smtp_from_name, 100), _header_value(config.smtp_from_email, 254)))
    message["To"] = _header_value(recipient, 254)
    message.set_content(text_body)
    message.add_alternative(html_body, subtype="html")
    context = ssl.create_default_context()
    if config.smtp_port == 465:
        client = smtplib.SMTP_SSL(config.smtp_host, config.smtp_port, timeout=12, context=context)
    else:
        client = smtplib.SMTP(config.smtp_host, config.smtp_port, timeout=12)
    with client as smtp:
        smtp.ehlo()
        if config.smtp_port != 465:
            smtp.starttls(context=context)
            smtp.ehlo()
        if config.smtp_username:
            if not config.smtp_password:
                raise RuntimeError("SMTPAuthenticationNotConfigured")
            smtp.login(config.smtp_username, config.smtp_password)
        smtp.send_message(message)


def _shell(title: str, body: str, settings: Settings) -> tuple[str, str]:
    from_name = settings.smtp_from_name or "Sydney Farms"
    html = f'''<!doctype html><html><body style="margin:0;background:#f3f7f2;font-family:Arial,Helvetica,sans-serif;color:#193c2e">
    <table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="padding:28px 12px;background:#f3f7f2"><tr><td align="center">
    <table role="presentation" width="600" cellspacing="0" cellpadding="0" style="max-width:600px;width:100%;background:#fff;border-radius:16px;overflow:hidden">
    <tr><td style="background:#07583f;padding:22px 28px;color:#fff"><div style="font-size:21px;font-weight:700">{escape(from_name)}</div><div style="font-size:13px;margin-top:4px;color:#d9eee1">Freshness You Can Trust</div></td></tr>
    <tr><td style="padding:28px"><h1 style="font-size:22px;line-height:1.3;margin:0 0 18px;color:#164632">{escape(title)}</h1>{body}</td></tr>
    <tr><td style="padding:16px 28px;background:#f5f8f4;color:#5f7669;font-size:12px">Sydney Farms · Freshness You Can Trust<br/>Questions? Reply to this email.</td></tr>
    </table></td></tr></table></body></html>'''
    return html, title


def _order_content(order: Order, title: str, intro: str, settings: Settings, *, payment_failure: bool = False) -> tuple[str, str, str]:
    safe_items = []
    text_lines = []
    for item in order.items:
        name = escape(item.product_name)
        weight = escape(item.weight)
        line_total = item.subtotal
        safe_items.append(f'<tr><td style="padding:10px 0;border-bottom:1px solid #e8eee8">{name}<br/><small style="color:#718378">{weight} · Qty {item.quantity}</small></td><td align="right" style="padding:10px 0;border-bottom:1px solid #e8eee8">₹{line_total:,.2f}</td></tr>')
        text_lines.append(f"{item.product_name} ({item.weight}) × {item.quantity}: ₹{line_total:,.2f}")
    order_date = order.created_at.strftime("%d %b %Y, %H:%M UTC") if order.created_at else ""
    intro_html = f'<p style="font-size:15px;line-height:1.6;margin:0 0 18px">{escape(intro)}</p>'
    address_html = f'<p style="font-size:14px;line-height:1.6;margin:18px 0 0"><b>Delivery details</b><br/>{escape(order.shipping_name)}<br/>{escape(order.address)}, {escape(order.city)}, {escape(order.state)} {escape(order.postal_code)}<br/>{escape(order.country)} · {escape(order.shipping_phone)}</p>'
    payment_line = "Payment status: failed" if payment_failure else f"Payment status: {escape(order.payment_status.value if hasattr(order.payment_status, 'value') else str(order.payment_status))}"
    table = '<table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="border-collapse:collapse">' + "".join(safe_items) + f'<tr><td style="padding:14px 0;font-weight:bold">Order total</td><td align="right" style="padding:14px 0;font-weight:bold;color:#087653">₹{order.total:,.2f}</td></tr></table>'
    details = f'<p style="font-size:14px;line-height:1.7;color:#486356"><b>Order</b> {escape(order.order_number)}<br/><b>Date</b> {escape(order_date)}<br/><b>{payment_line}</b><br/><b>Order status</b> {escape(order.order_status.value if hasattr(order.order_status, "value") else str(order.order_status))}</p>'
    failure = '<p style="padding:12px 14px;background:#fff5ef;border-radius:8px;color:#7a321e">We could not confirm a successful payment. No payment is being reported as successful. You can retry from your saved order in Sydney Farms.</p>' if payment_failure else ""
    body = intro_html + details + failure + table + address_html
    full_html, _ = _shell(title, body, settings)
    text = f"{settings.smtp_from_name}\nFreshness You Can Trust\n\n{intro}\n\nOrder: {order.order_number}\nDate: {order_date}\n{payment_line}\nOrder status: {order.order_status}\n\n" + "\n".join(text_lines) + f"\n\nOrder total: ₹{order.total:,.2f}\nDeliver to: {order.shipping_name}, {order.address}, {order.city}, {order.state} {order.postal_code}, {order.country}\nPhone: {order.shipping_phone}"
    return full_html, text, order.shipping_email


def _deliver_once(dedupe_key: str, order_id: str | None, notification_type: str, recipient: str,
                  subject: str, text_body: str, html_body: str, *,
                  session_factory: Callable[[], Session] | None = None,
                  sender: Callable[..., None] | None = None,
                  settings: Settings | None = None) -> str:
    config = settings or get_settings()
    factory = session_factory or SessionLocal
    send = sender or _send_smtp
    with factory() as db:
        record = db.scalar(select(EmailNotification).where(EmailNotification.dedupe_key == dedupe_key).with_for_update())
        if record is None:
            record = EmailNotification(dedupe_key=dedupe_key, order_id=order_id, recipient=recipient,
                                       notification_type=notification_type, status="pending")
            db.add(record)
            try:
                db.commit()
                db.refresh(record)
            except IntegrityError:
                db.rollback()
                record = db.scalar(select(EmailNotification).where(EmailNotification.dedupe_key == dedupe_key).with_for_update())
            except Exception as exc:
                db.rollback()
                logger.warning("Could not record transactional email status: type=%s error=%s", notification_type, type(exc).__name__)
                return "failed"
        if record is None:
            return "failed"
        if record.status in {"sent", "skipped"}:
            return "duplicate" if record.status == "sent" else "skipped"
        if record.attempt_count >= MAX_EMAIL_ATTEMPTS:
            return "max_attempts"
        if record.next_attempt_at and _as_utc(record.next_attempt_at) > datetime.now(timezone.utc):
            return "deferred"
        if not smtp_is_configured(config):
            record.status = "skipped"
            record.error = "SMTPNotConfigured"
            try:
                db.commit()
            except Exception as exc:
                db.rollback()
                logger.warning("Could not record skipped email status: type=%s error=%s",
                               notification_type, type(exc).__name__)
            return "skipped"
        record.status = "pending"
        record.attempt_count += 1
        # Acts as a lease so overlapping schedulers cannot send the same message concurrently.
        record.next_attempt_at = datetime.now(timezone.utc) + timedelta(minutes=15)
        try:
            db.commit()
        except Exception as exc:
            db.rollback()
            logger.warning("Could not begin transactional email attempt: type=%s error=%s", notification_type, type(exc).__name__)
            return "failed"
        try:
            send(recipient, subject, text_body, html_body, config)
            record.status = "sent"
            record.sent_at = datetime.now(timezone.utc)
            record.next_attempt_at = None
            try:
                db.commit()
            except Exception as exc:
                db.rollback()
                logger.warning("Email sent but delivery status could not be saved: type=%s error=%s",
                               notification_type, type(exc).__name__)
            return "sent"
        except Exception as exc:  # Delivery must never change the order result.
            record.status = "failed"
            record.error = type(exc).__name__[:120]
            permanent = isinstance(exc, (ValueError, smtplib.SMTPRecipientsRefused)) or (
                isinstance(exc, smtplib.SMTPResponseException) and 500 <= exc.smtp_code < 600)
            if permanent:
                record.attempt_count = MAX_EMAIL_ATTEMPTS
                record.next_attempt_at = None
            elif record.attempt_count < MAX_EMAIL_ATTEMPTS:
                record.next_attempt_at = datetime.now(timezone.utc) + timedelta(seconds=RETRY_BASE_SECONDS * (2 ** (record.attempt_count - 1)))
            else:
                record.next_attempt_at = None
            try:
                db.commit()
            except Exception as db_exc:
                db.rollback()
                logger.warning("Could not record email failure: type=%s error=%s",
                               notification_type, type(db_exc).__name__)
            logger.warning("Transactional email delivery failed: type=%s dedupe_key=%s error=%s",
                           notification_type, dedupe_key, type(exc).__name__)
            return "failed"


def _as_utc(value: datetime) -> datetime:
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def _load_order(order_id: str) -> Order | None:
    with SessionLocal() as db:
        order = db.scalar(select(Order).where(Order.id == order_id).options(joinedload(Order.items)))
        if not order:
            return None
        db.expunge(order)
        return order


def notify_payment_success(order_id: str) -> None:
    order = _load_order(order_id)
    if not order:
        return
    settings = get_settings()
    html, text, recipient = _order_content(order, "Your Sydney Farms order is confirmed", "Thank you. Your payment was verified and your order is confirmed.", settings)
    _deliver_once(f"order:{order.id}:confirmation", order.id, "order_confirmation", recipient,
                  f"Order confirmed · {order.order_number}", text, html, settings=settings)
    if settings.admin_notification_email:
        _deliver_once(f"order:{order.id}:admin-paid", order.id, "admin_paid_order", settings.admin_notification_email,
                      f"New paid order · {order.order_number}", text, html, settings=settings)


def notify_payment_failure(order_id: str) -> None:
    order = _load_order(order_id)
    if not order:
        return
    settings = get_settings()
    html, text, recipient = _order_content(order, "Payment was not successful", "There was an unsuccessful payment attempt for your Sydney Farms order.", settings, payment_failure=True)
    _deliver_once(f"order:{order.id}:payment-failure", order.id, "payment_failure", recipient,
                  f"Payment update · {order.order_number}", text, html, settings=settings)


def notify_order_status(order_id: str, status: str) -> None:
    order = _load_order(order_id)
    if not order:
        return
    settings = get_settings()
    labels = {"pending": "Order placed", "confirmed": "Order confirmed", "preparing": "Order preparation", "packed": "Order packed", "shipped": "Order shipped", "delivered": "Order delivered", "cancelled": "Order cancelled"}
    label = labels.get(status)
    if not label:
        return
    html, text, recipient = _order_content(order, label, f"Your order status has been updated to {label.lower()}.", settings)
    _deliver_once(f"order:{order.id}:status:{status}", order.id, "order_status_update", recipient,
                  f"{label} · {order.order_number}", text, html, settings=settings)


def notify_contact_admin(contact_id: str) -> None:
    settings = get_settings()
    recipient = settings.admin_notification_email
    if not recipient:
        return
    with SessionLocal() as db:
        contact = db.get(ContactMessage, contact_id)
        if not contact:
            return
        name, email = escape(contact.name), escape(contact.email)
        subject_line = escape(contact.subject)
        message = escape(contact.message).replace("\n", "<br/>")
        html, _ = _shell("New Sydney Farms contact message", f'<p><b>From:</b> {name} &lt;{email}&gt;</p><p><b>Subject:</b> {subject_line}</p><p style="line-height:1.6">{message}</p>', settings)
        text = f"New contact message\nFrom: {contact.name} <{contact.email}>\nSubject: {contact.subject}\n\n{contact.message}"
        dedupe_key = f"contact:{contact.id}:admin-notification"
        order_id = None
    _deliver_once(dedupe_key, order_id, "admin_contact_message", recipient,
                  f"Contact message · {_header_value(contact.subject)}", text, html, settings=settings)


def retry_due_notifications(*, limit: int = 100, now: datetime | None = None) -> int:
    """Retry due failures and recover sends stranded in pending after a worker crash."""
    current = _as_utc(now or datetime.now(timezone.utc))
    stale = current - timedelta(minutes=15)
    with SessionLocal() as db:
        rows = db.scalars(select(EmailNotification).where(
            EmailNotification.attempt_count < MAX_EMAIL_ATTEMPTS,
            or_(
                (EmailNotification.status == "failed") & or_(EmailNotification.next_attempt_at.is_(None), EmailNotification.next_attempt_at <= current),
                (EmailNotification.status == "pending") & or_(
                    EmailNotification.next_attempt_at <= current,
                    EmailNotification.next_attempt_at.is_(None) & (EmailNotification.created_at <= stale),
                ),
            ),
        ).order_by(EmailNotification.created_at).limit(limit)).all()
        work = [(row.dedupe_key, row.order_id, row.notification_type) for row in rows]
    attempted = 0
    for dedupe_key, order_id, notification_type in work:
        if notification_type in {"order_confirmation", "admin_paid_order"} and order_id:
            notify_payment_success(order_id)
        elif notification_type == "payment_failure" and order_id:
            notify_payment_failure(order_id)
        elif notification_type == "order_status_update" and order_id:
            notify_order_status(order_id, dedupe_key.rsplit(":", 1)[-1])
        elif notification_type == "admin_contact_message":
            parts = dedupe_key.split(":")
            if len(parts) > 2 and parts[0] == "contact":
                notify_contact_admin(parts[1])
        attempted += 1
    return attempted
