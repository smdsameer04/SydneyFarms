from decimal import Decimal
from types import SimpleNamespace

import pytest

from app import delivery
from app.delivery import (DeliveryItem, DeliveryRuleUnavailable, calculate_delivery,
                          check_product_serviceability)
from app.core.config import Settings


@pytest.fixture(autouse=True)
def configured_serviceability(monkeypatch):
    monkeypatch.setattr(delivery, "get_settings", lambda: SimpleNamespace(
        fresh_anjeer_serviceable_pin_codes=["518001"],
        dried_anjeer_serviceable_pin_codes=["518001", "110001"],
        kurnool_city_pin_codes=["518001"],
    ))


def item(slug, amount, *, category="Fruits", weight="1 kg", quantity=1):
    return DeliveryItem(slug, category, weight, quantity, Decimal(amount))


def quote(rows, subtotal, *, city="Kurnool", state="Andhra Pradesh", pin="518001", country="India"):
    return calculate_delivery(rows, subtotal=Decimal(subtotal), country=country, state=state,
                              city=city, postal_code=pin)


@pytest.mark.parametrize("subtotal", ["0", "1", "1000", "2000"])
def test_orders_at_or_below_2000_pay_fixed_120_delivery(subtotal):
    result = quote([item("fresh-apples", subtotal)], subtotal)
    assert result.charge == Decimal("120.00")


@pytest.mark.parametrize("subtotal", ["2000.01", "2100", "5000"])
def test_only_subtotals_above_2000_unlock_free_delivery(subtotal):
    result = quote([item("fresh-apples", subtotal)], subtotal)
    assert result.charge == Decimal("0.00")
    assert result.note == "Free delivery unlocked."


@pytest.mark.parametrize("slug", ["anjeer-figs", "fresh-anjeer", "dried-anjeer"])
@pytest.mark.parametrize("pin", ["110001", "560001", "700001"])
def test_anjeer_checker_and_checkout_allow_valid_indian_pins(slug, pin):
    assert "available across India" in check_product_serviceability(
        slug, "Fruits", postal_code=pin, country="India")
    assert quote([item(slug, "900" if slug == "dried-anjeer" else "200")],
                 "900" if slug == "dried-anjeer" else "200", pin=pin).charge == Decimal("120.00")


@pytest.mark.parametrize("slug", ["anjeer-figs", "fresh-anjeer", "dried-anjeer"])
def test_anjeer_requires_valid_six_digit_pin_for_checker_and_checkout(slug):
    for pin in ("12345", "1234567", "12a456", ""):
        with pytest.raises(DeliveryRuleUnavailable, match="valid six-digit"):
            check_product_serviceability(slug, "Fruits", postal_code=pin)
        with pytest.raises(DeliveryRuleUnavailable, match="valid six-digit"):
            amount = "900" if slug == "dried-anjeer" else "200"
            quote([item(slug, amount)], amount, pin=pin)


def test_anjeer_remains_limited_to_whole_kilogram_units():
    assert quote([item("anjeer-figs", "200", quantity=1)], "200").charge == Decimal("120.00")
    assert quote([item("fresh-anjeer", "200", quantity=1)], "200").charge == Decimal("120.00")
    assert quote([item("dried-anjeer", "900", quantity=1)], "900").charge == Decimal("120.00")
    with pytest.raises(DeliveryRuleUnavailable, match="whole 1 kg"):
        quote([item("anjeer-figs", "100", weight="0.5 kg", quantity=1)], "100")


@pytest.mark.parametrize("pin", ["110001", "560001"])
@pytest.mark.parametrize(("subtotal", "expected"), [("2000", "120.00"), ("2000.01", "0.00")])
def test_anjeer_checkout_preserves_delivery_fee_rules_for_nationwide_pins(pin, subtotal, expected):
    rows = [item("dried-anjeer", subtotal)]
    assert quote(rows, subtotal, pin=pin).charge == Decimal(expected)


