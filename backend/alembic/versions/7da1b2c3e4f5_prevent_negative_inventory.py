"""prevent negative product and variant stock

Revision ID: 7da1b2c3e4f5
Revises: 4bf312a8095d
"""
from alembic import op
import sqlalchemy as sa

revision = "7da1b2c3e4f5"
down_revision = "4bf312a8095d"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("products") as batch:
        batch.create_check_constraint("ck_product_stock_nonnegative", "stock >= 0")
    with op.batch_alter_table("product_variants") as batch:
        batch.create_check_constraint("ck_variant_stock_nonnegative", "stock >= 0")


def downgrade() -> None:
    with op.batch_alter_table("product_variants") as batch:
        batch.drop_constraint("ck_variant_stock_nonnegative", type_="check")
    with op.batch_alter_table("products") as batch:
        batch.drop_constraint("ck_product_stock_nonnegative", type_="check")
