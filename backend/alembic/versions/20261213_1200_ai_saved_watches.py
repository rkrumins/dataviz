"""AI assistant: questions saved to a view, and impact watches

* ``ai_saved_questions``: a question kept on a view for everyone who can read it. Only its
  words: each reader's answer is made with their own permissions.
* ``ai_impact_watches``: what depends on an entity, as a person last saw it, so they are told
  when it changes. Checked with that person's permissions when they come back.

Revision ID: 20261213_1200_ai_saved_watches
Revises: 20261213_1100_ai_resilience
Create Date: 2026-12-13 12:00:00+00:00

"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision: str = '20261213_1200_ai_saved_watches'
down_revision: Union[str, None] = '20261213_1100_ai_resilience'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _bound_lock_wait() -> None:
    if op.get_bind().dialect.name == "postgresql":
        op.execute("SET LOCAL lock_timeout = '5s'")


def upgrade() -> None:
    _bound_lock_wait()
    inspector = sa.inspect(op.get_bind())
    if not inspector.has_table("ai_saved_questions"):
        op.create_table(
            "ai_saved_questions",
            sa.Column("id", sa.Text(), primary_key=True),
            sa.Column("view_id", sa.Text(), nullable=False),
            sa.Column("question", sa.Text(), nullable=False),
            sa.Column("created_by", sa.Text(), nullable=False),
            sa.Column("created_by_name", sa.Text(), nullable=True),
            sa.Column("created_at", sa.Text(), nullable=False),
        )
    op.create_index("idx_ai_saved_questions_view", "ai_saved_questions", ["view_id", "created_at"],
                    if_not_exists=True)
    if not inspector.has_table("ai_impact_watches"):
        op.create_table(
            "ai_impact_watches",
            sa.Column("id", sa.Text(), primary_key=True),
            sa.Column("user_id", sa.Text(), nullable=False),
            sa.Column("view_id", sa.Text(), nullable=False),
            sa.Column("target_urn", sa.Text(), nullable=False),
            sa.Column("target_name", sa.Text(), nullable=False),
            sa.Column("direction", sa.Text(), nullable=False),
            sa.Column("signature", sa.Text(), nullable=False),
            sa.Column("snapshot", sa.Text(), nullable=False, server_default="{}"),
            sa.Column("changes", sa.Text(), nullable=True),
            sa.Column("error", sa.Text(), nullable=True),
            sa.Column("created_at", sa.Text(), nullable=False),
            sa.Column("last_checked_at", sa.Text(), nullable=False),
            sa.Column("changed_at", sa.Text(), nullable=True),
            sa.Column("seen_at", sa.Text(), nullable=True),
        )
    op.create_index("idx_ai_impact_watches_user", "ai_impact_watches", ["user_id", "last_checked_at"],
                    if_not_exists=True)


def downgrade() -> None:
    _bound_lock_wait()
    op.execute("DROP TABLE IF EXISTS ai_impact_watches")
    op.execute("DROP TABLE IF EXISTS ai_saved_questions")
