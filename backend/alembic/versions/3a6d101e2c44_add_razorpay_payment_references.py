"""add Razorpay payment references and webhook idempotency

Revision ID: 3a6d101e2c44
Revises: 6caa36e11001
"""
from alembic import op
import sqlalchemy as sa

revision = "3a6d101e2c44"
down_revision = "6caa36e11001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("orders", sa.Column("payment_provider", sa.String(length=32), nullable=True))
    op.add_column("orders", sa.Column("payment_order_id", sa.String(length=80), nullable=True))
    op.add_column("orders", sa.Column("payment_id", sa.String(length=80), nullable=True))
    op.add_column("orders", sa.Column("paid_at", sa.DateTime(timezone=True), nullable=True))
    op.create_index("ix_orders_payment_order_id", "orders", ["payment_order_id"], unique=True)
    op.create_index("ix_orders_payment_id", "orders", ["payment_id"], unique=True)
    op.create_table("payment_webhook_events",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column("provider_event_id", sa.String(length=120), nullable=False, unique=True),
        sa.Column("received_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False))
    op.create_index("ix_payment_webhook_events_provider_event_id", "payment_webhook_events", ["provider_event_id"], unique=True)


def downgrade() -> None:
    op.drop_index("ix_payment_webhook_events_provider_event_id", table_name="payment_webhook_events")
    op.drop_table("payment_webhook_events")
    op.drop_index("ix_orders_payment_id", table_name="orders")
    op.drop_index("ix_orders_payment_order_id", table_name="orders")
    op.drop_column("orders", "paid_at")
    op.drop_column("orders", "payment_id")
    op.drop_column("orders", "payment_order_id")
    op.drop_column("orders", "payment_provider")
