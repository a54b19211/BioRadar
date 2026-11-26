"""Insight cards (PRD 08): insight_signals (detector hits, one per signal type and fixed version),
insight_cards (the five-column card with BioCheck's result), card_marks (expert marks) and insight_cursors
(how far each detector read Fabric's change feed).

Downgrading drops the four tables and every card in them."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0027_insight_cards"
down_revision = "0026_drop_series_points"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "insight_signals",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("signal_type", sa.String(10), nullable=False),
        sa.Column("object_key", sa.String(100), nullable=False),
        sa.Column("version_id", sa.String(64), nullable=False),
        sa.Column("from_version_id", sa.String(64)),
        sa.Column("rules_version", sa.String(40), nullable=False),
        sa.Column("payload", JSONB, nullable=False),
        sa.Column("tags", JSONB, nullable=False),
        sa.Column("order_key", JSONB, nullable=False),
        sa.Column("card_state", sa.String(10), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("signal_type", "version_id"),
    )
    op.create_table(
        "insight_cards",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("signal_id", sa.String(36), sa.ForeignKey("insight_signals.id"), nullable=False),
        sa.Column("signal_type", sa.String(10), nullable=False),
        sa.Column("day", sa.String(10), nullable=False, index=True),
        sa.Column("status", sa.String(10), nullable=False),
        sa.Column("body", JSONB, nullable=False),
        sa.Column("check", JSONB, nullable=False),
        sa.Column("materials", JSONB, nullable=False),
        sa.Column("tags", JSONB, nullable=False),
        sa.Column("order_key", JSONB, nullable=False),
        sa.Column("rules_version", sa.String(40), nullable=False),
        sa.Column("model", sa.String(80)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_table(
        "card_marks",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("card_id", sa.String(36), sa.ForeignKey("insight_cards.id"), nullable=False, index=True),
        sa.Column("user_id", sa.String(36), nullable=False),
        sa.Column("user_name", sa.String(80), nullable=False),
        sa.Column("mark", sa.String(12), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_table(
        "insight_cursors",
        sa.Column("name", sa.String(20), primary_key=True),
        sa.Column("value", sa.Integer, nullable=False),
    )


def downgrade():
    for name in ("card_marks", "insight_cards", "insight_cursors", "insight_signals"):
        op.drop_table(name)
