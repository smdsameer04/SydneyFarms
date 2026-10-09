import json
import logging
import secrets
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from fastapi import APIRouter, BackgroundTasks, Depends, Header, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import and_, case, delete, or_, select, update
from sqlalchemy.orm import Session, joinedload

from app.auth import get_current_user
from app.db.session import get_db
from app.email_service import notify_payment_failure, notify_payment_success
from app.models import (Cart, CartItem, Order, OrderItem, OrderStatus, PaymentStatus,
                        PaymentAttempt, PaymentWebhookEvent, Product, ProductVariant, User)
from app.payments import RazorpayGateway
from app.reservations import release_order_reservation, reservation_is_expired
from app.core.config import get_settings
from app.schemas import OrderOut, ShippingInput

router = APIRouter(prefix="/api/payments", tags=["payments"])
ZERO = Decimal("0.00")
FREE_DELIVERY_AT = Decimal("499.00")
DELIVERY_CHARGE = Decimal("40.00")
logger = logging.getLogger("sydneyfarms.payments")


def amount_matches(value: object, expected: int) -> bool:
    return type(value) is int and value == expected


def reserve_stock(db: Session, product: Product, variant: ProductVariant, quantity: int) -> None:
    reserved = db.execute(update(ProductVariant).where(
        ProductVariant.id == variant.id, ProductVariant.active.is_(True), ProductVariant.stock >= quantity
    ).values(stock=ProductVariant.stock - quantity))
    if reserved.rowcount != 1:
        raise HTTPException(status_code=409, detail=f"Not enough stock for {product.name}")
    db.execute(update(Product).where(Product.id == product.id).values(
        stock=case((Product.stock >= quantity, Product.stock - quantity), else_=0)
    ))


def _link_provider_order(db: Session, order_id: str, provider_order: dict, expected_amount: int,
                         *, cart_snapshot: list[tuple[str, str, int]] | None = None) -> str:
    provider_id = provider_order.get("id")
    if (not provider_id or not amount_matches(provider_order.get("amount"), expected_amount)
            or provider_order.get("currency") != "INR"):
        raise HTTPException(status_code=502, detail="Payment provider returned an invalid order.")

    order = db.scalar(select(Order).where(Order.id == order_id).with_for_update(of=Order))
    if not order or order.payment_status != PaymentStatus.pending or order.order_status != OrderStatus.pending:
        raise HTTPException(status_code=409, detail="Checkout reservation is no longer active. Please retry checkout.")
    if reservation_is_expired(order):
        order = db.scalar(select(Order).where(Order.id == order_id).options(joinedload(Order.items)).with_for_update(of=Order))
        release_order_reservation(db, order)
        db.commit()
        raise HTTPException(status_code=409, detail="Checkout reservation expired. Please retry checkout.")
    if order.payment_order_id:
        raise HTTPException(status_code=409, detail="A payment order is already associated with this checkout.")

    order.payment_order_id = provider_id
    db.add(PaymentAttempt(order_id=order.id, provider_order_id=provider_id, status="pending",
                          expires_at=order.reservation_expires_at))
    if cart_snapshot:
        # Remove only cart lines that still match the checkout snapshot. A cart edit made
        # while the provider request was in flight remains in the customer's cart.
        for item_id, variant_id, quantity in cart_snapshot:
            db.execute(delete(CartItem).where(
                CartItem.id == item_id,
                CartItem.variant_id == variant_id,
                CartItem.quantity == quantity,
            ))
    db.commit()
    return provider_id


def _release_unlinked_checkout(db: Session, order_id: str) -> None:
    """Compensate a failed provider request without holding locks over the request."""
    db.rollback()
    try:
        order = db.scalar(select(Order).where(Order.id == order_id)
                          .options(joinedload(Order.items)).with_for_update(of=Order))
        if order and order.payment_status == PaymentStatus.pending and not order.payment_order_id:
            release_order_reservation(db, order, attempt_status="failed")
            db.commit()
        else:
            db.rollback()
    except Exception as exc:
        db.rollback()
        logger.error("checkout compensation failed order_id=%s error_type=%s", order_id, type(exc).__name__)


def _create_and_link_provider_order(db: Session, gateway: RazorpayGateway, order: Order,
                                    *, receipt: str, cart_snapshot: list[tuple[str, str, int]] | None = None) -> str:
    amount = int(order.total * 100)
    try:
        provider_order = gateway.create_order(amount=amount, receipt=receipt)
        return _link_provider_order(db, order.id, provider_order, amount, cart_snapshot=cart_snapshot)
    except Exception:
        _release_unlinked_checkout(db, order.id)
        raise


