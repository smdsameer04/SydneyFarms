def test_registration_hashes_password_and_returns_safe_user(client):
    from conftest import csrf_headers
    response = client.post("/api/auth/register", headers=csrf_headers(client), json={"name": "New Customer", "email": "new@example.com", "password": "SecurePassword123"})
    assert response.status_code == 201
    assert response.json()["user"]["email"] == "new@example.com"
    assert "password_hash" not in response.json()["user"]
    assert "access_token" not in response.json()
    assert response.cookies.get("sf_session")
    assert "httponly" in response.headers.get("set-cookie", "").casefold()
    assert client.get("/api/auth/me").status_code == 200


def test_login_and_reject_invalid_password(client):
    from conftest import csrf_headers
    assert client.post("/api/auth/login", headers=csrf_headers(client), json={"email": "customer@example.com", "password": "CustomerPass123!"}).status_code == 200
    assert client.post("/api/auth/login", headers=csrf_headers(client), json={"email": "customer@example.com", "password": "WrongPassword123!"}).status_code == 401


def test_cookie_auth_requires_csrf_and_logout_clears_session(client):
    from conftest import csrf_headers
    assert client.post("/api/auth/login", json={"email": "customer@example.com", "password": "CustomerPass123!"}).status_code == 403
    login = client.post("/api/auth/login", headers=csrf_headers(client), json={"email": "customer@example.com", "password": "CustomerPass123!"})
    assert login.status_code == 200 and client.get("/api/auth/me").status_code == 200
    csrf = client.cookies.get("sf_csrf")
    assert client.post("/api/cart/items", json={"product_id": "not-real", "variant_id": "not-real", "quantity": 1}, headers={"X-CSRF-Token": "wrong"}).status_code == 403
    assert client.post("/api/auth/logout", headers={"X-CSRF-Token": csrf}).status_code == 200
    assert client.get("/api/auth/me").status_code == 401
    assert client.cookies.get("sf_session") is None


def test_expired_cookie_session_is_unauthorized(client):
    from datetime import datetime, timedelta, timezone
    import jwt
    from app.core.config import get_settings
    client.cookies.set("sf_session", jwt.encode({"sub": "some-user", "exp": datetime.now(timezone.utc)-timedelta(minutes=1)}, get_settings().jwt_secret_key, algorithm="HS256"))
    assert client.get("/api/auth/me").status_code == 401


def test_production_session_cookies_require_secure_flag(monkeypatch):
    from types import SimpleNamespace
    import app.auth as auth
    monkeypatch.setattr(auth, "get_settings", lambda: SimpleNamespace(app_env="production", access_token_expire_minutes=30))
    options = auth.csrf_cookie_options()
    assert options["secure"] is True and options["samesite"] == "none"


def test_https_cross_origin_development_cookies_are_accepted_by_browser(monkeypatch):
    from types import SimpleNamespace
    from starlette.requests import Request
    import app.auth as auth

    monkeypatch.setattr(auth, "get_settings", lambda: SimpleNamespace(app_env="development", access_token_expire_minutes=30))
    request = Request({
        "type": "http", "scheme": "http", "method": "GET", "path": "/api/auth/csrf",
        "query_string": b"", "headers": [(b"origin", b"https://sydneyfarms-dev-web.onrender.com")],
    })
    options = auth.csrf_cookie_options(request)
    assert options["secure"] is True and options["samesite"] == "none"


def test_csrf_endpoint_sets_secure_cross_site_cookie(client):
    response = client.get("/api/auth/csrf", headers={"Origin": "https://sydneyfarms-dev-web.onrender.com"})
    cookie = response.headers["set-cookie"].casefold()
    assert response.status_code == 200
    assert "samesite=none" in cookie and "secure" in cookie


