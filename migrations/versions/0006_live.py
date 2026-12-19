"""Live grounding: watches, seen videos and reader feedback.

Revision ID: 0006
Revises: 0005

Migration 0001 builds tables from the current models, so on a brand-new database these already exist.
"""
import sqlalchemy as sa
from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    have = set(sa.inspect(op.get_bind()).get_table_names())
    if "watches" not in have:
        op.create_table(
            "watches",
            sa.Column("id", sa.Integer, primary_key=True),
            sa.Column("query", sa.String(200), nullable=False),
            sa.Column("place", sa.String(120)),
            sa.Column("topic", sa.String(40)),
            sa.Column("active", sa.Boolean, nullable=False, server_default=sa.true()),
            sa.Column("every_minutes", sa.Integer, nullable=False, server_default="60"),
            sa.Column("max_per_run", sa.Integer, nullable=False, server_default="5"),
            sa.Column("last_run_at", sa.DateTime),
            sa.Column("last_found", sa.Integer, nullable=False, server_default="0"),
            sa.Column("created_at", sa.DateTime),
        )
        op.create_index("ix_watches_active_last_run", "watches", ["active", "last_run_at"])
    if "seen_videos" not in have:
        op.create_table(
            "seen_videos",
            sa.Column("id", sa.Integer, primary_key=True),
            sa.Column("url", sa.String(500), nullable=False),
            sa.Column("video_id", sa.String(64)),
            sa.Column("watch_id", sa.Integer, sa.ForeignKey("watches.id")),
            sa.Column("title", sa.Text),
            sa.Column("channel", sa.String(200)),
            sa.Column("published_at", sa.DateTime),
            sa.Column("queued", sa.Boolean, nullable=False, server_default=sa.false()),
            sa.Column("first_seen", sa.DateTime),
        )
        op.create_index("ix_seen_videos_url", "seen_videos", ["url"], unique=True)
        op.create_index("ix_seen_videos_video_id", "seen_videos", ["video_id"])
    if "claim_feedback" not in have:
        op.create_table(
            "claim_feedback",
            sa.Column("id", sa.Integer, primary_key=True),
            sa.Column("item_id", sa.Integer, sa.ForeignKey("items.id", ondelete="CASCADE"), nullable=False),
            sa.Column("verdict", sa.String(16), nullable=False),
            sa.Column("note", sa.Text),
            sa.Column("client", sa.String(64)),
            sa.Column("created_at", sa.DateTime),
        )
        op.create_index("ix_claim_feedback_item_id", "claim_feedback", ["item_id"])
        op.create_index("ix_claim_feedback_created_at", "claim_feedback", ["created_at"])
        op.create_index("ix_feedback_item_verdict", "claim_feedback", ["item_id", "verdict"])


def downgrade() -> None:
    op.drop_table("claim_feedback")
    op.drop_table("seen_videos")
    op.drop_table("watches")