class PaymentVerifyInput(BaseModel):
    order_id: str = Field(min_length=36, max_length=36)
    razorpay_order_id: str = Field(min_length=8, max_length=80)
    razorpay_payment_id: str = Field(min_length=8, max_length=80)
    razorpay_signature: str = Field(min_length=64, max_length=128)


class PaymentStartOut(BaseModel):
    order: OrderOut
    key_id: str
    razorpay_order_id: str
    amount: int
    currency: str


def get_gateway() -> RazorpayGateway:
    return RazorpayGateway()


@router.post("/create-order", response_model=PaymentStartOut, status_code=201)
def create_payment_order(payload: ShippingInput, user: User = Depends(get_current_user),
                         db: Session = Depends(get_db), gateway: RazorpayGateway = Depends(get_gateway)):
    gateway.require_credentials()
    # Serialize checkout creation for a customer so concurrent requests cannot turn
    # the same cart into multiple pending orders. This lock is released before HTTP.
    db.scalar(select(User.id).where(User.id == user.id).with_for_update())
    now = datetime.now(timezone.utc)
    active_order = db.scalar(select(Order.id).where(
        Order.user_id == user.id,
        Order.payment_status == PaymentStatus.pending,
        or_(Order.reservation_expires_at > now,
            and_(Order.reservation_expires_at.is_(None),
                 Order.created_at > now - timedelta(minutes=get_settings().payment_reservation_minutes))),
    ).limit(1))
    if active_order:
        raise HTTPException(status_code=409, detail="You already have an active checkout. Continue or retry that order.")

    cart = db.scalar(select(Cart).where(Cart.user_id == user.id).with_for_update(of=Cart))
    if not cart:
        raise HTTPException(status_code=400, detail="Your cart is empty")
    cart_items = db.scalars(select(CartItem).where(CartItem.cart_id == cart.id).options(
        joinedload(CartItem.product), joinedload(CartItem.variant))).all()
    if not cart_items:
        raise HTTPException(status_code=400, detail="Your cart is empty")
    subtotal = ZERO
    order_items = []
    locked = []
    cart_snapshot = [(line.id, line.variant_id, line.quantity) for line in cart_items]
    for line in sorted(cart_items, key=lambda row: row.variant_id):
        variant = db.scalar(select(ProductVariant).where(ProductVariant.id == line.variant_id).with_for_update())
        product = db.get(Product, line.product_id)
        if not variant or not product or not product.active or not variant.active:
            db.rollback()
            raise HTTPException(status_code=409, detail="A product in your cart is no longer available")
        if line.quantity > variant.stock:
            db.rollback()
            raise HTTPException(status_code=409, detail=f"Not enough stock for {product.name}")
        price = variant.price
        line_total = price * line.quantity
        subtotal += line_total
        order_items.append(OrderItem(product_id=product.id, variant_id=variant.id, product_name=product.name,
            weight=variant.weight, quantity=line.quantity, price=price, subtotal=line_total))
        locked.append((line, product, variant))
    delivery = ZERO if subtotal >= FREE_DELIVERY_AT else DELIVERY_CHARGE
    total = subtotal + delivery
    order = Order(user_id=user.id, order_number=f"SF-{secrets.token_hex(5).upper()}", subtotal=subtotal,
        delivery_charge=delivery, total=total, payment_status=PaymentStatus.pending, order_status=OrderStatus.pending,
        reservation_expires_at=datetime.now(timezone.utc) + timedelta(minutes=get_settings().payment_reservation_minutes),
        payment_provider="razorpay", **payload.model_dump())
    order.items = order_items
    db.add(order)
    db.flush()
    try:
        for line, product, variant in locked:
            reserve_stock(db, product, variant, line.quantity)
        db.commit()
    except Exception:
        db.rollback()
        raise

    # The stock reservation and internal order are durable before the network call;
    # the commit above releases all inventory/order locks here.
    provider_id = _create_and_link_provider_order(db, gateway, order,
                                                  receipt=order.order_number,
                                                  cart_snapshot=cart_snapshot)
    result = db.scalar(select(Order).where(Order.id == order.id).options(joinedload(Order.items)))
    return PaymentStartOut(order=result, key_id=gateway.key_id, razorpay_order_id=provider_id,
                           amount=int(total * 100), currency="INR")


