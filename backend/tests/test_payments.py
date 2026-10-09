import hashlib
import hmac
import json
from fastapi import HTTPException

from app.api.payments import get_gateway


def test_amount_match_requires_exact_integer_minor_units():
    from app.api.payments import amount_matches
    assert amount_matches(12000, 12000)
    assert not amount_matches("12000", 12000)
    assert not amount_matches(12000.9, 12000)


class FakeGateway:
    key_id = "rzp_test_public_key"
    secret = "rzp_test_secret"
    webhook_secret = "webhook_test_secret"

    def require_credentials(self):
        return None

    def create_order(self, amount, receipt):
        self.amount = amount
        self.receipt = receipt
        self.order_count = getattr(self, "order_count", 0) + 1
        self.order_id = f"order_test_{self.order_count:06d}"
        return {"id": self.order_id, "amount": amount, "currency": "INR"}

    def verify_checkout_signature(self, order_id, payment_id, signature):
        expected = hmac.new(self.secret.encode(), f"{order_id}|{payment_id}".encode(), hashlib.sha256).hexdigest()
        return hmac.compare_digest(expected, signature)

    def fetch_payment(self, payment_id):
        return {"id": payment_id, "order_id": self.order_id, "amount": self.amount, "status": "captured"}

    def verify_webhook_signature(self, body, signature):
        expected = hmac.new(self.webhook_secret.encode(), body, hashlib.sha256).hexdigest()
        return hmac.compare_digest(expected, signature)


def setup_gateway(app):
    gateway = FakeGateway()
    app.dependency_overrides[get_gateway] = lambda: gateway
    return gateway


def shipping():
    return {"shipping_name": "Test Customer", "shipping_phone": "+61000000000", "shipping_email": "customer@example.com",
            "address": "1 Farm Road", "city": "Sydney", "state": "NSW", "postal_code": "2000", "country": "Australia"}


def signature(gateway, order_id, payment_id):
    return hmac.new(gateway.secret.encode(), f"{order_id}|{payment_id}".encode(), hashlib.sha256).hexdigest()


def test_payment_creation_uses_database_prices_and_requires_auth(client, customer_headers, product_ids, db_session):
    product_id, variant_id = product_ids
    assert client.post("/api/payments/create-order", json=shipping()).status_code == 401
    client.post("/api/cart/items", headers=customer_headers, json={"product_id": product_id, "variant_id": variant_id, "quantity": 2, "price": 0.01})
    gateway = setup_gateway(client.app)
    create_order = gateway.create_order

    def assert_reservation_committed_before_provider_call(amount, receipt):
        from app.models import ProductVariant
        assert not db_session.in_transaction()
        db_session.expire_all()
        assert db_session.get(ProductVariant, variant_id).stock == 1
        return create_order(amount, receipt)

    gateway.create_order = assert_reservation_committed_before_provider_call
    response = client.post("/api/payments/create-order", headers=customer_headers, json=shipping())
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["amount"] == gateway.amount == 20000
    assert body["order"]["subtotal"] == "160.00"
    assert body["order"]["payment_status"] == "pending"
    assert body["key_id"] == gateway.key_id
    assert body["order"]["reservation_expires_at"]
    product = client.get(f"/api/products/{product_id}").json()
    assert product["variants"][0]["stock"] == 1
    assert client.get("/api/cart", headers=customer_headers).json()["items"] == []
    duplicate = client.post("/api/payments/create-order", headers=customer_headers, json=shipping())
    assert duplicate.status_code == 409
    assert len(client.get("/api/orders", headers=customer_headers).json()) == 1


def test_provider_order_creation_failure_releases_stock_and_preserves_cart(client, customer_headers, product_ids, db_session):
    from app.models import Order, Product, ProductVariant

    product_id, variant_id = product_ids
    client.post("/api/cart/items", headers=customer_headers,
                json={"product_id": product_id, "variant_id": variant_id, "quantity": 2})

    class FailingGateway:
        def require_credentials(self):
            return None

        def create_order(self, amount, receipt):
            assert not db_session.in_transaction()
            raise HTTPException(status_code=502, detail="Payment provider could not create the payment order.")

    client.app.dependency_overrides[get_gateway] = FailingGateway
    response = client.post("/api/payments/create-order", headers=customer_headers, json=shipping())
    assert response.status_code == 502
    db_session.expire_all()
    order = db_session.query(Order).one()
    assert order.payment_status.value == "failed"
    assert order.order_status.value == "cancelled"
    assert db_session.get(ProductVariant, variant_id).stock == 3
    assert db_session.get(Product, product_id).stock == 3
    assert client.get("/api/cart", headers=customer_headers).json()["items"][0]["quantity"] == 2


