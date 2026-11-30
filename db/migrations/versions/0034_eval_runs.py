"""eval_runs: one row per replay evaluation run (research/evaluate.py, M33).

Downgrading drops the table."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0034_eval_runs"
down_revision = "0030_card_marks_signal"  # on merge: the newest revision at that time
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "eval_runs",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("mode", sa.String(12), nullable=False),
        sa.Column("bank_sha256", sa.String(64), nullable=False),
        sa.Column("rules", JSONB, nullable=False),
        sa.Column("rules_key", sa.String(64), nullable=False),
        sa.Column("commit", sa.String(40), nullable=False),
        sa.Column("dirty", sa.Boolean, nullable=False),
        sa.Column("official", sa.Boolean, nullable=False),
        sa.Column("practice", sa.Boolean, nullable=False),
        sa.Column("case_prints", JSONB, nullable=False),
        sa.Column("result", JSONB, nullable=False),
    )


def downgrade():
    op.drop_table("eval_runs")