@router.post("/retry/{order_id}", response_model=PaymentStartOut)
def retry_payment(order_id: str, user: User = Depends(get_current_user), db: Session = Depends(get_db),
                  gateway: RazorpayGateway = Depends(get_gateway)):
    gateway.require_credentials()
    order = db.scalar(select(Order).where(Order.id == order_id, Order.user_id == user.id).options(joinedload(Order.items)).with_for_update(of=Order))
    if not order:
        raise HTTPException(status_code=404, detail="Order not found")
    if order.payment_status == PaymentStatus.paid:
        raise HTTPException(status_code=409, detail="This order has already been paid")
    if order.payment_status == PaymentStatus.pending and reservation_is_expired(order):
        release_order_reservation(db, order)
    elif order.payment_status == PaymentStatus.pending and order.payment_order_id:
        return PaymentStartOut(order=order, key_id=gateway.key_id, razorpay_order_id=order.payment_order_id,
                               amount=int(order.total * 100), currency="INR")
    elif order.payment_status == PaymentStatus.pending:
        raise HTTPException(status_code=409, detail="Checkout setup is already in progress. Please retry shortly.")
    variants = []
    for item in sorted(order.items, key=lambda row: row.variant_id):
        variant = db.scalar(select(ProductVariant).where(ProductVariant.id == item.variant_id).with_for_update())
        product = db.get(Product, item.product_id)
        if not variant or not product or not variant.active or not product.active:
            raise HTTPException(status_code=409, detail="A product in this order is no longer available")
        if variant.stock < item.quantity:
            raise HTTPException(status_code=409, detail=f"Not enough stock for {product.name}")
        variants.append((variant, product, item.quantity))
    try:
        for variant, product, quantity in variants:
            reserve_stock(db, product, variant, quantity)
        order.payment_status = PaymentStatus.pending
        order.order_status = OrderStatus.pending
        order.reservation_expires_at = datetime.now(timezone.utc) + timedelta(minutes=get_settings().payment_reservation_minutes)
        order.payment_order_id = None
        order.payment_id = None
        db.commit()
    except Exception:
        db.rollback()
        raise
    provider_id = _create_and_link_provider_order(db, gateway, order,
                                                  receipt=f"{order.order_number}-{secrets.token_hex(3)}")
    result = db.scalar(select(Order).where(Order.id == order.id).options(joinedload(Order.items)))
    return PaymentStartOut(order=result, key_id=gateway.key_id, razorpay_order_id=provider_id,
                           amount=int(order.total * 100), currency="INR")


@router.post("/verify")
def verify_payment(payload: PaymentVerifyInput, background_tasks: BackgroundTasks,
                   user: User = Depends(get_current_user),
                   db: Session = Depends(get_db), gateway: RazorpayGateway = Depends(get_gateway)):
    order = db.scalar(select(Order).where(Order.id == payload.order_id, Order.user_id == user.id).with_for_update())
    if not order:
        raise HTTPException(status_code=404, detail="Order not found")
    if payload.razorpay_order_id != order.payment_order_id or order.payment_provider != "razorpay":
        raise HTTPException(status_code=409, detail="Payment does not match this order")
    attempt = db.scalar(select(PaymentAttempt).where(PaymentAttempt.provider_order_id == payload.razorpay_order_id,
                                                      PaymentAttempt.order_id == order.id).with_for_update())
    if not gateway.verify_checkout_signature(order.payment_order_id, payload.razorpay_payment_id, payload.razorpay_signature):
        raise HTTPException(status_code=400, detail="Unable to verify payment signature")
    if order.payment_status == PaymentStatus.paid:
        if order.payment_id == payload.razorpay_payment_id:
            return {"verified": True, "order": OrderOut.model_validate(db.scalar(select(Order).where(Order.id == order.id).options(joinedload(Order.items))))}
        raise HTTPException(status_code=409, detail="This order has already been paid")
    if not attempt or attempt.status != "pending":
        raise HTTPException(status_code=409, detail="This payment attempt is no longer active")
    if reservation_is_expired(order):
        release_order_reservation(db, order)
        db.commit()
        raise HTTPException(status_code=409, detail="This payment reservation expired. Please retry checkout.")
    if order.payment_status != PaymentStatus.pending or order.order_status == OrderStatus.cancelled:
        raise HTTPException(status_code=409, detail="This payment attempt is no longer active. Please retry checkout.")
    payment = gateway.fetch_payment(payload.razorpay_payment_id)
    if payment.get("order_id") != order.payment_order_id or not amount_matches(payment.get("amount"), int(order.total * 100)):
        raise HTTPException(status_code=409, detail="Provider payment details do not match this order")
    if payment.get("status") != "captured":
        raise HTTPException(status_code=409, detail="Payment has not been captured yet")
    existing = db.scalar(select(Order).where(Order.payment_id == payload.razorpay_payment_id))
    if existing and existing.id != order.id:
        raise HTTPException(status_code=409, detail="Payment is already associated with another order")
    order.payment_id = payload.razorpay_payment_id
    order.payment_status = PaymentStatus.paid
    order.paid_at = datetime.now(timezone.utc)
    attempt.payment_id = payload.razorpay_payment_id
    attempt.status = "paid"
    db.commit()
    background_tasks.add_task(notify_payment_success, order.id)
    return {"verified": True, "order": OrderOut.model_validate(db.scalar(select(Order).where(Order.id == order.id).options(joinedload(Order.items))))}