def test_local_development_cookies_remain_usable_without_https(monkeypatch):
    from types import SimpleNamespace
    from starlette.requests import Request
    import app.auth as auth

    monkeypatch.setattr(auth, "get_settings", lambda: SimpleNamespace(app_env="development", access_token_expire_minutes=30))
    request = Request({
        "type": "http", "scheme": "http", "method": "GET", "path": "/api/auth/csrf",
        "query_string": b"", "headers": [(b"origin", b"http://localhost:5173")],
    })
    options = auth.csrf_cookie_options(request)
    assert options["secure"] is False and options["samesite"] == "lax"


def test_protected_me_endpoint_requires_token_and_returns_current_user(client, customer_headers):
    assert client.get("/api/auth/me").status_code == 401
    result = client.get("/api/auth/me", headers=customer_headers)
    assert result.status_code == 200
    assert result.json()["email"] == "customer@example.com"
    assert "password_hash" not in result.json()


def test_product_listing_search_filter_and_pagination(client):
    response = client.get("/api/products?q=tomato&category=Vegetables&page=1&page_size=1&available=true")
    assert response.status_code == 200
    assert response.json()["total"] == 1
    assert len(response.json()["items"]) == 1


def test_product_details_by_slug_and_id(client, product_ids):
    product_id, _ = product_ids
    assert client.get("/api/products/slug/fresh-tomatoes").json()["id"] == product_id
    assert client.get(f"/api/products/{product_id}").json()["name"] == "Fresh Tomatoes"
    assert client.get("/api/products/slug/missing").status_code == 404


def test_customer_cart_is_database_backed_and_ignores_submitted_price(client, customer_headers, product_ids):
    product_id, variant_id = product_ids
    before = client.get("/api/cart", headers=customer_headers)
    assert before.status_code == 200 and before.json()["items"] == []
    response = client.post("/api/cart/items", headers=customer_headers, json={"product_id": product_id, "variant_id": variant_id, "quantity": 2, "price": 0.01})
    assert response.status_code == 200
    assert response.json()["items"][0]["price"] == "80.00"
    assert response.json()["subtotal"] == "160.00"


def test_customer_cannot_access_another_users_cart(client, customer_headers, db_session):
    from conftest import bearer, csrf_headers
    client.post("/api/auth/register", headers=csrf_headers(client), json={"name": "Other Customer", "email": "other@example.com", "password": "OtherPassword123"})
    client.cookies.clear()
    other_headers = bearer(client, db_session, "other@example.com", "OtherPassword123")
    first = client.get("/api/cart", headers=customer_headers).json()["id"]
    second = client.get("/api/cart", headers=other_headers).json()["id"]
    assert first != second


def test_cart_quantity_is_not_limited_by_disabled_stock_tracking(client, customer_headers, product_ids):
    product_id, variant_id = product_ids
    response = client.post("/api/cart/items", headers=customer_headers, json={"product_id": product_id, "variant_id": variant_id, "quantity": 4})
    assert response.status_code == 200
    assert response.json()["items"][0]["quantity"] == 4
    assert "stock" not in response.json()["items"][0]


def test_legacy_order_endpoint_cannot_bypass_payment_checkout(client, customer_headers, product_ids):
    product_id, variant_id = product_ids
    client.post("/api/cart/items", headers=customer_headers, json={"product_id": product_id, "variant_id": variant_id, "quantity": 2})
    response = client.post("/api/orders", headers=customer_headers, json={
        "shipping_name": "Test Customer", "shipping_phone": "+61000000000", "shipping_email": "customer@example.com",
        "address": "1 Farm Road", "city": "Sydney", "state": "NSW", "postal_code": "2000", "country": "Australia",
        "total": 0.01, "payment_status": "paid",
    })
    assert response.status_code == 410
    assert "secure payment checkout" in response.json()["detail"]
    assert len(client.get("/api/cart", headers=customer_headers).json()["items"]) == 1


