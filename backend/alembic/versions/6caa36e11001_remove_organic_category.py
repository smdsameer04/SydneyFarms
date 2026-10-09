"""remove Organic category and migrate existing produce

Revision ID: 6caa36e11001
Revises: 1084e77ec483
Create Date: 2026-10-06 18:20:00
"""
from alembic import op
import sqlalchemy as sa

revision = "6caa36e11001"
down_revision = "1084e77ec483"
branch_labels = None
depends_on = None


NEW_CATEGORIES_CHECK = "lower(name) NOT IN ('organic', 'grains', 'farm essentials', 'farm-essentials')"
NEW_PRODUCTS_CHECK = "lower(category) NOT IN ('organic', 'grains', 'farm essentials', 'farm-essentials')"

def upgrade() -> None:
    bind = op.get_bind()
    bind.execute(sa.text("UPDATE products SET category='Vegetables', name='Fresh Spinach', slug='fresh-spinach', description='Tender, nutrient-rich leaves picked fresh from the field.' WHERE lower(slug)='organic-spinach' OR (lower(name)='organic spinach' AND lower(category)='organic')"))
    bind.execute(sa.text("UPDATE products SET name='Fresh Green Beans', slug='fresh-green-beans', description='Bright green beans with a satisfying farm-fresh crunch.' WHERE lower(slug)='organic-green-beans' OR lower(name)='organic green beans'"))
    bind.execute(sa.text("UPDATE products SET category='Vegetables' WHERE lower(category)='organic'"))
    bind.execute(sa.text("UPDATE order_items SET product_name='Fresh Spinach' WHERE lower(product_name)='organic spinach'"))
    bind.execute(sa.text("UPDATE order_items SET product_name='Fresh Green Beans' WHERE lower(product_name)='organic green beans'"))
    bind.execute(sa.text("DELETE FROM categories WHERE lower(name)='organic' OR lower(slug)='organic'"))
    with op.batch_alter_table("categories") as batch:
        batch.create_check_constraint("ck_category_allowed", NEW_CATEGORIES_CHECK)
    with op.batch_alter_table("products") as batch:
        batch.create_check_constraint("ck_product_category_allowed", NEW_PRODUCTS_CHECK)


def downgrade() -> None:
    with op.batch_alter_table("products") as batch:
        batch.drop_constraint("ck_product_category_allowed", type_="check")
    with op.batch_alter_table("categories") as batch:
        batch.drop_constraint("ck_category_allowed", type_="check")
