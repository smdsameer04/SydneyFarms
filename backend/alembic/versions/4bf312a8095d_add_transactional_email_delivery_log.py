"""add idempotent transactional email delivery log

Revision ID: 4bf312a8095d
Revises: 3a6d101e2c44
"""
from alembic import op
import sqlalchemy as sa

revision = "4bf312a8095d"
down_revision = "3a6d101e2c44"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table("email_notifications",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column("dedupe_key", sa.String(length=180), nullable=False, unique=True),
        sa.Column("order_id", sa.String(length=36), sa.ForeignKey("orders.id", ondelete="SET NULL"), nullable=True),
        sa.Column("recipient", sa.String(length=254), nullable=False),
        sa.Column("notification_type", sa.String(length=40), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("error", sa.String(length=120), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False))
    op.create_index("ix_email_notifications_dedupe_key", "email_notifications", ["dedupe_key"], unique=True)
    op.create_index("ix_email_notifications_order_id", "email_notifications", ["order_id"])


def downgrade() -> None:
    op.drop_index("ix_email_notifications_order_id", table_name="email_notifications")
    op.drop_index("ix_email_notifications_dedupe_key", table_name="email_notifications")
    op.drop_table("email_notifications")
