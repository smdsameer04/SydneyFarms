"""Expire pending payment checkouts without managing inventory quantities."""
from datetime import datetime, timedelta, timezone

from sqlalchemy import or_, select
from sqlalchemy.orm import Session, joinedload

from app.models import Order, OrderStatus, PaymentAttempt, PaymentStatus
from app.core.config import get_settings


def as_utc(value: datetime) -> datetime:
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def reservation_expiry(order: Order) -> datetime:
    return as_utc(order.reservation_expires_at or (order.created_at + timedelta(minutes=get_settings().payment_reservation_minutes)))


def reservation_is_expired(order: Order, *, now: datetime | None = None) -> bool:
    return reservation_expiry(order) <= as_utc(now or datetime.now(timezone.utc))


def release_order_reservation(db: Session, order: Order, *, attempt_status: str = "expired") -> bool:
    """Close an unpaid checkout once; inventory is not tracked by the application."""
    if order.payment_status != PaymentStatus.pending:
        return False
    order.payment_status = PaymentStatus.failed
    order.order_status = OrderStatus.cancelled
    if order.payment_order_id:
        attempt = db.scalar(select(PaymentAttempt).where(PaymentAttempt.provider_order_id == order.payment_order_id).with_for_update())
        if attempt and attempt.status == "pending":
            attempt.status = attempt_status
    return True


def expire_due_reservations(db: Session, *, now: datetime | None = None, limit: int = 200) -> int:
    now = as_utc(now or datetime.now(timezone.utc))
    orders = db.scalars(select(Order).where(
        Order.payment_status == PaymentStatus.pending,
        or_(Order.reservation_expires_at.is_(None), Order.reservation_expires_at <= now),
    ).order_by(Order.created_at).limit(limit).with_for_update(of=Order, skip_locked=True).options(joinedload(Order.items))).unique().all()
    expired = 0
    for order in orders:
        if reservation_is_expired(order, now=now):
            if release_order_reservation(db, order):
                expired += 1
    db.commit()
    return expired
