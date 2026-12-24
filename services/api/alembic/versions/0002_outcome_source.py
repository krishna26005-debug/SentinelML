"""outcome source: primary outcomes and independent audit outcomes

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-24
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # existing rows are primary outcomes
    op.add_column(
        "outcome_events",
        sa.Column("source", sa.String(length=16), nullable=False, server_default="primary"),
    )
    op.create_check_constraint("ck_outcome_source", "outcome_events", "source IN ('primary', 'audit')")
    # an audit outcome may arrive at the same instant as the primary one
    op.drop_constraint("uq_outcome_arrival", "outcome_events", type_="unique")
    op.create_unique_constraint(
        "uq_outcome_arrival", "outcome_events", ["project_id", "prediction_id", "arrived_at", "source"]
    )


def downgrade() -> None:
    # audit outcomes have no place in the old schema
    op.execute("DELETE FROM outcome_events WHERE source = 'audit'")
    op.drop_constraint("uq_outcome_arrival", "outcome_events", type_="unique")
    op.create_unique_constraint(
        "uq_outcome_arrival", "outcome_events", ["project_id", "prediction_id", "arrived_at"]
    )
    op.drop_constraint("ck_outcome_source", "outcome_events", type_="check")
    op.drop_column("outcome_events", "source")
