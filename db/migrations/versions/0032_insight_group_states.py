"""insight_group_states: the slow state of each track, one row per track, quarter and Atlas snapshot (M15).

Written whole by research/slow.py --all. Downgrading drops the table.
When M33 (0031) is merged first, down_revision is set to 0031 at the merge."""

import sqlalchemy as sa
from alembic import op

revision = "0032_insight_group_states"
down_revision = "0030_card_marks_signal"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "insight_group_states",
        sa.Column("track_id", sa.String(60), nullable=False),
        sa.Column("period", sa.String(6), nullable=False),
        sa.Column("pull_id", sa.Integer(), nullable=False),
        sa.Column("value", sa.Integer(), nullable=False),
        sa.Column("baseline_max", sa.Integer()),
        sa.Column("state", sa.String(20), nullable=False),
        sa.Column("changed", sa.Boolean(), nullable=False),
        sa.Column("immature_drop", sa.Boolean(), nullable=False),
        sa.Column("provisional", sa.Boolean(), nullable=False),
        sa.Column("rules_version", sa.String(40), nullable=False),
        sa.Column("track_version", sa.String(40), nullable=False),
        sa.Column("as_of", sa.Date(), nullable=False),
        sa.Column("computed_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("track_id", "period", "pull_id"),
    )


def downgrade():
    op.drop_table("insight_group_states")