def test_concurrent_checkout_stock_reservations_cannot_oversell(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from app.db.session import Base
    from app.models import Product, ProductVariant
    from app.api.payments import reserve_stock

    engine = create_engine(f"sqlite:///{tmp_path / 'parallel-checkout.db'}",
                           connect_args={"check_same_thread": False, "timeout": 10})
    Base.metadata.create_all(engine)
    sessions = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    with sessions.begin() as session:
        product = Product(name="Limited harvest", slug="limited-harvest", description="", category="Vegetables",
                          price=1, stock=1, image="", active=True)
        session.add(product)
        session.flush()
        variant = ProductVariant(product_id=product.id, weight="one", price=1, stock=1, active=True)
        session.add(variant)
        session.flush()
        product_id, variant_id = product.id, variant.id

    start = Barrier(2)

    def reserve_one():
        product_stub = Product(id=product_id, name="Limited harvest")
        variant_stub = ProductVariant(id=variant_id, active=True)
        start.wait(timeout=5)
        with sessions() as session:
            try:
                reserve_stock(session, product_stub, variant_stub, 1)
                session.commit()
                return True
            except HTTPException as exc:
                session.rollback()
                assert exc.status_code == 409
                return False

    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = [future.result(timeout=15) for future in (pool.submit(reserve_one), pool.submit(reserve_one))]
        assert sorted(results) == [False, True]
        with sessions() as session:
            assert session.get(ProductVariant, variant_id).stock == 0
            assert session.get(Product, product_id).stock == 0
    finally:
        Base.metadata.drop_all(engine)
        engine.dispose()


def test_payment_creation_rejects_empty_cart(client, customer_headers):
    setup_gateway(client.app)
    assert client.post("/api/payments/create-order", headers=customer_headers, json=shipping()).status_code == 400


def test_payment_creation_without_credentials_does_not_create_an_order(client, customer_headers, product_ids):
    class UnconfiguredGateway:
        def require_credentials(self):
            raise HTTPException(status_code=503, detail="Online payment is not configured. Please contact Sydney Farms.")
    product_id, variant_id = product_ids
    client.post("/api/cart/items", headers=customer_headers, json={"product_id": product_id, "variant_id": variant_id, "quantity": 1})
    client.app.dependency_overrides[get_gateway] = UnconfiguredGateway
    result = client.post("/api/payments/create-order", headers=customer_headers, json=shipping())
    assert result.status_code == 503
    assert result.json()["detail"].startswith("Online payment is not configured")


def test_payment_creation_rejects_stock_changed_after_cart(client, customer_headers, product_ids, db_session):
    product_id, variant_id = product_ids
    client.post("/api/cart/items", headers=customer_headers, json={"product_id": product_id, "variant_id": variant_id, "quantity": 2})
    from app.models import ProductVariant
    variant = db_session.get(ProductVariant, variant_id)
    variant.stock = 1
    db_session.commit()
    setup_gateway(client.app)
    assert client.post("/api/payments/create-order", headers=customer_headers, json=shipping()).status_code == 409


def create_pending(client, customer_headers, product_ids, quantity=1):
    product_id, variant_id = product_ids
    client.post("/api/cart/items", headers=customer_headers, json={"product_id": product_id, "variant_id": variant_id, "quantity": quantity})
    gateway = setup_gateway(client.app)
    response = client.post("/api/payments/create-order", headers=customer_headers, json=shipping())
    assert response.status_code == 201, response.text
    return gateway, response.json()


def test_payment_verification_and_duplicate_are_idempotent(client, customer_headers, product_ids):
    gateway, created = create_pending(client, customer_headers, product_ids)
    payment_id = "pay_test_123456"
    payload = {"order_id": created["order"]["id"], "razorpay_order_id": created["razorpay_order_id"],
               "razorpay_payment_id": payment_id, "razorpay_signature": signature(gateway, created["razorpay_order_id"], payment_id)}
    first = client.post("/api/payments/verify", headers=customer_headers, json=payload)
    second = client.post("/api/payments/verify", headers=customer_headers, json=payload)
    assert first.status_code == second.status_code == 200
    assert first.json()["order"]["payment_status"] == "paid"
    assert second.json()["order"]["payment_id"] == payment_id
    assert client.get("/api/orders", headers=customer_headers).json()[0]["payment_status"] == "paid"


def test_invalid_signature_and_order_payment_mapping_are_rejected(client, customer_headers, product_ids):
    gateway, created = create_pending(client, customer_headers, product_ids)
    payload = {"order_id": created["order"]["id"], "razorpay_order_id": created["razorpay_order_id"],
               "razorpay_payment_id": "pay_test_654321", "razorpay_signature": "0" * 64}
    assert client.post("/api/payments/verify", headers=customer_headers, json=payload).status_code == 400
    payload["razorpay_signature"] = signature(gateway, created["razorpay_order_id"], payload["razorpay_payment_id"])
    payload["razorpay_order_id"] = "order_other_123456"
    assert client.post("/api/payments/verify", headers=customer_headers, json=payload).status_code == 409


def test_payment_order_is_user_scoped(client, customer_headers, product_ids, db_session):
    _, created = create_pending(client, customer_headers, product_ids)
    from conftest import bearer, csrf_headers
    client.post("/api/auth/register", headers=csrf_headers(client), json={"name": "Other", "email": "payer@example.com", "password": "OtherPassword123"})
    client.cookies.clear()
    other = bearer(client, db_session, "payer@example.com", "OtherPassword123")
    assert client.post("/api/payments/verify", headers=other, json={
        "order_id": created["order"]["id"], "razorpay_order_id": created["razorpay_order_id"],
        "razorpay_payment_id": "pay_test_234567", "razorpay_signature": "0" * 64,
    }).status_code == 404


def test_verified_failure_webhook_is_idempotent_and_releases_reserved_stock(client, customer_headers, product_ids, db_session):
    from app.models import ProductVariant
    gateway, created = create_pending(client, customer_headers, product_ids, quantity=2)
    body = json.dumps({"event": "payment.failed", "payload": {"payment": {"entity": {
        "id": "pay_failed_123456", "order_id": created["razorpay_order_id"], "status": "failed", "amount": created["amount"]}}}}).encode()
    sig = hmac.new(gateway.webhook_secret.encode(), body, hashlib.sha256).hexdigest()
    headers = {"X-Razorpay-Signature": sig, "X-Razorpay-Event-Id": "evt_failed_123456"}
    failed = client.post("/api/payments/webhook", content=body, headers=headers)
    replay = client.post("/api/payments/webhook", content=body, headers=headers)
    assert failed.status_code == replay.status_code == 200
    assert replay.json()["duplicate"] is True
    order = client.get("/api/orders", headers=customer_headers).json()[0]
    assert order["payment_status"] == "failed" and order["order_status"] == "cancelled"
    late_payment_id = "pay_late_123456"
    late_callback = {"order_id": order["id"], "razorpay_order_id": created["razorpay_order_id"],
        "razorpay_payment_id": late_payment_id,
        "razorpay_signature": signature(gateway, created["razorpay_order_id"], late_payment_id)}
    assert client.post("/api/payments/verify", headers=customer_headers, json=late_callback).status_code == 409
    db_session.expire_all()
    assert db_session.get(ProductVariant, product_ids[1]).stock == 3


def test_expired_reservation_is_released_once_and_cannot_be_revived(client, customer_headers, product_ids, db_session):
    from datetime import datetime, timedelta, timezone
    from app.models import Order, ProductVariant
    from app.reservations import expire_due_reservations
    gateway, created = create_pending(client, customer_headers, product_ids, quantity=2)
    order = db_session.get(Order, created["order"]["id"])
    order.reservation_expires_at = datetime.now(timezone.utc) - timedelta(minutes=1)
    db_session.commit()
    assert expire_due_reservations(db_session) == 1
    assert expire_due_reservations(db_session) == 0
    expired = client.get("/api/orders", headers=customer_headers).json()[0]
    assert expired["payment_status"] == "failed" and expired["order_status"] == "cancelled"
    db_session.expire_all()
    assert db_session.get(ProductVariant, product_ids[1]).stock == 3
    late_id = "pay_expired_12345"
    assert client.post("/api/payments/verify", headers=customer_headers, json={
        "order_id": expired["id"], "razorpay_order_id": created["razorpay_order_id"],
        "razorpay_payment_id": late_id, "razorpay_signature": signature(FakeGateway(), created["razorpay_order_id"], late_id),
    }).status_code == 409
    captured = json.dumps({"event": "payment.captured", "payload": {"payment": {"entity": {
        "id": late_id, "order_id": created["razorpay_order_id"], "status": "captured", "amount": created["amount"]}}}}).encode()
    captured_signature = hmac.new(gateway.webhook_secret.encode(), captured, hashlib.sha256).hexdigest()
    result = client.post("/api/payments/webhook", content=captured, headers={
        "X-Razorpay-Signature": captured_signature, "X-Razorpay-Event-Id": "evt-late-capture-123"})
    assert result.status_code == 200
    updated = client.get("/api/orders", headers=customer_headers).json()[0]
    assert updated["payment_status"] == "paid" and updated["order_status"] == "cancelled"
    assert db_session.get(ProductVariant, product_ids[1]).stock == 3


def test_expired_reservation_is_released_even_if_order_status_was_changed(client, customer_headers, product_ids, db_session):
    from datetime import datetime, timedelta, timezone
    from app.models import Order, Product, ProductVariant
    from app.reservations import expire_due_reservations

    _, created = create_pending(client, customer_headers, product_ids, quantity=2)
    order = db_session.get(Order, created["order"]["id"])
    order.order_status = "shipped"  # Simulate a pre-fix/corrupted fulfillment status.
    order.reservation_expires_at = datetime.now(timezone.utc) - timedelta(minutes=1)
    db_session.commit()

    assert expire_due_reservations(db_session) == 1
    assert expire_due_reservations(db_session) == 0
    db_session.expire_all()
    expired = db_session.get(Order, order.id)
    assert expired.payment_status.value == "failed"
    assert expired.order_status.value == "cancelled"
    assert db_session.get(ProductVariant, product_ids[1]).stock == 3
    assert db_session.get(Product, product_ids[0]).stock == 3


def test_paid_order_is_not_expired_or_restocked(client, customer_headers, product_ids, db_session):
    from datetime import datetime, timedelta, timezone
    from app.models import Order, OrderStatus, PaymentStatus, ProductVariant
    from app.reservations import expire_due_reservations

    gateway, created = create_pending(client, customer_headers, product_ids, quantity=2)
    order_id = created["order"]["id"]
    payment_id = "pay_paid_expiry_123"
    verified = client.post("/api/payments/verify", headers=customer_headers, json={
        "order_id": order_id,
        "razorpay_order_id": created["razorpay_order_id"],
        "razorpay_payment_id": payment_id,
        "razorpay_signature": signature(gateway, created["razorpay_order_id"], payment_id),
    })
    assert verified.status_code == 200

    order = db_session.get(Order, order_id)
    order.order_status = OrderStatus.confirmed
    order.reservation_expires_at = datetime.now(timezone.utc) - timedelta(minutes=1)
    db_session.commit()

    assert expire_due_reservations(db_session) == 0
    db_session.expire_all()
    order = db_session.get(Order, order_id)
    assert order.payment_status == PaymentStatus.paid
    assert order.order_status == OrderStatus.confirmed
    assert db_session.get(ProductVariant, product_ids[1]).stock == 1


def test_failed_order_can_retry_and_old_attempt_capture_does_not_revive_order(client, customer_headers, product_ids, db_session):
    from app.models import ProductVariant
    gateway, created = create_pending(client, customer_headers, product_ids)
    old_provider_id = created["razorpay_order_id"]
    body = json.dumps({"event": "payment.failed", "payload": {"payment": {"entity": {
        "id": "pay_failed_123456", "order_id": old_provider_id, "status": "failed", "amount": created["amount"]}}}}).encode()
    sig = hmac.new(gateway.webhook_secret.encode(), body, hashlib.sha256).hexdigest()
    response = client.post("/api/payments/webhook", content=body, headers={"X-Razorpay-Signature": sig, "X-Razorpay-Event-Id": "evt_retry_123456"})
    assert response.status_code == 200
    retried = client.post(f"/api/payments/retry/{created['order']['id']}", headers=customer_headers)
    assert retried.status_code == 200
    assert retried.json()["razorpay_order_id"] != old_provider_id
    assert retried.json()["order"]["payment_status"] == "pending"
    capture = json.dumps({"event": "payment.captured", "payload": {"payment": {"entity": {
        "id": "pay_late_retry_123", "order_id": old_provider_id, "status": "captured", "amount": created["amount"]}}}}).encode()
    capture_sig = hmac.new(gateway.webhook_secret.encode(), capture, hashlib.sha256).hexdigest()
    headers = {"X-Razorpay-Signature": capture_sig, "X-Razorpay-Event-Id": "evt-late-retry-capture"}
    assert client.post("/api/payments/webhook", content=capture, headers=headers).status_code == 200
    replay = client.post("/api/payments/webhook", content=capture, headers=headers)
    assert replay.status_code == 200 and replay.json()["duplicate"] is True
    updated = client.get("/api/orders", headers=customer_headers).json()[0]
    assert updated["payment_status"] == "paid" and updated["order_status"] == "cancelled"
    db_session.expire_all()
    assert db_session.get(ProductVariant, product_ids[1]).stock == 3


def test_invalid_webhook_signature_rejected(client):
    setup_gateway(client.app)
    response = client.post("/api/payments/webhook", content=b'{}', headers={"X-Razorpay-Signature": "bad", "X-Razorpay-Event-Id": "evt_bad"})
    assert response.status_code == 400