def test_order_retrieval_is_scoped_to_current_user(client, customer_headers, db_session):
    from app.models import Order, OrderStatus, PaymentStatus, User
    user = db_session.query(User).filter_by(email="customer@example.com").one()
    order = Order(user_id=user.id, order_number="SF-OWNTEST", subtotal=80, delivery_charge=40, total=120,
        payment_status=PaymentStatus.pending, order_status=OrderStatus.pending, shipping_name="Customer", shipping_phone="+61000000000",
        shipping_email=user.email, address="1 Farm Road", city="Sydney", state="NSW", postal_code="2000", country="Australia")
    db_session.add(order); db_session.commit()
    assert client.get(f"/api/orders/{order.id}", headers=customer_headers).status_code == 200
    from conftest import bearer, csrf_headers
    client.post("/api/auth/register", headers=csrf_headers(client), json={"name": "Other", "email": "other2@example.com", "password": "OtherPassword123"})
    client.cookies.clear()
    other = bearer(client, db_session, "other2@example.com", "OtherPassword123")
    assert client.get(f"/api/orders/{order.id}", headers=other).status_code == 404


def test_admin_cannot_advance_unpaid_order_to_fulfillment_status(client, customer_headers, admin_headers, db_session):
    from app.models import Order, OrderStatus, PaymentStatus, User
    user = db_session.query(User).filter_by(email="customer@example.com").one()
    order = Order(user_id=user.id, order_number="SF-ADMINTEST", subtotal=80, delivery_charge=40, total=120,
        payment_status=PaymentStatus.pending, order_status=OrderStatus.pending, shipping_name="Customer", shipping_phone="+61000000000",
        shipping_email=user.email, address="1 Farm Road", city="Sydney", state="NSW", postal_code="2000", country="Australia")
    db_session.add(order); db_session.commit()
    assert client.get("/api/admin/orders").status_code == 401
    for fulfillment_status in ("confirmed", "preparing", "packed", "shipped", "delivered"):
        changed = client.put(f"/api/admin/orders/{order.id}/status", headers=admin_headers,
                             json={"order_status": fulfillment_status})
        assert changed.status_code == 409
        assert changed.json()["detail"] == "Unpaid orders must remain pending or be cancelled"
    unchanged = client.get(f"/api/orders/{order.id}", headers=customer_headers)
    assert unchanged.json()["order_status"] == "pending"
    assert unchanged.json()["payment_status"] == "pending"


def test_admin_endpoints_enforce_role(client, customer_headers, admin_headers):
    assert client.get("/api/admin/dashboard", headers=customer_headers).status_code == 403
    assert client.get("/api/admin/products", headers=customer_headers).status_code == 403
    result = client.get("/api/admin/dashboard", headers=admin_headers)
    assert result.status_code == 200
    assert result.json()["active_products"] == 1
    assert {"completed_orders", "pending_reviews", "contact_messages"} <= result.json().keys()


def test_validation_errors_do_not_echo_submitted_password(client):
    from conftest import csrf_headers
    secret = "ShortSecret"
    response = client.post("/api/auth/login", headers=csrf_headers(client), json={"email": "invalid", "password": secret})
    assert response.status_code == 422
    assert secret not in response.text


def test_admin_product_crud_has_no_stock_management(client, admin_headers, customer_headers):
    payload = {"name":"Farm Cucumbers","slug":"farm-cucumbers","description":"Crisp cucumbers","category":"Vegetables","price":35,"stock":12,"image":"https://example.com/cucumber.jpg","active":True,"variants":[{"weight":"500 g","price":35,"stock":8},{"weight":"1 kg","price":65,"stock":4}]}
    assert client.post("/api/admin/products", headers=customer_headers, json=payload).status_code == 403
    created = client.post("/api/admin/products", headers=admin_headers, json=payload)
    assert created.status_code == 201
    product = created.json()
    assert len(product["variants"]) == 2
    variant_id = product["variants"][1]["id"]
    changed = {**payload, "description":"Updated cucumber description"}
    assert client.put(f"/api/admin/products/{product['id']}", headers=admin_headers, json=changed).json()["description"] == changed["description"]
    assert "stock" not in product
    assert "stock" not in product["variants"][0]
    assert client.patch(f"/api/admin/variants/{variant_id}/stock?stock=9", headers=admin_headers).status_code == 404
    assert client.delete(f"/api/admin/products/{product['id']}", headers=admin_headers).status_code == 204
    archived = next(p for p in client.get("/api/admin/products", headers=admin_headers).json() if p["id"] == product["id"])
    assert archived["active"] is False


