"""Store only a SHA-256 hash of each user's sign-in token.

Revision ID: 0005
Revises: 0004

Existing users keep working: token_hash is filled with sha256(token) for every row, and then the plaintext
column is dropped. Migration 0001 builds tables from the current models, so on a brand-new database the table
already has token_hash and no token column, and this migration only checks that and returns.
"""
import hashlib

import sqlalchemy as sa
from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    cols = {c["name"] for c in sa.inspect(bind).get_columns("users")}
    if "token_hash" not in cols:
        op.add_column("users", sa.Column("token_hash", sa.String(64), nullable=True))
    if "token" in cols:
        for uid, token in bind.execute(sa.text("select id, token from users")).fetchall():
            if token:
                bind.execute(sa.text("update users set token_hash = :h where id = :i"),
                             {"h": hashlib.sha256(token.encode()).hexdigest(), "i": uid})
        old_indexes = [i["name"] for i in sa.inspect(bind).get_indexes("users") if i["column_names"] == ["token"]]
        with op.batch_alter_table("users") as batch:
            for name in old_indexes:
                batch.drop_index(name)
            batch.drop_column("token")
    if "ix_users_token_hash" not in {i["name"] for i in sa.inspect(bind).get_indexes("users")}:
        op.create_index("ix_users_token_hash", "users", ["token_hash"], unique=True)


def downgrade() -> None:
    raise NotImplementedError("sign-in tokens cannot be recovered from their hashes; restore from a backup instead")
