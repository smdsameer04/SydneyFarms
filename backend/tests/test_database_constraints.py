from decimal import Decimal

import pytest
from sqlalchemy.exc import IntegrityError

from app.models import Cart, CartItem, Order, OrderItem, OrderStatus, PaymentStatus, Product, ProductVariant, User


def _rejects_constraint(db_session, row):
    with pytest.raises(IntegrityError):
        with db_session.begin_nested():
            db_session.add(row)
            db_session.flush()


def test_nonnegative_prices_amounts_and_positive_line_quantities(db_session, product_ids):
    product_id, variant_id = product_ids
    user = db_session.query(User).filter_by(email="customer@example.com").one()
    product = db_session.get(Product, product_id)
    variant = db_session.get(ProductVariant, variant_id)
    cart = Cart(user_id=user.id)
    db_session.add(cart)
    db_session.flush()
    order = Order(user_id=user.id, order_number="SF-CHECK-CONSTRAINTS", subtotal=Decimal("80.00"),
        delivery_charge=Decimal("40.00"), total=Decimal("120.00"), payment_status=PaymentStatus.pending,
        order_status=OrderStatus.pending, shipping_name=user.name, shipping_phone=user.phone,
        shipping_email=user.email, address="1 Test Lane", city="Sydney", state="NSW",
        postal_code="2000", country="Australia")
    db_session.add(order)
    db_session.flush()

    _rejects_constraint(db_session, Product(name="Negative price", slug="negative-price", category="Vegetables", price=-1, stock=1, active=True))
    _rejects_constraint(db_session, ProductVariant(product_id=product.id, weight="negative", price=-1, stock=1, active=True))
    _rejects_constraint(db_session, CartItem(cart_id=cart.id, product_id=product.id, variant_id=variant.id, quantity=0, price=variant.price))
    _rejects_constraint(db_session, CartItem(cart_id=cart.id, product_id=product.id, variant_id=variant.id, quantity=1, price=-1))
    _rejects_constraint(db_session, Order(user_id=user.id, order_number="SF-NEGATIVE-TOTAL", subtotal=0,
        delivery_charge=0, total=-1, payment_status=PaymentStatus.pending, order_status=OrderStatus.pending,
        shipping_name=user.name, shipping_phone=user.phone, shipping_email=user.email, address="1 Test Lane",
        city="Sydney", state="NSW", postal_code="2000", country="Australia"))
    _rejects_constraint(db_session, OrderItem(order_id=order.id, product_id=product.id, variant_id=variant.id,
        product_name=product.name, weight=variant.weight, quantity=0, price=variant.price, subtotal=0))
    _rejects_constraint(db_session, OrderItem(order_id=order.id, product_id=product.id, variant_id=variant.id,
        product_name=product.name, weight=variant.weight, quantity=1, price=-1, subtotal=-1))
