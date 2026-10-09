"""remove redundant PostgreSQL unique constraints

Revision ID: f3c4d5e6a7b8
Revises: 2c3d4e5f6a7b
"""
from alembic import op
import sqlalchemy as sa


revision = "f3c4d5e6a7b8"
down_revision = "2c3d4e5f6a7b"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return

    inspector = sa.inspect(bind)
    for table, column, expected_index in (
        ("email_notifications", "dedupe_key", "ix_email_notifications_dedupe_key"),
        ("payment_webhook_events", "provider_event_id", "ix_payment_webhook_events_provider_event_id"),
    ):
        constraints = [constraint for constraint in inspector.get_unique_constraints(table)
                       if constraint["column_names"] == [column]]
        if not constraints:
            continue
        indexes = [index for index in inspector.get_indexes(table)
                   if index["name"] == expected_index and index["unique"]
                   and index["column_names"] == [column]]
        if not indexes:
            raise RuntimeError(f"Refusing to drop {table} unique constraint without its replacement unique index")
        for constraint in constraints:
            op.drop_constraint(constraint["name"], table, type_="unique")
        inspector = sa.inspect(bind)


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return
    for table, column, constraint_name in (
        ("email_notifications", "dedupe_key", "email_notifications_dedupe_key_key"),
        ("payment_webhook_events", "provider_event_id", "payment_webhook_events_provider_event_id_key"),
    ):
        op.create_unique_constraint(constraint_name, table, [column])
