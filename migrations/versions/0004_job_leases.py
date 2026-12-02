"""Durable job queue: attempts, retry time, lock owner and heartbeat.

Revision ID: 0004
Revises: 0003

Migration 0001 builds tables from the current models, so on a brand-new database the columns already exist.
"""
import sqlalchemy as sa
from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None

COLUMNS = [
    ("attempts", sa.Integer, {"nullable": False, "server_default": "0"}),
    ("max_attempts", sa.Integer, {"nullable": False, "server_default": "3"}),
    ("run_after", sa.DateTime, {"nullable": True}),
    ("locked_by", sa.String(80), {"nullable": True}),
    ("started_at", sa.DateTime, {"nullable": True}),
    ("heartbeat_at", sa.DateTime, {"nullable": True}),
]


def upgrade() -> None:
    have = {c["name"] for c in sa.inspect(op.get_bind()).get_columns("jobs")}
    for name, typ, kw in COLUMNS:
        if name not in have:
            op.add_column("jobs", sa.Column(name, typ, **kw))
    existing = {i["name"] for i in sa.inspect(op.get_bind()).get_indexes("jobs")}
    if "ix_jobs_status_run_after" not in existing:
        op.create_index("ix_jobs_status_run_after", "jobs", ["status", "run_after"])


def downgrade() -> None:
    op.drop_index("ix_jobs_status_run_after", table_name="jobs")
    for name, _, _ in COLUMNS:
        op.drop_column("jobs", name)
