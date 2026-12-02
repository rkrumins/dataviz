"""The head pointers carry their version's identity: reads of current state through the heads.

``graphver.entity_heads`` gains a node's ``urn``, ``qualified_name`` and ``entity_type`` and an
edge's ``source_entity_id``, ``target_entity_id`` and ``edge_type`` — what its current version row
says the entity is — and four partial indexes on them (``models.HEADS_IDENTITY_INDEXES``). A read of
a branch's current state then finds the entities a urn, a qualified name or an edge's end names
through the heads, in one index probe each, rather than through every version of every entity that
ever carried the key, on every branch: the cost of an import that updates a graph no longer grows
with how many imports came before it (``heads_identity.py``).

What this revision does, in its transaction: adds the columns (nullable, nothing rewritten);
leaves 30% of each ``entity_heads`` partition's pages free when they are filled (fillfactor 70,
``models.HEADS_FILLFACTOR``), so a commit moving a head writes none of its indexes;
``graphs.heads_identity_at``, NULL for every graph already there and ``now()`` by default for those
made from here on; ``graphs.heads_identity_cursor``, where the backfill of a graph stopped, so it
resumes there; and ``trg_heads_identity``, which fills the columns from the version row for any
writer that doesn't set them itself — a release from before them, during a rolling deploy or after
a rollback. ``models.ensure_heads_identity`` does the same for a separate ``GRAPHVER_DB_URL``.

Then, outside the transaction, it builds the indexes online — ``ON ONLY`` the parent, each partition
``CONCURRENTLY``, then attached — for up to two minutes. What is left (a large store's indexes, and
backfilling the graphs made before the columns) the versioning worker's projection lane finishes in
the background (``heads_identity.maintain``). Until a graph is backfilled and the indexes are valid,
its reads search the version log, as before.

Revision ID: 20261205_1000_gv_heads_identity
Revises: 20261204_1100_merge_people
"""
from __future__ import annotations

import logging
import time
from typing import Union

from alembic import op
import sqlalchemy as sa

from backend.app.services.versioning import config as gv_config
from backend.app.services.versioning.models import HEADS_IDENTITY_COLUMNS, HEADS_IDENTITY_INDEXES

revision: str = "20261205_1000_gv_heads_identity"
down_revision: Union[str, None] = "20261204_1100_merge_people"
branch_labels = None
depends_on = None

logger = logging.getLogger("alembic.runtime.migration")

#: How long the revision builds the indexes before it leaves the rest to the worker.
_BUILD_SECS = 120


def _bound_lock_wait() -> None:
    """Wait at most five seconds for a lock: every commit writes ``entity_heads``, so a long holder
    makes the upgrade give up, to be run again, rather than queue those writes behind it."""
    if op.get_bind().dialect.name == "postgresql":
        op.execute("SET LOCAL lock_timeout = '5s'")


def upgrade() -> None:
    from backend.app.services.versioning.models import ensure_heads_fillfactor, ensure_heads_identity

    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return
    _bound_lock_wait()
    ensure_heads_identity(bind)
    ensure_heads_fillfactor(bind)
    if not sa.inspect(bind).has_table("entity_heads", schema=gv_config.graphver_schema()):
        return
    from backend.app.services.versioning.heads_identity import build_indexes_sync

    with op.get_context().autocommit_block():
        try:
            done = build_indexes_sync(bind, deadline=time.monotonic() + _BUILD_SECS)
        except Exception as exc:  # noqa: BLE001 — the worker builds what is left
            logger.warning("the heads' identity indexes were not all built (%s): the versioning "
                           "worker builds them in the background", exc)
            done = False
        if not done:
            logger.warning("the heads' identity indexes are still being built: the versioning "
                           "worker's projection lane finishes them in the background")


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return
    schema = gv_config.graphver_schema()
    if not sa.inspect(bind).has_table("entity_heads", schema=schema):
        return
    _bound_lock_wait()
    bind.execute(sa.text(f'DROP TRIGGER IF EXISTS trg_heads_identity ON "{schema}".entity_heads'))
    bind.execute(sa.text(f'DROP FUNCTION IF EXISTS "{schema}".gv_heads_identity()'))
    for name, _cols, _where in HEADS_IDENTITY_INDEXES:
        bind.execute(sa.text(f'DROP INDEX IF EXISTS "{schema}".{name}'))
    bind.execute(sa.text(f'ALTER TABLE "{schema}".entity_heads '
                         + ", ".join(f"DROP COLUMN IF EXISTS {c}" for c in HEADS_IDENTITY_COLUMNS)))
    bind.execute(sa.text(f'ALTER TABLE "{schema}".graphs DROP COLUMN IF EXISTS heads_identity_at, '
                         "DROP COLUMN IF EXISTS heads_identity_cursor"))
    for (name,) in bind.execute(sa.text(
            "SELECT c.relname FROM pg_class c JOIN pg_inherits i ON i.inhrelid = c.oid "
            "JOIN pg_class p ON p.oid = i.inhparent JOIN pg_namespace n ON n.oid = p.relnamespace "
            "WHERE n.nspname = :s AND p.relname = 'entity_heads'"), {"s": schema}).all():
        bind.execute(sa.text(f'ALTER TABLE "{schema}"."{name}" RESET (fillfactor)'))
