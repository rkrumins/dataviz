"""The versioned store's own engines behind a transaction pooler (``DB_POOLER_MODE``): the route
engine and the lease keeper's keep no statement and send no setting at connect, and a route
session cuts its statements off at two seconds in its own transaction instead. Direct, the route
engine sets that limit at connect, as before. The integration suite checks them through a real
PgBouncer (``test_behind_a_pooler``)."""
import asyncio

from backend.app.services.versioning import config, db, job_lease

URL = "postgresql+asyncpg://u:p@localhost:5432/d"


def _connect_args(monkeypatch, module, make) -> dict:
    """The connect arguments ``make()`` builds its engine with, in ``module``."""
    made = {}
    monkeypatch.setattr(config, "graphver_db_url", lambda: URL)
    monkeypatch.setattr(module, "create_async_engine",
                        lambda url, **kw: made.update(kw) or object())
    make()
    return made["connect_args"]


def test_the_route_engine_sets_its_limit_at_connect_only_when_direct(monkeypatch):
    monkeypatch.setattr(db, "_route_engine", None)
    monkeypatch.delenv("DB_POOLER_MODE", raising=False)
    assert _connect_args(monkeypatch, db, db.get_route_engine) == {
        "server_settings": {"statement_timeout": "2000"}}
    for mode in ("transaction", "statement"):
        monkeypatch.setattr(db, "_route_engine", None)
        monkeypatch.setenv("DB_POOLER_MODE", mode)
        assert _connect_args(monkeypatch, db, db.get_route_engine) == {"statement_cache_size": 0}


def test_the_lease_keeper_keeps_no_statement_behind_a_pooler(monkeypatch):
    monkeypatch.setenv("DB_POOLER_MODE", "transaction")
    assert _connect_args(monkeypatch, job_lease, job_lease._keeper_engine) == {
        "statement_cache_size": 0}


class _Session:
    def __init__(self):
        self.ran = []

    async def execute(self, statement, params=None):
        self.ran.append((str(statement), params))

    async def commit(self):
        pass

    async def rollback(self):
        pass

    async def close(self):
        pass


def _route_statements(monkeypatch) -> list:
    session = _Session()
    monkeypatch.setattr(db, "_route_session_factory", lambda: session)

    async def go():
        async with db.graphver_route_session():
            pass

    asyncio.run(go())
    return session.ran


def test_a_route_session_sets_its_own_limit_behind_a_pooler_only(monkeypatch):
    monkeypatch.setenv("DB_POOLER_MODE", "transaction")
    assert _route_statements(monkeypatch) == [
        ("SELECT set_config('statement_timeout', :ms, true)", {"ms": "2000"})]
    monkeypatch.delenv("DB_POOLER_MODE")
    assert _route_statements(monkeypatch) == []


def test_a_cancelled_release_of_the_change_list_lock_drops_its_connection_and_stays_cancelled():
    """The change-list lock is its transaction (``change_sets._Lock``): releasing it ends the
    transaction on its connection. A release cancelled meanwhile drops the connection, and the
    lock with it, and its caller stays cancelled: it used to carry on as if it had not been."""
    from backend.app.services.versioning.change_sets import _Lock

    class Conn:
        def __init__(self):
            self.ended = asyncio.Event()
            self.dropped = False

        async def rollback(self):
            await self.ended.wait()                       # a slow end: the release is cancelled

        async def close(self):
            pass

        async def invalidate(self):
            self.dropped = True

    async def run():
        conn = Conn()
        release = asyncio.ensure_future(_Lock(conn).release())
        await asyncio.sleep(0)
        release.cancel()
        try:
            await release
        except asyncio.CancelledError:
            pass
        else:
            raise AssertionError("the cancelled release carried on")
        assert conn.dropped
        conn.ended.set()
    asyncio.run(run())
