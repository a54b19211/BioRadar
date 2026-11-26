"""S1 gates: the signal's event class, disposition (card | listed | ledger), object gate, event date and week;
the card's week; and insight_signal_history, one row per evaluation of a signal under one rules version.

Downgrading drops the new columns and the history table."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0028_s1_gates"
down_revision = "0027_insight_cards"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("insight_signals", sa.Column("event_class", sa.String(20)))
    op.add_column("insight_signals", sa.Column("disposition", sa.String(20)))
    op.add_column("insight_signals", sa.Column("gate", JSONB))
    op.add_column("insight_signals", sa.Column("event_date", sa.Date))
    op.add_column("insight_signals", sa.Column("week", sa.Date))
    op.add_column("insight_cards", sa.Column("week", sa.Date))
    op.create_table(
        "insight_signal_history",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("signal_id", sa.String(36), sa.ForeignKey("insight_signals.id"), nullable=False),
        sa.Column("rules_version", sa.String(40), nullable=False),
        sa.Column("event_class", sa.String(20)),
        sa.Column("disposition", sa.String(20)),
        sa.Column("events", JSONB, nullable=False),
        sa.Column("gate", JSONB),
        sa.Column("card_status", sa.String(10)),
        sa.Column("evaluated_at", sa.DateTime(timezone=True), nullable=False),
    )


def downgrade():
    op.drop_table("insight_signal_history")
    op.drop_column("insight_cards", "week")
    for name in ("week", "event_date", "gate", "disposition", "event_class"):
        op.drop_column("insight_signals", name)
