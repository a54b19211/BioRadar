"""card_marks.signal_id: a mark follows the signal, so it stays when the card is written again.

Old rows are filled from their card, then the column is NOT NULL. Downgrading drops the column."""

import sqlalchemy as sa
from alembic import op

revision = "0030_card_marks_signal"
down_revision = "0029_insight_runs"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("card_marks", sa.Column("signal_id", sa.String(36), nullable=True))
    op.execute(
        "update card_marks set signal_id = "
        "(select signal_id from insight_cards where insight_cards.id = card_marks.card_id)"
    )
    with op.batch_alter_table("card_marks") as batch:
        batch.alter_column("signal_id", existing_type=sa.String(36), nullable=False)
        batch.create_foreign_key("fk_card_marks_signal_id", "insight_signals", ["signal_id"], ["id"])
    op.create_index("ix_card_marks_signal_id", "card_marks", ["signal_id"])


def downgrade():
    op.drop_index("ix_card_marks_signal_id", table_name="card_marks")
    with op.batch_alter_table("card_marks") as batch:
        batch.drop_constraint("fk_card_marks_signal_id", type_="foreignkey")
        batch.drop_column("signal_id")
