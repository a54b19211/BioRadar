"""M60: what followed a person's judgment (judgment_follow), and the reason on a signal's history row.

Both only added; no existing row is changed (the new column defaults to the empty string, the old meaning).
Follows 0032_insight_group_states. Downgrading drops the table and the column."""

import sqlalchemy as sa
from alembic import op

revision = "0033_judgments"
down_revision = "0032_insight_group_states"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "insight_signal_history", sa.Column("reason", sa.String(80), nullable=False, server_default="")
    )
    op.create_table(
        "judgment_follow",
        sa.Column("judgment_id", sa.Integer(), primary_key=True, autoincrement=False),
        sa.Column("kind", sa.String(20), nullable=False),
        sa.Column("object_id", sa.String(300), nullable=False),
        sa.Column("state", sa.String(10), nullable=False),
        sa.Column("week", sa.Date()),
        sa.Column("signals_rejudged", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("cards_rewritten", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("failed", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("detail", sa.JSON()),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
    )


def downgrade():
    op.drop_table("judgment_follow")
    op.drop_column("insight_signal_history", "reason")