def test_review_requires_customer_and_is_moderated(client, customer_headers, admin_headers, product_ids, db_session):
    from datetime import datetime, timedelta, timezone
    from decimal import Decimal
    from app.models import Order, OrderItem, OrderStatus, PaymentStatus, Product, ProductVariant, User
    product_id, _ = product_ids
    assert client.post(f"/api/products/{product_id}/reviews", json={"rating": 5, "review": "Very fresh"}).status_code == 401
    unverified = client.post(f"/api/products/{product_id}/reviews", headers=customer_headers, json={"rating": 5, "review": "Very fresh and tasty"})
    assert unverified.status_code == 403
    user = db_session.query(User).filter_by(email="customer@example.com").one()
    product = db_session.get(Product, product_id)
    variant = db_session.query(ProductVariant).filter_by(product_id=product_id).one()
    order = Order(user_id=user.id, order_number="SF-REVIEW-VERIFIED", subtotal=Decimal("80.00"),
        delivery_charge=Decimal("40.00"), total=Decimal("120.00"), payment_status=PaymentStatus.paid,
        order_status=OrderStatus.delivered, shipping_name=user.name, shipping_phone=user.phone,
        shipping_email=user.email, address="1 Test Lane", city="Sydney", state="NSW",
        postal_code="2000", country="Australia", reservation_expires_at=datetime.now(timezone.utc)+timedelta(minutes=10))
    db_session.add(order)
    db_session.flush()
    db_session.add(OrderItem(order_id=order.id, product_id=product.id, variant_id=variant.id,
        product_name=product.name, weight=variant.weight, quantity=1, price=Decimal("80.00"), subtotal=Decimal("80.00")))
    db_session.commit()
    created = client.post(f"/api/products/{product_id}/reviews", headers=customer_headers, json={"rating": 5, "review": "Very fresh and tasty"})
    assert created.status_code == 201 and created.json()["status"] == "pending"
    assert client.get(f"/api/products/{product_id}/reviews").json() == []
    review_id = created.json()["id"]
    assert client.put(f"/api/admin/reviews/{review_id}", headers=admin_headers, json={"status": "approved"}).status_code == 200
    assert len(client.get(f"/api/products/{product_id}/reviews").json()) == 1
    assert client.delete(f"/api/admin/reviews/{review_id}", headers=customer_headers).status_code == 403


def test_contact_message_is_stored_and_admin_can_update_status(client, admin_headers, db_session, monkeypatch):
    import app.api.routes as store_routes
    from types import SimpleNamespace
    from app.models import EmailNotification
    monkeypatch.setattr(store_routes, "get_settings", lambda: SimpleNamespace(admin_notification_email="admin@example.com"))
    response = client.post("/api/contact", json={"name": "Jane Smith", "email": "jane@example.com", "subject": "Produce", "message": "Please tell me about this week's harvest."})
    assert response.status_code == 201
    record_id = response.json()["id"]
    assert client.get("/api/admin/contact-messages", headers=admin_headers).status_code == 200
    updated = client.put(f"/api/admin/contact-messages/{record_id}", headers=admin_headers, json={"status": "resolved"})
    assert updated.status_code == 200 and updated.json()["status"] == "resolved"
    notification = db_session.query(EmailNotification).filter_by(dedupe_key=f"contact:{record_id}:admin-notification").one()
    assert notification.status == "pending" and notification.attempt_count == 0


