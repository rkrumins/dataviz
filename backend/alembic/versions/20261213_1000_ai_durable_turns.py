"""ai_turns: answers that outlive the connection that asked for them

One row per answer being made: who it is for, the replica running it, a heartbeat and a
snapshot of what it has said so far. A reader who reconnects follows it from here; a turn whose
heartbeat stops is settled as interrupted; a person's running turns are counted here, across
replicas, for the concurrent-answer limit (``backend/ai_service/agent/turns.py``).

Revision ID: 20261213_1000_ai_durable_turns
Revises: 20261212_1000_merge_ai
Create Date: 2026-12-13 10:00:00+00:00

"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision: str = '20261213_1000_ai_durable_turns'
down_revision: Union[str, None] = '20261212_1000_merge_ai'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _bound_lock_wait() -> None:
    if op.get_bind().dialect.name == "postgresql":
        op.execute("SET LOCAL lock_timeout = '5s'")


def upgrade() -> None:
    _bound_lock_wait()
    if not sa.inspect(op.get_bind()).has_table("ai_turns"):
        op.create_table(
            "ai_turns",
            sa.Column("id", sa.Text(), primary_key=True),
            sa.Column("conversation_id", sa.Text(), nullable=False),
            sa.Column("user_id", sa.Text(), nullable=False),
            sa.Column("status", sa.Text(), nullable=False, server_default="running"),
            sa.Column("replica", sa.Text(), nullable=False, server_default=""),
            sa.Column("heartbeat_at", sa.Text(), nullable=False),
            sa.Column("cancel_requested", sa.Boolean(), nullable=False, server_default=sa.false()),
            sa.Column("snapshot", sa.Text(), nullable=False, server_default="{}"),
            sa.Column("started_at", sa.Text(), nullable=False),
            sa.Column("finished_at", sa.Text(), nullable=True),
        )
    op.create_index("idx_ai_turns_user_status", "ai_turns", ["user_id", "status"], if_not_exists=True)
    op.create_index("idx_ai_turns_conversation", "ai_turns", ["conversation_id", "status"],
                    if_not_exists=True)


def downgrade() -> None:
    _bound_lock_wait()
    op.execute("DROP TABLE IF EXISTS ai_turns")