def test_milk_and_vegetables_remain_limited_to_configured_kurnool_pins():
    tomato = item("fresh-tomatoes", "80", category="Vegetables")
    assert quote([tomato], "80").charge == Decimal("120.00")
    with pytest.raises(DeliveryRuleUnavailable, match="Kurnool city"):
        quote([tomato], "80", city="Hyderabad")
    with pytest.raises(DeliveryRuleUnavailable, match="not currently confirmed"):
        quote([tomato], "80", pin="500001")


def test_mixed_local_and_anjeer_delivery_stays_blocked():
    rows = [item("dried-anjeer", "900"), item("farm-fresh-milk", "65", category="Dairy")]
    with pytest.raises(DeliveryRuleUnavailable, match="mixed local"):
        quote(rows, "965")


def test_admin_catalogue_rejects_an_jeer_price_or_half_kilo_variant(client, admin_headers):
    payload = {"name": "Dried Anjeer", "slug": "dried-anjeer", "description": "Figs", "category": "Fruits",
               "price": 900, "image": "/products/dried-anjeer.jpg", "active": True,
               "variants": [{"weight": "500 g", "price": 450, "active": True}]}
    assert client.post("/api/admin/products", headers=admin_headers, json=payload).status_code == 422
    payload["price"] = 800
    payload["variants"] = [{"weight": "1 kg", "price": 800, "active": True}]
    assert client.post("/api/admin/products", headers=admin_headers, json=payload).status_code == 422
    fresh = {**payload, "name": "Fresh Anjeer", "slug": "fresh-anjeer", "price": 200,
             "variants": [{"weight": "500 g", "price": 100, "active": True}]}
    assert client.post("/api/admin/products", headers=admin_headers, json=fresh).status_code == 422


def test_cart_rejects_half_kilo_anjeer_and_keeps_server_price(client, customer_headers, db_session, monkeypatch):
    from app.models import Product, ProductVariant

    product = Product(name="Fresh Anjeer", slug="fresh-anjeer", description="Fresh figs", category="Fruits",
                      price=200, stock=0, image="", active=True)
    db_session.add(product)
    db_session.flush()
    half = ProductVariant(product_id=product.id, weight="0.5 kg", price=100, stock=0, active=True)
    full = ProductVariant(product_id=product.id, weight="1 kg", price=200, stock=0, active=True)
    db_session.add_all([half, full])
    db_session.commit()
    assert client.post("/api/cart/items", headers=customer_headers,
                       json={"product_id": product.id, "variant_id": half.id, "quantity": 1}).status_code == 409
    added = client.post("/api/cart/items", headers=customer_headers,
                        json={"product_id": product.id, "variant_id": full.id, "quantity": 1})
    assert added.status_code == 200
    assert added.json()["subtotal"] == "200.00"
    assert added.json()["delivery_charge"] == "120.00"
    payload = {"shipping_name": "Test Customer", "shipping_phone": "+911234567890",
               "shipping_email": "customer@example.com", "address": "Farm Road 12", "city": "Kurnool",
               "state": "Andhra Pradesh", "postal_code": "518001", "country": "India"}
    monkeypatch.setattr(delivery, "get_settings", lambda: SimpleNamespace(
        fresh_anjeer_serviceable_pin_codes=["518001"], dried_anjeer_serviceable_pin_codes=["518001"],
        kurnool_city_pin_codes=["518001"]))
    result = client.post("/api/delivery/quote", headers=customer_headers, json=payload)
    assert result.status_code == 200 and result.json()["delivery_charge"] == "120.00"


def test_serviceability_lists_parse_from_environment():
    settings = Settings(app_env="test", jwt_secret_key="x" * 40,
                        fresh_anjeer_serviceable_pin_codes="518001, 518002",
                        dried_anjeer_serviceable_pin_codes="110001")
    assert settings.fresh_anjeer_serviceable_pin_codes == ["518001", "518002"]
    assert settings.dried_anjeer_serviceable_pin_codes == ["110001"]
