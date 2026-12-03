"""Stage 2 Wave 1 (T2-03 A1/A2): monitor watchlists, events (Interface b), personal reads, weekly exclusions.

Adds five Line-1 monitoring tables (3-tier sources, 6 categories, overrides, 4-state reads)."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0035_monitor_watchlists_and_events"
down_revision = "0034_review_groups"
branch_labels = None
depends_on = None

JsonCol = sa.JSON().with_variant(JSONB(), "postgresql")


def upgrade():
    op.create_table(
        "monitor_watchlists",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("workspace_id", sa.String(40), nullable=False),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("owner_type", sa.String(16), nullable=False),
        sa.Column("owner_id", sa.String(80), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_monitor_watchlists_workspace_id", "monitor_watchlists", ["workspace_id"])

    op.create_table(
        "monitor_watchlist_items",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("watchlist_id", sa.String(36), sa.ForeignKey("monitor_watchlists.id"), nullable=False),
        sa.Column("seq_no", sa.Integer(), nullable=True),
        sa.Column("entity_name", sa.String(200), nullable=False),
        sa.Column("entity_name_nfkc", sa.String(200), nullable=False),
        sa.Column("short_names", JsonCol, nullable=False),
        sa.Column("former_names", JsonCol, nullable=False),
        sa.Column("english_names", JsonCol, nullable=False),
        sa.Column("stock_or_credit_code", sa.String(64), nullable=True),
        sa.Column("key_subsidiaries", JsonCol, nullable=False),
        sa.Column("tier", sa.String(24), nullable=False),
        sa.Column("object_layer", sa.String(24), nullable=False),
        sa.Column("object_id", sa.String(160), nullable=True),
        sa.Column("scope_mode", sa.String(32), nullable=False),
        sa.Column("verification_status", sa.String(24), nullable=False),
        sa.Column("review_hints", JsonCol, nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("watchlist_id", "entity_name_nfkc", name="uq_monitor_wl_item"),
    )
    op.create_index("ix_monitor_watchlist_items_watchlist_id", "monitor_watchlist_items", ["watchlist_id"])
    op.create_index(
        "ix_monitor_watchlist_items_entity_name_nfkc", "monitor_watchlist_items", ["entity_name_nfkc"]
    )
    op.create_index("ix_monitor_watchlist_items_object_id", "monitor_watchlist_items", ["object_id"])

    op.create_table(
        "monitor_events",
        sa.Column("event_id", sa.String(64), primary_key=True),
        sa.Column("workspace_id", sa.String(40), nullable=False),
        sa.Column("object_id", sa.String(160), nullable=False),
        sa.Column("object_layer", sa.String(24), nullable=False),
        sa.Column("object_name", sa.String(240), nullable=False),
        sa.Column("drug_name", sa.String(200), nullable=True),
        sa.Column("actor_role", sa.String(40), nullable=False),
        sa.Column("event_kind", sa.String(48), nullable=False),
        sa.Column("source_tier", sa.String(32), nullable=False),
        sa.Column("primary_category", sa.String(32), nullable=False),
        sa.Column("category_override", sa.String(32), nullable=True),
        sa.Column("category_override_by", sa.String(80), nullable=True),
        sa.Column("category_override_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("topic_code", sa.String(40), nullable=True),
        sa.Column("category_tags", JsonCol, nullable=False),
        sa.Column("source", sa.String(64), nullable=False),
        sa.Column("source_record_id", sa.String(400), nullable=False),
        sa.Column("version_id", sa.String(128), nullable=False),
        sa.Column("original_url", sa.String(500), nullable=True),
        sa.Column("original_path", sa.String(240), nullable=True),
        sa.Column("provenance", JsonCol, nullable=False),
        sa.Column("disclosed_date_cst", sa.String(10), nullable=False),
        sa.Column("disclosed_at_raw", sa.String(64), nullable=True),
        sa.Column("collected_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("late_arrival_note", sa.String(64), nullable=True),
        sa.Column("summary_zh", sa.Text(), nullable=False),
        sa.Column("ai_condensed_title", sa.String(300), nullable=True),
        sa.Column("ai_condensed_points", JsonCol, nullable=False),
        sa.Column("ai_condensed_verified", sa.Boolean(), nullable=False),
        sa.Column("group_id", sa.String(64), nullable=True),
        sa.Column("parse_gate_held", sa.Boolean(), nullable=False),
        sa.Column("result_nature", sa.String(12), nullable=False),
        sa.Column("related_clues", JsonCol, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_monitor_events_workspace_id", "monitor_events", ["workspace_id"])
    op.create_index("ix_monitor_events_object_id", "monitor_events", ["object_id"])
    op.create_index("ix_monitor_events_drug_name", "monitor_events", ["drug_name"])
    op.create_index("ix_monitor_events_source_tier", "monitor_events", ["source_tier"])
    op.create_index("ix_monitor_events_primary_category", "monitor_events", ["primary_category"])
    op.create_index("ix_monitor_events_topic_code", "monitor_events", ["topic_code"])
    op.create_index("ix_monitor_events_source", "monitor_events", ["source"])
    op.create_index("ix_monitor_events_version_id", "monitor_events", ["version_id"])
    op.create_index("ix_monitor_events_disclosed_date_cst", "monitor_events", ["disclosed_date_cst"])
    op.create_index("ix_monitor_events_group_id", "monitor_events", ["group_id"])

    op.create_table(
        "monitor_event_reads",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("event_id", sa.String(64), sa.ForeignKey("monitor_events.event_id"), nullable=False),
        sa.Column("user_id", sa.String(80), nullable=False),
        sa.Column("state", sa.String(16), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("event_id", "user_id", name="uq_monitor_event_user"),
    )
    op.create_index("ix_monitor_event_reads_event_id", "monitor_event_reads", ["event_id"])
    op.create_index("ix_monitor_event_reads_user_id", "monitor_event_reads", ["user_id"])

    op.create_table(
        "monitor_weekly_exclusions",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("watchlist_id", sa.String(36), sa.ForeignKey("monitor_watchlists.id"), nullable=False),
        sa.Column("week_start", sa.String(10), nullable=False),
        sa.Column("event_id", sa.String(64), sa.ForeignKey("monitor_events.event_id"), nullable=False),
        sa.Column("reason", sa.String(200), nullable=False),
        sa.Column("excluded_by", sa.String(80), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("watchlist_id", "week_start", "event_id", name="uq_monitor_weekly_excl"),
    )
    op.create_index(
        "ix_monitor_weekly_exclusions_watchlist_id", "monitor_weekly_exclusions", ["watchlist_id"]
    )
    op.create_index("ix_monitor_weekly_exclusions_week_start", "monitor_weekly_exclusions", ["week_start"])
    op.create_index("ix_monitor_weekly_exclusions_event_id", "monitor_weekly_exclusions", ["event_id"])


def downgrade():
    op.drop_table("monitor_weekly_exclusions")
    op.drop_table("monitor_event_reads")
    op.drop_table("monitor_events")
    op.drop_table("monitor_watchlist_items")
    op.drop_table("monitor_watchlists")
