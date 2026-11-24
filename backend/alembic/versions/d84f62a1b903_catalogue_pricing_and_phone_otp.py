"""Update Anjeer catalogue and add one-time phone sign-in challenges.

Revision ID: d84f62a1b903
Revises: c71a2f9d8e40
"""
from alembic import op
import sqlalchemy as sa
import uuid
from decimal import Decimal

revision = "d84f62a1b903"
down_revision = "c71a2f9d8e40"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "phone_otp_challenges",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column("user_id", sa.String(length=36), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("phone_hash", sa.String(length=64), nullable=False),
        sa.Column("code_hash", sa.String(length=64), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("attempts", sa.Integer(), server_default="0", nullable=False),
        sa.Column("consumed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_phone_otp_challenges_user_id", "phone_otp_challenges", ["user_id"])
    op.create_index("ix_phone_otp_challenges_phone_hash", "phone_otp_challenges", ["phone_hash"], unique=True)

    bind = op.get_bind()
    products = sa.table("products", sa.column("id", sa.String), sa.column("slug", sa.String),
                        sa.column("price", sa.Numeric), sa.column("image", sa.String))
    variants = sa.table("product_variants", sa.column("id", sa.String), sa.column("product_id", sa.String),
                        sa.column("weight", sa.String), sa.column("price", sa.Numeric),
                        sa.column("stock", sa.Integer), sa.column("active", sa.Boolean))
    rules = {
        "anjeer-figs": (Decimal("200.00"), "/products/fresh-anjeer.jpg"),
        "dried-anjeer": (Decimal("900.00"), "/products/dried-anjeer.jpg"),
    }
    # The product rows and all historical variant/order rows are retained. Legacy
    # half-kilo variants are simply made unavailable for new cart and checkout use.
    for slug, (price, image) in rules.items():
        product_id = bind.execute(sa.select(products.c.id).where(products.c.slug == slug)).scalar_one_or_none()
        if product_id is None:
            continue
        bind.execute(products.update().where(products.c.id == product_id).values(price=price, image=image))
        existing = bind.execute(sa.select(variants.c.id, variants.c.weight).where(variants.c.product_id == product_id)).all()
        one_kg = [row for row in existing if row.weight.strip().casefold().replace(" ", "") in {"1kg", "1000g", "1000gm", "1000grams"}]
        bind.execute(variants.update().where(variants.c.product_id == product_id).values(active=False))
        if one_kg:
            selected = one_kg[0]
            bind.execute(variants.update().where(variants.c.id == selected.id).values(price=price, active=True))
            for duplicate in one_kg[1:]:
                bind.execute(variants.update().where(variants.c.id == duplicate.id).values(active=False))
        else:
            bind.execute(variants.insert().values(id=str(uuid.uuid4()), product_id=product_id, weight="1 kg",
                                                   price=price, stock=0, active=True))


def downgrade() -> None:
    op.drop_index("ix_phone_otp_challenges_phone_hash", table_name="phone_otp_challenges")
    op.drop_index("ix_phone_otp_challenges_user_id", table_name="phone_otp_challenges")
    op.drop_table("phone_otp_challenges")
