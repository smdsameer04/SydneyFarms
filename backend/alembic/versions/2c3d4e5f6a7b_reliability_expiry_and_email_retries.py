"""add payment reservation expiry and email retry state

Revision ID: 2c3d4e5f6a7b
Revises: 7da1b2c3e4f5
"""
from alembic import op
import sqlalchemy as sa
from datetime import timedelta
import uuid

revision = "2c3d4e5f6a7b"
down_revision = "7da1b2c3e4f5"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("orders") as batch:
        batch.add_column(sa.Column("reservation_expires_at", sa.DateTime(timezone=True), nullable=True))
        batch.create_index("ix_orders_reservation_expires_at", ["reservation_expires_at"])
    with op.batch_alter_table("email_notifications") as batch:
        batch.add_column(sa.Column("attempt_count", sa.Integer(), server_default="0", nullable=False))
        batch.add_column(sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=True))
        batch.create_index("ix_email_notifications_next_attempt_at", ["next_attempt_at"])
    op.create_table("payment_attempts",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column("order_id", sa.String(length=36), sa.ForeignKey("orders.id", ondelete="CASCADE"), nullable=False),
        sa.Column("provider_order_id", sa.String(length=80), nullable=False),
        sa.Column("payment_id", sa.String(length=80), nullable=True),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False))
    op.create_index("ix_payment_attempts_order_id", "payment_attempts", ["order_id"])
    op.create_index("ix_payment_attempts_provider_order_id", "payment_attempts", ["provider_order_id"], unique=True)
    op.create_index("ix_payment_attempts_payment_id", "payment_attempts", ["payment_id"], unique=True)
    bind = op.get_bind()
    orders = sa.table("orders",
        sa.column("id", sa.String), sa.column("payment_order_id", sa.String), sa.column("payment_id", sa.String),
        sa.column("payment_status", sa.String), sa.column("reservation_expires_at", sa.DateTime(timezone=True)),
        sa.column("created_at", sa.DateTime(timezone=True)))
    attempts = sa.table("payment_attempts",
        sa.column("id", sa.String), sa.column("order_id", sa.String), sa.column("provider_order_id", sa.String),
        sa.column("payment_id", sa.String), sa.column("status", sa.String), sa.column("expires_at", sa.DateTime(timezone=True)))
    for order in bind.execute(sa.select(orders).where(orders.c.payment_order_id.is_not(None))).mappings():
        expires = order["reservation_expires_at"] or (order["created_at"] + timedelta(minutes=15))
        status = "paid" if order["payment_status"] == "paid" else "failed" if order["payment_status"] == "failed" else "pending"
        bind.execute(attempts.insert().values(id=str(uuid.uuid4()), order_id=order["id"],
            provider_order_id=order["payment_order_id"], payment_id=order["payment_id"], status=status, expires_at=expires))


def downgrade() -> None:
    op.drop_index("ix_payment_attempts_payment_id", table_name="payment_attempts")
    op.drop_index("ix_payment_attempts_provider_order_id", table_name="payment_attempts")
    op.drop_index("ix_payment_attempts_order_id", table_name="payment_attempts")
    op.drop_table("payment_attempts")
    with op.batch_alter_table("email_notifications") as batch:
        batch.drop_index("ix_email_notifications_next_attempt_at")
        batch.drop_column("next_attempt_at")
        batch.drop_column("attempt_count")
    with op.batch_alter_table("orders") as batch:
        batch.drop_index("ix_orders_reservation_expires_at")
        batch.drop_column("reservation_expires_at")