def test_order_status_email_is_recorded_with_the_status_change(client, admin_headers, db_session):
    from decimal import Decimal
    from app.models import EmailNotification, Order, OrderStatus, PaymentStatus, User
    customer = db_session.query(User).filter_by(email="customer@example.com").one()
    order = Order(user_id=customer.id, order_number="SF-STATUS-MAIL", subtotal=Decimal("20.00"),
        delivery_charge=Decimal("40.00"), total=Decimal("60.00"), payment_status=PaymentStatus.paid,
        order_status=OrderStatus.pending, shipping_name=customer.name, shipping_phone=customer.phone,
        shipping_email=customer.email, address="1 Test Lane", city="Sydney", state="NSW",
        postal_code="2000", country="Australia")
    db_session.add(order)
    db_session.commit()
    response = client.put(f"/api/admin/orders/{order.id}/status", headers=admin_headers,
                          json={"order_status": "confirmed"})
    assert response.status_code == 200
    notification = db_session.query(EmailNotification).filter_by(
        dedupe_key=f"order:{order.id}:status:confirmed").one()
    assert notification.status == "pending" and notification.attempt_count == 0


def test_admin_order_status_update_persists_and_customer_can_track_it(client, admin_headers, customer_headers, db_session):
    from decimal import Decimal
    from app.models import Order, OrderStatus, PaymentStatus, User
    customer = db_session.query(User).filter_by(email="customer@example.com").one()
    order = Order(user_id=customer.id, order_number="SF-TRACK-TEST", subtotal=Decimal("900.00"),
        delivery_charge=Decimal("120.00"), total=Decimal("1020.00"), payment_status=PaymentStatus.paid,
        order_status=OrderStatus.confirmed, shipping_name=customer.name, shipping_phone=customer.phone,
        shipping_email=customer.email, address="1 Test Lane", city="Kurnool", state="Andhra Pradesh",
        postal_code="518001", country="India")
    db_session.add(order)
    db_session.commit()
    changed = client.put(f"/api/admin/orders/{order.id}/status", headers=admin_headers,
                         json={"order_status": "shipped"})
    assert changed.status_code == 200 and changed.json()["order_status"] == "shipped"
    db_session.refresh(order)
    assert order.order_status == OrderStatus.shipped
    listed = client.get("/api/orders", headers=customer_headers)
    assert listed.status_code == 200
    assert next(item for item in listed.json() if item["id"] == order.id)["order_status"] == "shipped"
    details = client.get(f"/api/orders/{order.id}", headers=customer_headers)
    assert details.status_code == 200 and details.json()["delivery_charge"] == "120.00"


def test_removed_categories_are_rejected(client, admin_headers):
    products = client.get("/api/products").json()["items"]
    assert all(p["category"].casefold() not in {"grains", "farm essentials", "organic"} for p in products)
    assert client.get("/api/products?category=Grains").status_code == 422
    assert client.get("/api/products?category=Organic").status_code == 422
    forbidden = {"name": "Grains", "slug": "grains", "description": "", "image": ""}
    assert client.post("/api/admin/categories", headers=admin_headers, json=forbidden).status_code == 422
    organic = {"name": "Organic", "slug": "organic", "description": "", "image": ""}
    assert client.post("/api/admin/categories", headers=admin_headers, json=organic).status_code == 422


def test_health_and_database_readiness(client):
    assert client.get("/api/health").json() == {"status": "ok"}
    assert client.get("/api/ready").json() == {"status": "ready", "database": "available"}


def test_openapi_and_health(client):
    assert client.get("/api/health").json() == {"status": "ok"}
    spec = client.get("/openapi.json").json()
    assert "/api/orders" in spec["paths"]


def test_sensitive_public_routes_are_rate_limited(client):
    for path in ("/api/auth/login", "/api/auth/register", "/api/contact"):
        for _ in range(5):
            response = client.post(path, json={})
            assert response.status_code != 429
        limited = client.post(path, json={})
        assert limited.status_code == 429
        assert int(limited.headers["Retry-After"]) > 0


def test_production_security_headers_are_set(monkeypatch, client):
    import app.main as main_module
    monkeypatch.setattr(main_module.settings, "app_env", "production")
    response = client.get("/api/health")
    assert response.headers["X-Content-Type-Options"] == "nosniff"
    assert response.headers["Referrer-Policy"] == "strict-origin-when-cross-origin"
    assert "camera=()" in response.headers["Permissions-Policy"]
    assert response.headers["Strict-Transport-Security"].startswith("max-age=")