@router.post("/webhook")
async def razorpay_webhook(request: Request, background_tasks: BackgroundTasks,
                           db: Session = Depends(get_db),
                           gateway: RazorpayGateway = Depends(get_gateway),
                           signature: str | None = Header(default=None, alias="X-Razorpay-Signature"),
                           event_id: str | None = Header(default=None, alias="X-Razorpay-Event-Id")):
    body = await request.body()
    if not signature or not gateway.verify_webhook_signature(body, signature):
        raise HTTPException(status_code=400, detail="Invalid webhook signature")
    if not event_id or len(event_id) > 120:
        raise HTTPException(status_code=400, detail="Missing webhook event identifier")
    try:
        data = json.loads(body)
    except (ValueError, TypeError) as exc:
        raise HTTPException(status_code=400, detail="Invalid webhook payload") from exc
    if db.scalar(select(PaymentWebhookEvent).where(PaymentWebhookEvent.provider_event_id == event_id)):
        return {"received": True, "duplicate": True}
    event = data.get("event")
    entity = data.get("payload", {}).get("payment", {}).get("entity", {})
    provider_order_id = entity.get("order_id")
    payment_id = entity.get("id")
    attempt_ref = db.execute(select(PaymentAttempt.id, PaymentAttempt.order_id).where(
        PaymentAttempt.provider_order_id == provider_order_id)).first() if provider_order_id else None
    order = db.scalar(select(Order).where(Order.id == attempt_ref.order_id).options(joinedload(Order.items)).with_for_update(of=Order)) if attempt_ref else None
    attempt = db.scalar(select(PaymentAttempt).where(PaymentAttempt.id == attempt_ref.id).with_for_update()) if attempt_ref else None
    notification_order_id = None
    notification_type = None
    if order and attempt and event in {"payment.captured", "payment.failed"}:
        still_active = (order.payment_status == PaymentStatus.pending and order.order_status != OrderStatus.cancelled
                        and order.payment_order_id == attempt.provider_order_id and not reservation_is_expired(order))
        if event == "payment.captured" and payment_id and entity.get("status") == "captured" and amount_matches(entity.get("amount"), int(order.total * 100)):
            duplicate_payment = db.scalar(select(PaymentAttempt.id).where(PaymentAttempt.payment_id == payment_id, PaymentAttempt.id != attempt.id))
            if attempt.payment_id in {None, payment_id} and not duplicate_payment:
                attempt.payment_id = payment_id
                attempt.status = "paid"
                if order.payment_status != PaymentStatus.paid:
                    if not still_active and order.payment_status == PaymentStatus.pending:
                        release_order_reservation(db, order)
                    order.payment_status = PaymentStatus.paid
                    order.payment_id = payment_id
                    order.paid_at = datetime.now(timezone.utc)
                    if not still_active:
                        order.order_status = OrderStatus.cancelled
                        logger.warning("captured payment arrived after reservation expiry; order remains cancelled for reconciliation order=%s payment=%s", order.order_number, payment_id)
                    else:
                        notification_order_id, notification_type = order.id, "paid"
                elif order.payment_id != payment_id:
                    logger.error("additional captured payment requires refund reconciliation order=%s payment=%s", order.order_number, payment_id)
        elif event == "payment.failed" and attempt.status == "pending":
            attempt.status = "failed"
            if still_active:
                notification_order_id, notification_type = order.id, "failed"
                release_order_reservation(db, order, attempt_status="failed")
    db.add(PaymentWebhookEvent(provider_event_id=event_id))
    try:
        db.commit()
    except Exception:
        db.rollback()
        # A concurrent delivery may have committed the same event first.
        if db.scalar(select(PaymentWebhookEvent).where(PaymentWebhookEvent.provider_event_id == event_id)):
            return {"received": True, "duplicate": True}
        raise HTTPException(status_code=500, detail="Webhook could not be recorded")
    if background_tasks and notification_order_id:
        task = notify_payment_success if notification_type == "paid" else notify_payment_failure
        background_tasks.add_task(task, notification_order_id)
    return {"received": True, "duplicate": False}
