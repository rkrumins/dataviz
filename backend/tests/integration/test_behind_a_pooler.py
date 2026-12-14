"""The store and the app's pools behind a transaction pooler — needs Postgres and a PgBouncer.

A transaction pooler (PgBouncer in ``pool_mode = transaction``, Cloud SQL Managed Connection
Pooling) lends a client one of a few server connections for one transaction at a time, and its next
transaction may get another. So nothing a client does may outlive its transaction on a server
connection — a kept prepared statement, a session's setting, a session's lock — and nothing may be
sent at connect that the pooler refuses:

* **Route lookups** connect, each of their statements is still cut off past two seconds, and no
  other client is.
* **Lease renewals** from several processes at once all land.
* **A change list's build lock** keeps another taker out while held, and is gone once released.
* **The read-only pools** connect, and still refuse a write.
* **The identity-index upkeep** builds a missing index, and leaves no ``lock_timeout`` on a server
  connection.

``GRAPHVER_POOLER_URL`` names the PgBouncer: in transaction mode in front of the test database, with
a server pool of two, so that clients share server connections (CI's versioning job starts one:
``.github/workflows/backend-tests.yml``).
"""
import asyncio
import collections
import hashlib
import os
import subprocess
import sys
from pathlib import Path

import asyncpg
import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from backend.app.db import engine as app_engine
from backend.app.services.versioning import (
    change_sets,
    config,
    db,
    heads_identity,
    models,
    route_cache,
)

POOLER_URL = os.getenv("GRAPHVER_POOLER_URL", "")
DIRECT_URL = os.getenv("MANAGEMENT_DB_URL", "").replace("postgresql+asyncpg://", "postgresql://")
ROOT = Path(__file__).resolve().parents[3]

pytestmark = pytest.mark.skipif(
    not (os.getenv("GRAPHVER_E2E") and POOLER_URL),
    reason="set GRAPHVER_E2E=1, and GRAPHVER_POOLER_URL to a PgBouncer in transaction mode")


@pytest.fixture(autouse=True)
def _through_the_pooler(monkeypatch):
    """The store's engines and the app's, made anew to connect through the pooler."""
    monkeypatch.setenv("GRAPHVER_DB_URL", POOLER_URL)
    monkeypatch.setenv("DB_POOLER_MODE", "transaction")
    monkeypatch.setattr(app_engine, "DATABASE_URL", POOLER_URL)
    monkeypatch.setattr(db, "_lock_engine", None)
    app_engine._engines.clear()
    app_engine._session_factories.clear()
    yield


def _run(body):
    async def go():
        try:
            return await body()
        finally:
            await db.dispose_engine()
            for engine in list(app_engine._engines.values()):
                await engine.dispose()
            app_engine._engines.clear()
            app_engine._session_factories.clear()
    return asyncio.run(go())


async def _server_default(setting: str) -> str:
    """``setting`` as a new session on the server has it, asked directly."""
    direct = await asyncpg.connect(DIRECT_URL)
    try:
        return await direct.fetchval(f"SHOW {setting}")
    finally:
        await direct.close()


async def _chatter(stop: asyncio.Event, setting: str, seen: collections.Counter) -> None:
    """Short transactions on the store's pool until ``stop``, each noting ``setting`` as it found
    it: they keep the pooler's server connections changing hands."""
    while not stop.is_set():
        async with db.get_engine().connect() as c:
            seen[await c.scalar(text(f"SHOW {setting}"))] += 1


def test_route_lookups_connect_and_only_they_are_cut_off():
    async def body():
        assert await route_cache._read("gvt-pooler-no-such-graph") is None
        assert await route_cache._read_graph_id("gvt-pooler-no-such-source") is None

        async def limit():
            async with db.graphver_route_session() as s:
                return await s.scalar(text("SHOW statement_timeout"))

        stop, seen = asyncio.Event(), collections.Counter()
        noise = [asyncio.ensure_future(_chatter(stop, "statement_timeout", seen)) for _ in range(3)]
        try:
            assert set(await asyncio.gather(*(limit() for _ in range(20)))) == {"2s"}
            with pytest.raises(DBAPIError, match="statement timeout"):
                async with db.graphver_route_session() as s:
                    await s.execute(text("SELECT pg_sleep(3)"))
        finally:
            stop.set()
            await asyncio.gather(*noise)
        assert set(seen) == {await _server_default("statement_timeout")}, seen

    _run(body)


