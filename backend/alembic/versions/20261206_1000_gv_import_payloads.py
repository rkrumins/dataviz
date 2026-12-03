"""``graphver.import_row_payloads``: a staged import row's file payload, beside the row.

An import stages every row of its file in ``import_rows`` with the row itself in ``raw``, and each
window then rewrites its rows with their resolution. A rewrite sets ``matched_entity_id``, which is
indexed, so none was a HOT update: each copied the whole row, ``raw`` included, wrote an entry in
every one of the table's indexes, and logged all of it. At 100k nodes and 100k edges that was the
import's costliest statement (13 s of 71, 442 MB of WAL). A row is now staged with its payload in
``import_row_payloads``, written once and never changed, and ``import_rows.raw`` left NULL, so the
rewrite copies a narrow row.

What this revision does, in its transaction: creates the table (new and empty, so creating it locks
nothing in use; safe to re-run), and lets ``import_rows.raw`` be NULL (a catalog change; rows staged
before keep their payload there, and every reader reads either). ``models.ensure_import_rows_raw_nullable``
does the same at start-up for a separate ``GRAPHVER_DB_URL`` alembic never reaches. The downgrade
gives each row its payload back and drops the table.

Revision ID: 20261206_1000_gv_import_payloads
Revises: 20261205_1000_gv_heads_identity
Create Date: 2026-12-06 10:00
"""
from __future__ import annotations

from typing import Union

from alembic import op
import sqlalchemy as sa

from backend.app.services.versioning import config as gv_config

revision: str = "20261206_1000_gv_import_payloads"
down_revision: Union[str, None] = "20261205_1000_gv_heads_identity"
branch_labels = None
depends_on = None


def _bound_lock_wait() -> None:
    """Wait at most five seconds for a lock: an import's window holds ``import_rows``, so a long
    holder makes the upgrade give up, to be run again, rather than queue the windows behind it."""
    if op.get_bind().dialect.name == "postgresql":
        op.execute("SET LOCAL lock_timeout = '5s'")


def upgrade() -> None:
    from backend.app.services.versioning.models import ensure_import_rows_raw_nullable

    bind = op.get_bind()
    schema = gv_config.graphver_schema()
    if not sa.inspect(bind).has_schema(schema):
        return                              # create_schema_and_partitions builds it
    _bound_lock_wait()
    bind.execute(sa.text(
        f'CREATE TABLE IF NOT EXISTS "{schema}"."import_row_payloads" ('
        "job_id text NOT NULL, row_index bigint NOT NULL, raw jsonb NOT NULL, "
        "CONSTRAINT pk_import_row_payloads PRIMARY KEY (job_id, row_index))"))
    ensure_import_rows_raw_nullable(bind)


def downgrade() -> None:
    bind = op.get_bind()
    schema = gv_config.graphver_schema()
    inspector = sa.inspect(bind)
    if not inspector.has_table("import_rows", schema=schema):
        return
    _bound_lock_wait()
    if inspector.has_table("import_row_payloads", schema=schema):
        bind.execute(sa.text(
            f'UPDATE "{schema}"."import_rows" r SET raw = p.raw FROM "{schema}"."import_row_payloads" p '
            "WHERE r.raw IS NULL AND p.job_id = r.job_id AND p.row_index = r.row_index"))
    # A row staged already resolved with nothing to keep had no payload: it held {} before.
    bind.execute(sa.text(f"""UPDATE "{schema}"."import_rows" SET raw = '{{}}'::jsonb WHERE raw IS NULL"""))
    bind.execute(sa.text(f'ALTER TABLE "{schema}"."import_rows" ALTER COLUMN raw SET NOT NULL'))
    bind.execute(sa.text(f'DROP TABLE IF EXISTS "{schema}"."import_row_payloads"'))
