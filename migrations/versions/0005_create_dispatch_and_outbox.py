"""create dispatch_offers and outbox_events tables

Revision ID: 0005_create_dispatch
Revises: 0004_create_riders
Create Date: 2026-12-22 21:40:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0005_create_dispatch"
down_revision: str | None = "0004_create_riders"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "dispatch_offers",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("order_id", sa.Uuid(), nullable=False),
        sa.Column("rider_id", sa.Uuid(), nullable=False),
        sa.Column(
            "status",
            sa.Enum(
                "PENDING",
                "ACCEPTED",
                "REJECTED",
                "EXPIRED",
                "CANCELLED",
                name="dispatch_offer_status",
                native_enum=False,
                length=32,
            ),
            nullable=False,
        ),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("responded_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["order_id"], ["orders.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["rider_id"], ["riders.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_dispatch_offers_order_id", "dispatch_offers", ["order_id"]
    )
    op.create_index(
        "ix_dispatch_offers_rider_id", "dispatch_offers", ["rider_id"]
    )
    op.create_index(
        "ix_dispatch_offers_status", "dispatch_offers", ["status"]
    )
    op.create_index(
        "ix_dispatch_offers_expires_at", "dispatch_offers", ["expires_at"]
    )
    op.create_index(
        "uq_dispatch_offers_one_pending_per_order",
        "dispatch_offers",
        ["order_id"],
        unique=True,
        sqlite_where=sa.text("status = 'PENDING'"),
        postgresql_where=sa.text("status = 'PENDING'"),
    )
    op.create_index(
        "uq_dispatch_offers_one_accepted_per_order",
        "dispatch_offers",
        ["order_id"],
        unique=True,
        sqlite_where=sa.text("status = 'ACCEPTED'"),
        postgresql_where=sa.text("status = 'ACCEPTED'"),
    )

    op.create_table(
        "outbox_events",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("event_type", sa.String(length=64), nullable=False),
        sa.Column("aggregate_id", sa.Uuid(), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column(
            "status",
            sa.Enum(
                "PENDING",
                "PUBLISHED",
                "FAILED",
                name="outbox_status",
                native_enum=False,
                length=32,
            ),
            nullable=False,
        ),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("CURRENT_TIMESTAMP"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_outbox_events_event_type", "outbox_events", ["event_type"]
    )
    op.create_index(
        "ix_outbox_events_aggregate_id", "outbox_events", ["aggregate_id"]
    )
    op.create_index("ix_outbox_events_status", "outbox_events", ["status"])


def downgrade() -> None:
    op.drop_index("ix_outbox_events_status", table_name="outbox_events")
    op.drop_index("ix_outbox_events_aggregate_id", table_name="outbox_events")
    op.drop_index("ix_outbox_events_event_type", table_name="outbox_events")
    op.drop_table("outbox_events")

    op.drop_index(
        "uq_dispatch_offers_one_accepted_per_order",
        table_name="dispatch_offers",
    )
    op.drop_index(
        "uq_dispatch_offers_one_pending_per_order",
        table_name="dispatch_offers",
    )
    op.drop_index("ix_dispatch_offers_expires_at", table_name="dispatch_offers")
    op.drop_index("ix_dispatch_offers_status", table_name="dispatch_offers")
    op.drop_index("ix_dispatch_offers_rider_id", table_name="dispatch_offers")
    op.drop_index("ix_dispatch_offers_order_id", table_name="dispatch_offers")
    op.drop_table("dispatch_offers")
