"""add nonnegative monetary and positive item quantity constraints

Revision ID: c71a2f9d8e40
Revises: f3c4d5e6a7b8
"""
from alembic import op

revision = "c71a2f9d8e40"
down_revision = "f3c4d5e6a7b8"
branch_labels = None
depends_on = None


def upgrade() -> None:
    constraints = (
        ("products", "ck_product_price_nonnegative", "price >= 0"),
        ("product_variants", "ck_variant_price_nonnegative", "price >= 0"),
        ("cart_items", "ck_cart_item_quantity_positive", "quantity > 0"),
        ("cart_items", "ck_cart_item_price_nonnegative", "price >= 0"),
        ("orders", "ck_order_amounts_nonnegative", "subtotal >= 0 AND delivery_charge >= 0 AND total >= 0"),
        ("order_items", "ck_order_item_quantity_positive", "quantity > 0"),
        ("order_items", "ck_order_item_amounts_nonnegative", "price >= 0 AND subtotal >= 0"),
    )
    for table, name, expression in constraints:
        with op.batch_alter_table(table) as batch:
            batch.create_check_constraint(name, expression)


def downgrade() -> None:
    constraints = (
        ("order_items", "ck_order_item_amounts_nonnegative"),
        ("order_items", "ck_order_item_quantity_positive"),
        ("orders", "ck_order_amounts_nonnegative"),
        ("cart_items", "ck_cart_item_price_nonnegative"),
        ("cart_items", "ck_cart_item_quantity_positive"),
        ("product_variants", "ck_variant_price_nonnegative"),
        ("products", "ck_product_price_nonnegative"),
    )
    for table, name in constraints:
        with op.batch_alter_table(table) as batch:
            batch.drop_constraint(name, type_="check")