_RENEWALS = """
import asyncio, collections
from backend.app.services.versioning import job_lease

async def main():
    keeper = job_lease.LeaseKeeper(every=1.0)
    keeper.register(job_lease.Lease(job_id="gvt-pooler-no-such-job", job_type="ingest", epoch=0,
                                    workspace_id=None, graph_id="gvt-pooler"))
    failed = collections.Counter()
    for _ in range(30):
        try:
            await keeper.renew_once()
        except Exception as exc:
            failed[str(exc).splitlines()[0][:160]] += 1
    print(dict(failed))

asyncio.run(main())
"""


def test_lease_renewals_from_several_processes_all_land():
    """Three workers' keepers renewing at once, each a process of its own as on separate pods."""
    env = {**os.environ, "GRAPHVER_DB_URL": POOLER_URL, "DB_POOLER_MODE": "transaction",
           "PYTHONPATH": str(ROOT)}
    procs = [subprocess.Popen([sys.executable, "-c", _RENEWALS], cwd=ROOT, env=env, text=True,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE) for _ in range(3)]
    for proc in procs:
        out, err = proc.communicate(timeout=180)
        assert proc.returncode == 0, err[-3000:]
        assert out.strip().splitlines()[-1] == "{}", f"renewals that failed: {out.strip()}"


def test_a_change_list_lock_keeps_others_out_and_is_gone_once_released():
    async def body():
        store = change_sets.ChangeSetStore()
        keys = [hashlib.sha256(f"gvt-pooler-{i}".encode()).hexdigest() for i in range(20)]
        stop, seen = asyncio.Event(), collections.Counter()
        noise = [asyncio.ensure_future(_chatter(stop, "lock_timeout", seen)) for _ in range(3)]
        try:
            held = await store.lock(keys[0])
            assert held is not None
            assert await store.lock(keys[0], wait=0.5) is None      # another taker is kept out
            await held.release()
            for key in keys:
                held = await store.lock(key, wait=2)
                assert held is not None
                await asyncio.sleep(0.05)
                await held.release()
        finally:
            stop.set()
            await asyncio.gather(*noise)
        direct = await asyncpg.connect(DIRECT_URL)
        try:
            for key in keys:
                lock_id = int.from_bytes(bytes.fromhex(key[:16]), "big", signed=True)
                assert await direct.fetchval("SELECT pg_try_advisory_lock($1)", lock_id), (
                    f"the lock of {key[:12]} is still held after its release")
                await direct.execute("SELECT pg_advisory_unlock($1)", lock_id)
        finally:
            await direct.close()

    _run(body)


def test_the_read_only_pools_connect_and_refuse_a_write():
    async def body():
        for role in (app_engine.PoolRole.READONLY, app_engine.PoolRole.PROVIDER_PROBE):
            async with app_engine.get_session_factory(role)() as s:
                assert await s.scalar(text("SELECT 1")) == 1
                with pytest.raises(DBAPIError, match="read-only transaction"):
                    await s.execute(text("CREATE TABLE gvt_pooler_write_probe (a int)"))

    _run(body)


def test_the_identity_index_upkeep_builds_and_leaves_no_setting_behind(monkeypatch):
    """In a database of its own: an identity index dropped is built again through the pooler — the
    parent's index, each partition's online, each attach — and no server connection keeps the
    upkeep's ``lock_timeout``, during the build or after."""
    scratch = "gvt_pooler_upkeep"
    monkeypatch.setenv("GRAPHVER_DB_URL", f"{POOLER_URL.rsplit('/', 1)[0]}/{scratch}")
    index = f'"{config.graphver_schema()}".{models.HEADS_IDENTITY_INDEXES[0][0]}'

    async def body():
        admin = await asyncpg.connect(DIRECT_URL)
        await admin.execute(f"DROP DATABASE IF EXISTS {scratch} WITH (FORCE)")
        await admin.execute(f"CREATE DATABASE {scratch}")
        try:
            await models.create_schema_and_partitions()
            async with db.get_engine().begin() as c:
                await c.execute(text(f"DROP INDEX {index}"))
            stop, seen = asyncio.Event(), collections.Counter()
            noise = [asyncio.ensure_future(_chatter(stop, "lock_timeout", seen)) for _ in range(3)]
            try:
                assert await heads_identity.build_indexes() is True
            finally:
                stop.set()
                await asyncio.gather(*noise)
            for _ in range(20):
                async with db.get_engine().connect() as c:
                    seen[await c.scalar(text("SHOW lock_timeout"))] += 1
                    assert await c.scalar(text(f"SELECT to_regclass('{index}') IS NOT NULL"))
            assert set(seen) == {await _server_default("lock_timeout")}, seen
        finally:
            await db.dispose_engine()
            await admin.execute(f"DROP DATABASE IF EXISTS {scratch} WITH (FORCE)")
            await admin.close()

    _run(body)
