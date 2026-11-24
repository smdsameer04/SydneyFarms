"""Update the existing Fresh Anjeer row using its deployed legacy slug.

Revision ID: a12b7c4d9e20
Revises: d84f62a1b903
"""
from alembic import op
import sqlalchemy as sa
import uuid
from decimal import Decimal

revision = "a12b7c4d9e20"
down_revision = "d84f62a1b903"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    products = sa.table("products", sa.column("id", sa.String), sa.column("slug", sa.String),
                        sa.column("price", sa.Numeric), sa.column("image", sa.String))
    variants = sa.table("product_variants", sa.column("id", sa.String), sa.column("product_id", sa.String),
                        sa.column("weight", sa.String), sa.column("price", sa.Numeric),
                        sa.column("stock", sa.Integer), sa.column("active", sa.Boolean))
    product_id = bind.execute(sa.select(products.c.id).where(products.c.slug == "fresh-anjeer")).scalar_one_or_none()
    if product_id is None:
        return

    bind.execute(products.update().where(products.c.id == product_id).values(
        price=Decimal("200.00"), image="/products/fresh-anjeer.jpg"))
    existing = bind.execute(sa.select(variants.c.id, variants.c.weight)
                            .where(variants.c.product_id == product_id)).all()
    kilo_variants = [row for row in existing
                     if row.weight.strip().casefold().replace(" ", "") in {"1kg", "1000g", "1000gm", "1000grams"}]
    bind.execute(variants.update().where(variants.c.product_id == product_id).values(active=False))
    if kilo_variants:
        selected = kilo_variants[0]
        bind.execute(variants.update().where(variants.c.id == selected.id).values(price=Decimal("200.00"), active=True))
    else:
        bind.execute(variants.insert().values(id=str(uuid.uuid4()), product_id=product_id,
                                               weight="1 kg", price=Decimal("200.00"), stock=0, active=True))
