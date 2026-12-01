"""Public review: groups, an account number per user (public_id, the only thing Atlas stores about a person),
must_change_password, and the failed-sign-in count with its lock.

Only added. Old accounts get a public_id here. Follows 0033_judgments. Downgrading drops the columns and the table."""

import secrets

import sqlalchemy as sa
from alembic import op

revision = "0034_review_groups"
down_revision = "0033_judgments"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "groups",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("name", sa.String(80), nullable=False, unique=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.add_column("users", sa.Column("group_id", sa.Integer(), sa.ForeignKey("groups.id")))
    op.add_column("users", sa.Column("public_id", sa.String(12)))
    op.add_column(
        "users", sa.Column("must_change_password", sa.Boolean(), nullable=False, server_default=sa.false())
    )
    op.add_column("users", sa.Column("failed_logins", sa.Integer(), nullable=False, server_default="0"))
    op.add_column("users", sa.Column("locked_until", sa.DateTime(timezone=True)))
    users = sa.table("users", sa.column("id", sa.String), sa.column("public_id", sa.String))
    bind = op.get_bind()
    used = set()
    for (uid,) in bind.execute(sa.select(users.c.id)).all():
        pid = "u" + secrets.token_hex(3)
        while pid in used:
            pid = "u" + secrets.token_hex(3)
        used.add(pid)
        bind.execute(users.update().where(users.c.id == uid).values(public_id=pid))
    op.alter_column("users", "public_id", nullable=False)
    op.create_unique_constraint("uq_users_public_id", "users", ["public_id"])


def downgrade():
    op.drop_constraint("uq_users_public_id", "users", type_="unique")
    for col in ("locked_until", "failed_logins", "must_change_password", "public_id", "group_id"):
        op.drop_column("users", col)
    op.drop_table("groups")
