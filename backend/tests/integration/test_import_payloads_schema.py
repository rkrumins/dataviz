"""Staged rows' payloads in a table of their own (``import_row_payloads``) reach every graphver
store — against Postgres:

* a store alembic never reaches (a separate ``GRAPHVER_DB_URL``) has ``import_rows.raw`` made
  nullable at start-up, and a second start changes nothing;
* the revision (``20261206_1000_gv_import_payloads``) downgrades with each staged row's payload
  back in the row — ``{}`` for a slim row, which had none — and upgrades again, twice over.

Each runs in a transaction that is rolled back.
"""
import asyncio
import importlib.util
import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import text

from backend.app.services.versioning import db, models

pytestmark = pytest.mark.skipif(not os.getenv("GRAPHVER_E2E"),
                                reason="set GRAPHVER_E2E=1 + a live Postgres to run")

_REVISION = (Path(__file__).resolve().parents[2] / "alembic" / "versions"
             / "20261206_1000_gv_import_payloads.py")
_ROWS = models.ImportRowORM.__table__.fullname
_PAYLOADS = models.ImportRowPayloadORM.__table__.fullname


async def _raw_nullable(conn) -> bool:
    return (await conn.execute(text(
        "SELECT is_nullable = 'YES' FROM information_schema.columns "
        "WHERE table_schema = :s AND table_name = 'import_rows' AND column_name = 'raw'"),
        {"s": models._SCHEMA})).scalar_one()


async def _has_payloads(conn) -> bool:
    return (await conn.execute(text("SELECT to_regclass(:t) IS NOT NULL"), {"t": _PAYLOADS})).scalar_one()


def _rolled_back(body):
    """``body(conn)`` on the store, in a transaction that is rolled back."""
    async def run():
        await models.create_schema_and_partitions()
        try:
            async with db.get_engine().connect() as conn:
                trans = await conn.begin()
                try:
                    await body(conn)
                finally:
                    await trans.rollback()
        finally:
            await db.dispose_engine()
    asyncio.run(run())


def test_a_store_alembic_never_reached_stages_rows_without_their_payload():
    async def body(conn):
        await conn.execute(text(f"UPDATE {_ROWS} SET raw = '{{}}'::jsonb WHERE raw IS NULL"))
        await conn.execute(text(f"ALTER TABLE {_ROWS} ALTER COLUMN raw SET NOT NULL"))
        await conn.run_sync(models._ensure_schema_upgrades)
        assert await _raw_nullable(conn)
        await conn.run_sync(models._ensure_schema_upgrades)        # and again: a no-op
        assert await _raw_nullable(conn)
    _rolled_back(body)


def test_the_revision_gives_each_row_its_payload_back_and_takes_it_out_again():
    spec = importlib.util.spec_from_file_location(_REVISION.stem, _REVISION)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)

    def run(step):
        def apply(sync_conn):
            migration.op = SimpleNamespace(get_bind=lambda: sync_conn,
                                           execute=lambda sql: sync_conn.execute(text(sql)))
            getattr(migration, step)()
        return apply

    async def body(conn):
        job = "vjob_payloads_" + os.urandom(6).hex()
        await conn.execute(text(f"INSERT INTO {_ROWS} (job_id, row_index, kind) "
                                "VALUES (:j, 0, 'node'), (:j, 1, 'node')"), {"j": job})
        await conn.execute(text(f"INSERT INTO {_PAYLOADS} (job_id, row_index, raw) "
                                "VALUES (:j, 0, CAST(:raw AS jsonb))"),
                           {"j": job, "raw": json.dumps({"urn": "urn:a"})})
        await conn.run_sync(run("downgrade"))
        assert not await _has_payloads(conn) and not await _raw_nullable(conn)
        raws = dict((await conn.execute(text(f"SELECT row_index, raw FROM {_ROWS} WHERE job_id = :j"),
                                        {"j": job})).all())
        assert raws == {0: {"urn": "urn:a"}, 1: {}}, "its payload back in the row; a slim row's {}"
        await conn.run_sync(run("upgrade"))
        assert await _has_payloads(conn) and await _raw_nullable(conn)
        await conn.run_sync(run("upgrade"))                         # idempotent
        assert await _has_payloads(conn) and await _raw_nullable(conn)
    _rolled_back(body)
