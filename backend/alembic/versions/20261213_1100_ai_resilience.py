"""AI assistant: a fallback connection, conversation summaries, answer timings

* ``ai_settings.fallback_connection_id``: answers when the chat or fast connection can't be reached.
* ``ai_conversations.summary``, ``summary_through``: earlier messages, summarised, sent to the
  model instead of them.
* ``ai_messages.cached_input_tokens``, ``first_token_ms``, ``served_by`` and
  ``ai_usage_daily.cached_input_tokens``: what the prompt cache saved, how soon the first words
  came, and which connection answered.

Revision ID: 20261213_1100_ai_resilience
Revises: 20261213_1000_ai_durable_turns
Create Date: 2026-12-13 11:00:00+00:00

"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision: str = '20261213_1100_ai_resilience'
down_revision: Union[str, None] = '20261213_1000_ai_durable_turns'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_COLUMNS = (
    ("ai_settings", sa.Column("fallback_connection_id", sa.Text(), nullable=True)),
    ("ai_conversations", sa.Column("summary", sa.Text(), nullable=True)),
    ("ai_conversations", sa.Column("summary_through", sa.Text(), nullable=True)),
    ("ai_messages", sa.Column("cached_input_tokens", sa.Integer(), nullable=False, server_default="0")),
    ("ai_messages", sa.Column("first_token_ms", sa.Integer(), nullable=True)),
    ("ai_messages", sa.Column("served_by", sa.Text(), nullable=True)),
    ("ai_usage_daily", sa.Column("cached_input_tokens", sa.Integer(), nullable=False, server_default="0")),
)


def _bound_lock_wait() -> None:
    if op.get_bind().dialect.name == "postgresql":
        op.execute("SET LOCAL lock_timeout = '5s'")


def upgrade() -> None:
    _bound_lock_wait()
    inspector = sa.inspect(op.get_bind())
    for table, column in _COLUMNS:
        if column.name not in {c["name"] for c in inspector.get_columns(table)}:
            op.add_column(table, column)


def downgrade() -> None:
    _bound_lock_wait()
    inspector = sa.inspect(op.get_bind())
    for table, column in reversed(_COLUMNS):
        if column.name in {c["name"] for c in inspector.get_columns(table)}:
            op.drop_column(table, column.name)
