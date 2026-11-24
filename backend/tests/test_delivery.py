from decimal import Decimal
from types import SimpleNamespace

import pytest

from app import delivery
from app.delivery import DeliveryItem, DeliveryRuleUnavailable, calculate_delivery
from app.core.config import Settings


@pytest.fixture(autouse=True)
def configured_serviceability(monkeypatch):
    monkeypatch.setattr(delivery, "get_settings", lambda: SimpleNamespace(
        fresh_anjeer_serviceable_pin_codes=["518001"],
        dried_anjeer_serviceable_pin_codes=["518001", "110001"],
        kurnool_city_pin_codes=["518001"],
        dried_delivery_exact_1000=None,
        dried_delivery_exact_2000=None,
        combined_delivery_exact_1000=None,
        combined_delivery_exact_2000=None,
    ))


def item(slug, amount, *, category="Fruits", weight="1 kg", quantity=1):
    return DeliveryItem(slug, category, weight, quantity, Decimal(amount))


def quote(rows, subtotal, *, city="Kurnool", state="Andhra Pradesh", pin="518001", country="India"):
    return calculate_delivery(rows, subtotal=Decimal(subtotal), country=country, state=state,
                              city=city, postal_code=pin)


def test_fresh_anjeer_price_quantity_and_delivery_rule():
    result = quote([item("anjeer-figs", "400", weight="0.5 kg", quantity=4)], "400")
    assert result.charge == Decimal("120.00")
    with pytest.raises(DeliveryRuleUnavailable, match="2 kg minimum"):
        quote([item("anjeer-figs", "300", weight="0.5 kg", quantity=3)], "300")


def test_dried_anjeer_charges_and_unresolved_boundaries():
    assert quote([item("dried-anjeer", "1500")], "1500").charge == Decimal("150.00")
    assert quote([item("dried-anjeer", "2001")], "2001").charge == Decimal("0.00")
    for amount in ("999", "1000", "2000"):
        with pytest.raises(DeliveryRuleUnavailable):
            quote([item("dried-anjeer", amount)], amount)


def test_combined_anjeer_uses_one_charge_and_unresolved_exact_boundary():
    rows = [item("anjeer-figs", "400", weight="0.5 kg", quantity=4), item("dried-anjeer", "1000")]
    assert quote(rows, "1400").charge == Decimal("150.00")
    assert quote([*rows, item("dried-anjeer", "700")], "2100").charge == Decimal("0.00")
    with pytest.raises(DeliveryRuleUnavailable):
        quote([item("anjeer-figs", "1000", weight="0.5 kg", quantity=4), item("dried-anjeer", "1000")], "2000")


def test_serviceability_fails_closed_for_unconfigured_or_unlisted_pin():
    with pytest.raises(DeliveryRuleUnavailable, match="not currently confirmed"):
        quote([item("dried-anjeer", "1500")], "1500", pin="999999")
    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setattr(delivery, "get_settings", lambda: SimpleNamespace(
        fresh_anjeer_serviceable_pin_codes=[], dried_anjeer_serviceable_pin_codes=[],
        kurnool_city_pin_codes=[], dried_delivery_exact_1000=None, dried_delivery_exact_2000=None,
        combined_delivery_exact_1000=None, combined_delivery_exact_2000=None,
    ))
    try:
        with pytest.raises(DeliveryRuleUnavailable, match="not been configured"):
            quote([item("dried-anjeer", "1500")], "1500")
    finally:
        monkeypatch.undo()


def test_milk_and_vegetables_are_limited_to_configured_kurnool_pins():
    tomato = item("fresh-tomatoes", "400", category="Vegetables")
    assert quote([tomato], "400").charge == Decimal("40.00")
    with pytest.raises(DeliveryRuleUnavailable, match="Kurnool city"):
        quote([tomato], "400", city="Hyderabad")
    with pytest.raises(DeliveryRuleUnavailable, match="not currently confirmed"):
        quote([tomato], "400", pin="500001")


def test_local_product_combined_with_anjeer_requires_unfinalized_rule():
    rows = [item("dried-anjeer", "1500"), item("farm-fresh-milk", "65", category="Dairy")]
    with pytest.raises(DeliveryRuleUnavailable, match="mixed local"):
        quote(rows, "1565")


def test_unchanged_catalogue_uses_existing_delivery_rule():
    assert quote([item("fresh-apples", "400")], "400", country="Australia").charge == Decimal("40.00")
    assert quote([item("fresh-apples", "499")], "499", country="Australia").charge == Decimal("0.00")


def test_delivery_quote_uses_current_backend_cart_price_and_serviceability(client, customer_headers, db_session, monkeypatch):
    from app.models import Product, ProductVariant

    product = Product(name="Fresh Anjeer", slug="anjeer-figs", description="Fresh figs", category="Fruits",
                      price=200, stock=0, image="", active=True)
    db_session.add(product)
    db_session.flush()
    variant = ProductVariant(product_id=product.id, weight="0.5 kg", price=100, stock=0, active=True)
    db_session.add(variant)
    db_session.commit()
    monkeypatch.setattr(delivery, "get_settings", lambda: SimpleNamespace(
        fresh_anjeer_serviceable_pin_codes=["518001"], dried_anjeer_serviceable_pin_codes=["518001"],
        kurnool_city_pin_codes=["518001"], dried_delivery_exact_1000=None, dried_delivery_exact_2000=None,
        combined_delivery_exact_1000=None, combined_delivery_exact_2000=None,
    ))
    added = client.post("/api/cart/items", headers=customer_headers,
                        json={"product_id": product.id, "variant_id": variant.id, "quantity": 4})
    assert added.status_code == 200 and added.json()["subtotal"] == "400.00"
    payload = {"shipping_name": "Test Customer", "shipping_phone": "+911234567890",
               "shipping_email": "customer@example.com", "address": "Farm Road 12", "city": "Kurnool",
               "state": "Andhra Pradesh", "postal_code": "518001", "country": "India"}
    result = client.post("/api/delivery/quote", headers=customer_headers, json=payload)
    assert result.status_code == 200
    assert result.json()["subtotal"] == "400.00"
    assert result.json()["delivery_charge"] == "120.00"
    payload["postal_code"] = "999999"
    assert client.post("/api/delivery/quote", headers=customer_headers, json=payload).status_code == 409


def test_public_pin_checker_only_confirms_configured_serviceability(client, db_session):
    response = client.post("/api/delivery/check", json={
        "slug": "fresh-tomatoes", "postal_code": "518001", "city": "Kurnool", "state": "Andhra Pradesh",
    })
    assert response.status_code == 200
    assert response.json() == {"eligible": True, "message": "Delivery is available for this configured Kurnool city PIN code."}
    outside = client.post("/api/delivery/check", json={
        "slug": "fresh-tomatoes", "postal_code": "500001", "city": "Hyderabad", "state": "Telangana",
    })
    assert outside.status_code == 200 and outside.json()["eligible"] is False


def test_serviceability_lists_are_environment_friendly_and_boundary_rules_optional():
    settings = Settings(app_env="test", jwt_secret_key="x" * 40,
                        fresh_anjeer_serviceable_pin_codes="518001, 518002",
                        dried_anjeer_serviceable_pin_codes="110001")
    assert settings.fresh_anjeer_serviceable_pin_codes == ["518001", "518002"]
    assert settings.dried_anjeer_serviceable_pin_codes == ["110001"]
    assert settings.dried_delivery_exact_1000 is None
