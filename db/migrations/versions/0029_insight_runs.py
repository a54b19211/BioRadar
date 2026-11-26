"""insight_runs: one row per scheduled run of the insight job (daily intake, weekly cards).

Downgrading drops the table."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0029_insight_runs"
down_revision = "0028_s1_gates"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "insight_runs",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("kind", sa.String(10), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
        sa.Column("ok", sa.Boolean),
        sa.Column("counts", JSONB),
        sa.Column("error", sa.Text),
    )


def downgrade():
    op.drop_table("insight_runs")
