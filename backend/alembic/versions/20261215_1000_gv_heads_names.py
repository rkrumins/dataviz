"""The node heads carry their version's name: the published graph read from Postgres at any size.

``graphver.entity_heads`` gains ``display_name`` — a node's name as its current version row holds it,
'' where it has none, NULL on an edge — and two partial indexes on it (``models.HEADS_NAMES_INDEXES``):
a branch's live nodes in name order by type, and by lowercased name. A read of a published graph's
current state from Postgres (while FalkorDB can't serve it: a first load, a reload, a move) then
pages its nodes in name order, and finds the names that start with a text, a walk of one index range
each, where it read every version of every node first. Without them a graph of millions of entities
never opened while FalkorDB was loading it.

What this revision does, in its transaction: adds the column (nullable, nothing rewritten);
``graphs.heads_names_at``, NULL for every graph already there and ``now()`` by default for those made
from here on; ``graphs.heads_names_cursor``, where the sweep naming a graph's heads stopped; and
``trg_heads_names``, which sets the name from the version row for any writer that doesn't set it
itself — a release from before it, during a rolling deploy or after a rollback.
``models.ensure_heads_names`` does the same for a separate ``GRAPHVER_DB_URL``.

Then, outside the transaction, it builds the indexes online — ``ON ONLY`` the parent, each partition
``CONCURRENTLY``, then attached — for up to two minutes. What is left (a large store's indexes, and
naming the heads of the graphs made before the column) the versioning worker's projection lane
finishes in the background (``heads_identity.maintain``). Until a graph is named and the indexes are
valid, its reads from Postgres page its nodes in id order, and find them by exact urn or qualified
name only.

Revision ID: 20261215_1000_gv_heads_names
Revises: 20261210_1000_gv_import_notices
"""
from __future__ import annotations

import logging
import time
from typing import Union

from alembic import op
import sqlalchemy as sa

from backend.app.services.versioning import config as gv_config
from backend.app.services.versioning.models import HEADS_NAMES_INDEXES

revision: str = "20261215_1000_gv_heads_names"
down_revision: Union[str, None] = "20261210_1000_gv_import_notices"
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
    from backend.app.services.versioning.models import ensure_heads_names

    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return
    _bound_lock_wait()
    ensure_heads_names(bind)
    if not sa.inspect(bind).has_table("entity_heads", schema=gv_config.graphver_schema()):
        return
    from backend.app.services.versioning.heads_identity import build_indexes_sync

    with op.get_context().autocommit_block():
        try:
            done = build_indexes_sync(bind, deadline=time.monotonic() + _BUILD_SECS,
                                      indexes=HEADS_NAMES_INDEXES)
        except Exception as exc:  # noqa: BLE001 — the worker builds what is left
            logger.warning("the heads' names indexes were not all built (%s): the versioning "
                           "worker builds them in the background", exc)
            done = False
        if not done:
            logger.warning("the heads' names indexes are still being built: the versioning "
                           "worker's projection lane finishes them in the background")


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return
    schema = gv_config.graphver_schema()
    if not sa.inspect(bind).has_table("entity_heads", schema=schema):
        return
    _bound_lock_wait()
    bind.execute(sa.text(f'DROP TRIGGER IF EXISTS trg_heads_names ON "{schema}".entity_heads'))
    bind.execute(sa.text(f'DROP FUNCTION IF EXISTS "{schema}".gv_heads_names()'))
    for name, _cols, _where in HEADS_NAMES_INDEXES:
        bind.execute(sa.text(f'DROP INDEX IF EXISTS "{schema}".{name}'))
    bind.execute(sa.text(f'ALTER TABLE "{schema}".entity_heads DROP COLUMN IF EXISTS display_name'))
    bind.execute(sa.text(f'ALTER TABLE "{schema}".graphs DROP COLUMN IF EXISTS heads_names_at, '
                         "DROP COLUMN IF EXISTS heads_names_cursor"))
