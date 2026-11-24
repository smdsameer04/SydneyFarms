"""Opt-in, non-destructive PostgreSQL integration checks for the local test DB."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from threading import Event
import os
import time
import uuid
import hashlib
import hmac
import json
from pathlib import Path

from alembic import command
from alembic.config import Config
import pytest
from sqlalchemy import delete, func, inspect, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker
from fastapi.testclient import TestClient


pytestmark = pytest.mark.skipif(
    os.getenv("RUN_POSTGRES_INTEGRATION") != "1",
    reason="set RUN_POSTGRES_INTEGRATION=1 to run against the dedicated local PostgreSQL test database",
)


def _postgres_engine():
    from app.db.session import engine

    if engine.dialect.name != "postgresql" or engine.url.database != "sydneyfarms_test":
        pytest.fail("PostgreSQL integration tests require the dedicated sydneyfarms_test database")
    return engine


def test_alembic_upgrade_commits_products_and_revision_to_api_database():
    engine = _postgres_engine()
    alembic_ini = Path(__file__).resolve().parents[1] / "alembic.ini"
    command.upgrade(Config(str(alembic_ini)), "head")

    with engine.connect() as connection:
        product_table = connection.execute(text("SELECT to_regclass('products')::text")).scalar_one()
        revisions = set(connection.execute(text("SELECT version_num FROM alembic_version")).scalars())

    assert product_table is not None
    assert revisions == {"c71a2f9d8e40"}


def test_postgres_schema_and_transactional_model_roundtrip():
    from app.models import (Cart, CartItem, Category, ContactMessage, EmailNotification,
                            Order, OrderItem, OrderStatus, PaymentAttempt, PaymentStatus,
                            PaymentWebhookEvent, Product, ProductVariant, Review, ReviewStatus,
                            Role, User)

    engine = _postgres_engine()
    inspector = inspect(engine)
    required_tables = {
        "users", "categories", "products", "product_variants", "carts", "cart_items",
        "orders", "order_items", "reviews", "contact_messages", "payment_attempts",
        "payment_webhook_events", "email_notifications", "alembic_version",
    }
    assert required_tables <= set(inspector.get_table_names())

    assert {item["name"] for item in inspector.get_check_constraints("products")} >= {"ck_product_stock_nonnegative", "ck_product_category_allowed"}
    assert {item["name"] for item in inspector.get_check_constraints("product_variants")} >= {"ck_variant_stock_nonnegative"}
    assert any(item["name"] == "uq_variant_product_weight" for item in inspector.get_unique_constraints("product_variants"))
    assert any(item["name"] == "uq_cart_item_variant" for item in inspector.get_unique_constraints("cart_items"))
    assert any(item["name"] == "ix_email_notifications_dedupe_key" and item["unique"] for item in inspector.get_indexes("email_notifications"))
    assert any(item["name"] == "ix_payment_webhook_events_provider_event_id" and item["unique"] for item in inspector.get_indexes("payment_webhook_events"))
    assert not inspector.get_unique_constraints("email_notifications")
    assert not inspector.get_unique_constraints("payment_webhook_events")
    assert any(fk["constrained_columns"] == ["cart_id"] and fk["options"].get("ondelete") == "CASCADE" for fk in inspector.get_foreign_keys("cart_items"))
    assert any(fk["constrained_columns"] == ["product_id"] and fk["options"].get("ondelete") == "RESTRICT" for fk in inspector.get_foreign_keys("order_items"))
    assert "attempt_count" in {column["name"] for column in inspector.get_columns("email_notifications")}
    assert "next_attempt_at" in {column["name"] for column in inspector.get_columns("email_notifications")}
    assert "reservation_expires_at" in {column["name"] for column in inspector.get_columns("orders")}
    assert not any("JSON" in str(column["type"]).upper() for table in required_tables - {"alembic_version"} for column in inspector.get_columns(table))

    connection = engine.connect()
    transaction = connection.begin()
    session = Session(bind=connection, autoflush=False, expire_on_commit=False)
    probe = uuid.uuid4().hex
    user_id = None
    try:
        assert connection.execute(text("select current_database() = 'sydneyfarms_test'")).scalar_one()
        assert "PostgreSQL 18." in connection.execute(text("select version()")).scalar_one()

        user = User(name="PG integration", email=f"pg-{probe}@example.invalid", password_hash="not-a-real-password-hash", role=Role.customer)
        session.add(user)
        session.flush()
        user_id = user.id
        category = session.scalar(select(Category).where(Category.name == "Vegetables"))
        if category is None:
            category = Category(name="Vegetables", slug=f"vegetables-pg-test-{probe}", description="temporary test row", image="", active=True)
            session.add(category)
            session.flush()
        assert category.name == "Vegetables"
        product = Product(name="PG Integration Tomatoes", slug=f"pg-test-{probe}", description="temporary test row", category="Vegetables", price=Decimal("12.34"), stock=2, image="", active=True)
        session.add(product)
        session.flush()
        variant = ProductVariant(product_id=product.id, weight="500 g", price=Decimal("12.34"), stock=2, active=True)
        session.add(variant)
        session.flush()
        cart = Cart(user_id=user.id)
        session.add(cart)
        session.flush()
        cart_item = CartItem(cart_id=cart.id, product_id=product.id, variant_id=variant.id, quantity=1, price=variant.price)
        order = Order(user_id=user.id, order_number=f"SF-PG-{probe[:12]}", subtotal=Decimal("12.34"), delivery_charge=Decimal("0.00"), total=Decimal("12.34"), payment_status=PaymentStatus.pending, order_status=OrderStatus.pending, shipping_name=user.name, shipping_phone="+61000000000", shipping_email=user.email, address="1 Test Lane", city="Sydney", state="NSW", postal_code="2000", country="Australia", reservation_expires_at=datetime.now(timezone.utc) + timedelta(minutes=15))
        session.add_all([cart_item, order])
        session.flush()
        order_item = OrderItem(order_id=order.id, product_id=product.id, variant_id=variant.id, product_name=product.name, weight=variant.weight, quantity=1, price=variant.price, subtotal=Decimal("12.34"))
        review = Review(user_id=user.id, product_id=product.id, rating=5, review="temporary PostgreSQL integration review", status=ReviewStatus.pending)
        contact = ContactMessage(name=user.name, email=user.email, phone=None, subject="PG integration", message="temporary test message", status="new")
        attempt = PaymentAttempt(order_id=order.id, provider_order_id=f"pg_order_{probe}", status="pending", expires_at=order.reservation_expires_at)
        webhook = PaymentWebhookEvent(provider_event_id=f"pg_event_{probe}")
        notification = EmailNotification(dedupe_key=f"pg-email:{probe}", order_id=order.id, recipient=user.email, notification_type="order_confirmation", status="pending", attempt_count=0, next_attempt_at=datetime.now(timezone.utc) + timedelta(minutes=5))
        session.add_all([order_item, review, contact, attempt, webhook, notification])
        session.flush()

        assert session.get(Product, product.id).price == Decimal("12.34")
        assert session.get(Product, product.id).active is True
        assert order.reservation_expires_at.tzinfo is not None
        assert order.created_at.tzinfo is not None
        assert notification.next_attempt_at.tzinfo is not None
        assert session.scalar(select(func.count()).select_from(OrderItem).where(OrderItem.order_id == order.id)) == 1
        assert session.scalar(select(func.count()).select_from(PaymentAttempt).where(PaymentAttempt.order_id == order.id)) == 1

        with pytest.raises(IntegrityError):
            with session.begin_nested():
                session.add(Product(name="Negative stock", slug=f"pg-negative-{probe}", description="", category="Vegetables", price=Decimal("1.00"), stock=-1, image="", active=True))
                session.flush()
        with pytest.raises(IntegrityError):
            with session.begin_nested():
                session.add(EmailNotification(dedupe_key=notification.dedupe_key, recipient=user.email, notification_type="order_confirmation", status="pending"))
                session.flush()
        with pytest.raises(IntegrityError):
            with session.begin_nested():
                session.add(PaymentAttempt(order_id=str(uuid.uuid4()), provider_order_id=f"bad-order-{probe}", status="pending", expires_at=datetime.now(timezone.utc)))
                session.flush()

        session.delete(cart)
        session.flush()
        assert session.scalar(select(func.count()).select_from(CartItem).where(CartItem.id == cart_item.id)) == 0
    finally:
        session.close()
        transaction.rollback()
        connection.close()

    if user_id:
        with Session(engine) as verify_session:
            assert verify_session.get(User, user_id) is None


def test_postgres_row_lock_serializes_single_unit_inventory_reservations():
    from app.models import Product, ProductVariant

    engine = _postgres_engine()
    sessions = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    probe = uuid.uuid4().hex
    with sessions.begin() as session:
        product = Product(name="PG Lock Probe", slug=f"pg-lock-{probe}", description="temporary concurrency test row", category="Vegetables", price=Decimal("1.00"), stock=1, image="", active=True)
        session.add(product)
        session.flush()
        variant = ProductVariant(product_id=product.id, weight="single", price=Decimal("1.00"), stock=1, active=True)
        session.add(variant)
        session.flush()
        product_id, variant_id = product.id, variant.id

    first_locked = Event()
    second_approaching = Event()

    def reserve(is_second: bool) -> bool:
        with sessions.begin() as session:
            if is_second:
                assert first_locked.wait(10), "first checkout did not acquire its row lock"
                second_approaching.set()
            variant_row = session.scalar(select(ProductVariant).where(ProductVariant.id == variant_id).with_for_update())
            assert variant_row is not None
            if not is_second:
                first_locked.set()
                assert second_approaching.wait(10), "second checkout did not reach the locked inventory row"
                time.sleep(0.1)
            if variant_row.stock < 1:
                return False
            variant_row.stock -= 1
            session.flush()
            return True

    try:
        with ThreadPoolExecutor(max_workers=2) as executor:
            first = executor.submit(reserve, False)
            second = executor.submit(reserve, True)
            results = [first.result(timeout=20), second.result(timeout=20)]
        assert sorted(results) == [False, True]
        with sessions() as session:
            assert session.get(ProductVariant, variant_id).stock == 0
    finally:
        with sessions.begin() as session:
            session.execute(delete(ProductVariant).where(ProductVariant.id == variant_id))
            session.execute(delete(Product).where(Product.id == product_id))


def test_postgres_customer_and_admin_api_smoke(monkeypatch):
    from app.api.payments import get_gateway
    from app.auth import hash_password
    from app.db.session import get_db
    from app.main import app
    from app.models import (Cart, ContactMessage, EmailNotification, Order, Product,
                            Review, Role, User)

    engine = _postgres_engine()
    sessions = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    probe = uuid.uuid4().hex
    customer_email = f"pg-customer-{probe}@example.com"
    admin_email = f"pg-admin-{probe}@example.com"
    product_slug = f"pg-checkout-{probe}"
    admin_product_slug = f"pg-admin-product-{probe}"
    customer_id = admin_id = product_id = None
    admin_product_id = None

    class FakeGateway:
        key_id = "rzp_test_postgres_integration"
        secret = "postgres-integration-only-secret"
        webhook_secret = "postgres-webhook-integration-only-secret"
        def __init__(self):
            self.orders = {}
        def require_credentials(self):
            return None
        def create_order(self, amount, receipt):
            provider_id = f"order_pg_{uuid.uuid4().hex}"
            self.orders[provider_id] = amount
            return {"id": provider_id, "amount": amount, "currency": "INR"}
        def verify_checkout_signature(self, order_id, payment_id, signature):
            expected = hmac.new(self.secret.encode(), f"{order_id}|{payment_id}".encode(), hashlib.sha256).hexdigest()
            return hmac.compare_digest(expected, signature)
        def fetch_payment(self, payment_id):
            order_id = next(iter(self.orders))
            return {"id": payment_id, "order_id": order_id, "amount": self.orders[order_id], "status": "captured"}
        def verify_webhook_signature(self, body, signature):
            expected = hmac.new(self.webhook_secret.encode(), body, hashlib.sha256).hexdigest()
            return hmac.compare_digest(expected, signature)

    gateway = FakeGateway()
    with sessions.begin() as session:
        admin = User(name="PG Admin Probe", email=admin_email, password_hash=hash_password("AdminIntegrationPass123!"), role=Role.admin)
        product = Product(name="PG Checkout Probe", slug=product_slug, description="temporary PostgreSQL API probe", category="Vegetables", price=Decimal("12.34"), stock=3, image="", active=True)
        session.add_all([admin, product])
        session.flush()
        from app.models import ProductVariant
        variant = ProductVariant(product_id=product.id, weight="500 g", price=Decimal("12.34"), stock=3, active=True)
        session.add(variant)
        session.flush()
        customer_id, admin_id, product_id, variant_id = None, admin.id, product.id, variant.id

    def override_db():
        with sessions() as session:
            yield session

    app.dependency_overrides[get_db] = override_db
    app.dependency_overrides[get_gateway] = lambda: gateway

    def csrf(client):
        return {"X-CSRF-Token": client.get("/api/auth/csrf").json()["csrf_token"]}

    def protected(client, method, path, **kwargs):
        headers = dict(kwargs.pop("headers", {}))
        headers.update(csrf(client))
        return client.request(method, path, headers=headers, **kwargs)

    try:
        with TestClient(app) as customer:
            registered = protected(customer, "POST", "/api/auth/register", json={
                "name": "PG Customer", "email": customer_email, "password": "CustomerIntegrationPass123!", "phone": "+61000000000"})
            assert registered.status_code == 201, registered.text
            customer_id = registered.json()["user"]["id"]
            assert customer.cookies.get("sf_session") and "password_hash" not in registered.json()["user"]
            assert customer.get("/api/auth/me").status_code == 200
            assert customer.get("/api/categories").status_code == 200
            assert customer.get("/api/products").status_code == 200
            assert customer.get(f"/api/products/slug/{product_slug}").status_code == 200

            cart = customer.get("/api/cart")
            assert cart.status_code == 200 and cart.json()["items"] == []
            added = protected(customer, "POST", "/api/cart/items", json={"product_id": product_id, "variant_id": variant_id, "quantity": 2})
            assert added.status_code == 200
            item_id = added.json()["items"][0]["id"]
            updated = protected(customer, "PUT", f"/api/cart/items/{item_id}", json={"quantity": 1})
            assert updated.status_code == 200 and updated.json()["items"][0]["quantity"] == 1

            shipping = {"shipping_name": "PG Customer", "shipping_phone": "+61000000000", "shipping_email": customer_email,
                        "address": "1 Test Lane", "city": "Sydney", "state": "NSW", "postal_code": "2000", "country": "Australia"}
            checkout = protected(customer, "POST", "/api/payments/create-order", json=shipping)
            assert checkout.status_code == 201, checkout.text
            payment_start = checkout.json()
            assert payment_start["amount"] == 5234
            order_id = payment_start["order"]["id"]
            payment_id = f"pay_pg_{probe}"
            signature = hmac.new(gateway.secret.encode(), f"{payment_start['razorpay_order_id']}|{payment_id}".encode(), hashlib.sha256).hexdigest()
            verified = protected(customer, "POST", "/api/payments/verify", json={
                "order_id": order_id, "razorpay_order_id": payment_start["razorpay_order_id"],
                "razorpay_payment_id": payment_id, "razorpay_signature": signature})
            assert verified.status_code == 200 and verified.json()["order"]["payment_status"] == "paid"
            assert customer.get("/api/orders").json()[0]["id"] == order_id
            assert customer.get(f"/api/orders/{order_id}").status_code == 200

            from app.reservations import expire_due_reservations
            add_again = protected(customer, "POST", "/api/cart/items", json={"product_id": product_id, "variant_id": variant_id, "quantity": 1})
            assert add_again.status_code == 200
            expired_checkout = protected(customer, "POST", "/api/payments/create-order", json=shipping)
            assert expired_checkout.status_code == 201
            expired_order = expired_checkout.json()["order"]
            assert expired_order["reservation_expires_at"]
            expiry_time = datetime.now(timezone.utc) - timedelta(seconds=1)
            with sessions() as db:
                order_to_expire = db.get(Order, expired_order["id"])
                order_to_expire.reservation_expires_at = expiry_time
                db.commit()
                assert expire_due_reservations(db, now=datetime.now(timezone.utc)) == 1
                assert expire_due_reservations(db, now=datetime.now(timezone.utc)) == 0
                db.refresh(order_to_expire)
                assert order_to_expire.order_status.value == "cancelled"
                assert order_to_expire.payment_status.value == "failed"
            late_payment_id = f"pay_pg_late_{probe}"
            late_signature = hmac.new(gateway.secret.encode(), f"{expired_order['payment_order_id']}|{late_payment_id}".encode(), hashlib.sha256).hexdigest()
            late_result = protected(customer, "POST", "/api/payments/verify", json={
                "order_id": expired_order["id"], "razorpay_order_id": expired_order["payment_order_id"],
                "razorpay_payment_id": late_payment_id, "razorpay_signature": late_signature})
            assert late_result.status_code == 409
            assert customer.get(f"/api/products/slug/{product_slug}").json()["variants"][0]["stock"] == 2
            retried = protected(customer, "POST", f"/api/payments/retry/{expired_order['id']}")
            assert retried.status_code == 200
            assert retried.json()["order"]["payment_order_id"] != expired_order["payment_order_id"]
            failed_event = {"event": "payment.failed", "payload": {"payment": {"entity": {
                "id": f"pay_pg_failed_{probe}", "order_id": retried.json()["razorpay_order_id"],
                "status": "failed", "amount": retried.json()["amount"]}}}}
            event_body = json.dumps(failed_event).encode()
            webhook_signature = hmac.new(gateway.webhook_secret.encode(), event_body, hashlib.sha256).hexdigest()
            webhook_headers = {"X-Razorpay-Signature": webhook_signature, "X-Razorpay-Event-Id": f"evt_pg_{probe}"}
            first_webhook = customer.post("/api/payments/webhook", content=event_body, headers=webhook_headers)
            duplicate_webhook = customer.post("/api/payments/webhook", content=event_body, headers=webhook_headers)
            assert first_webhook.status_code == duplicate_webhook.status_code == 200
            assert first_webhook.json()["duplicate"] is False and duplicate_webhook.json()["duplicate"] is True
            with sessions() as db:
                failed_order = db.get(Order, expired_order["id"])
                assert failed_order.payment_status.value == "failed" and failed_order.order_status.value == "cancelled"
            assert customer.get(f"/api/products/slug/{product_slug}").json()["variants"][0]["stock"] == 2

            review = protected(customer, "POST", f"/api/products/{product_id}/reviews", json={"rating": 5, "review": "PostgreSQL integration review"})
            assert review.status_code == 201
            review_id = review.json()["id"]
            contact = customer.post("/api/contact", json={"name": "PG Customer", "email": customer_email,
                "subject": "PG integration", "message": "Temporary PostgreSQL contact test"})
            assert contact.status_code == 201
            contact_id = contact.json()["id"]
            assert customer.get("/api/admin/dashboard").status_code == 403

        with TestClient(app) as admin_client:
            assert protected(admin_client, "POST", "/api/auth/login", json={"email": admin_email, "password": "AdminIntegrationPass123!"}).status_code == 200
            for endpoint in ("/api/admin/dashboard", "/api/admin/products", "/api/admin/stock", "/api/admin/orders",
                             "/api/admin/customers", "/api/admin/reviews", "/api/admin/contact-messages", "/api/admin/categories"):
                assert admin_client.get(endpoint).status_code == 200, endpoint
            assert any(row["id"] == order_id for row in admin_client.get("/api/admin/orders").json())
            assert protected(admin_client, "PUT", f"/api/admin/orders/{order_id}/status", json={"order_status": "confirmed"}).status_code == 200
            assert protected(admin_client, "PUT", f"/api/admin/reviews/{review_id}", json={"status": "approved"}).status_code == 200
            assert protected(admin_client, "PUT", f"/api/admin/contact-messages/{contact_id}", json={"status": "resolved"}).status_code == 200
            product_payload = {"name": "PG Admin Managed Probe", "slug": admin_product_slug, "description": "temporary admin API probe",
                "category": "Fruits", "price": 8.50, "stock": 2, "image": "", "active": True,
                "variants": [{"weight": "250 g", "price": 8.50, "stock": 2, "active": True}]}
            created = protected(admin_client, "POST", "/api/admin/products", json=product_payload)
            assert created.status_code == 201, created.text
            admin_product_id = created.json()["id"]
            product_payload["description"] = "updated PostgreSQL admin probe"
            updated_product = protected(admin_client, "PUT", f"/api/admin/products/{admin_product_id}", json=product_payload)
            assert updated_product.status_code == 200 and updated_product.json()["description"] == product_payload["description"]
            assert protected(admin_client, "PATCH", f"/api/admin/products/{admin_product_id}/stock?stock=3").status_code == 200
            assert protected(admin_client, "DELETE", f"/api/admin/products/{admin_product_id}").status_code == 204
            assert protected(admin_client, "POST", "/api/auth/logout").status_code == 200
            assert admin_client.get("/api/auth/me").status_code == 401
    finally:
        app.dependency_overrides.pop(get_db, None)
        app.dependency_overrides.pop(get_gateway, None)
        with sessions.begin() as session:
            test_user_ids = select(User.id).where(User.email.in_([customer_email, admin_email]))
            test_order_ids = select(Order.id).where(Order.user_id.in_(test_user_ids))
            session.execute(delete(EmailNotification).where(EmailNotification.order_id.in_(test_order_ids)))
            session.execute(delete(Order).where(Order.user_id.in_(test_user_ids)))
            session.execute(delete(Cart).where(Cart.user_id.in_(test_user_ids)))
            session.execute(delete(Review).where(Review.user_id.in_(test_user_ids)))
            session.execute(delete(ContactMessage).where(ContactMessage.email == customer_email))
            session.execute(delete(Product).where(Product.slug.in_([product_slug, admin_product_slug])))
            session.execute(delete(User).where(User.email.in_([customer_email, admin_email])))
