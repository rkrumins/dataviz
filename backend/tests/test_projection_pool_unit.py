"""The projection worker's pool: one graph's long pass holds up no other graph.

A projection worker projects up to ``PROJECTION_CONCURRENCY`` graphs at once. Each slot takes the
next waiting graph the moment it frees, whether the poll found it behind or a publish nudged it,
so a pass of minutes (a big publish, a seed) holds only its own slot. The projector and the Redis
stream here are fakes; ``integration/test_versioning_worker.py`` runs the real ones.
"""
import asyncio
import time

import pytest

from backend.app.services.settings import effective
from backend.app.services.versioning import config
from backend.app.services.versioning import worker as worker_mod
from backend.app.services.versioning.worker import ProjectionWorker

SLOTS = 2


class _Projector:
    """Graphs that lag until projected, most behind first. ``held``'s pass waits for ``release``;
    a graph already being projected answers ``skipped: in-flight``, as the advisory lock has it."""

    def __init__(self, held=None):
        self.lagging = []
        self.landed = []
        self.held = held
        self.release = asyncio.Event()
        self.running = set()
        self.most = 0                    # the most passes running at once
        self.polls = 0

    async def pending_graphs(self, limit=100):
        self.polls += 1
        return self.lagging[:limit]

    async def project_pending(self, limit=100, concurrency=None):
        """As the real one: what the poll finds, at most PROJECTION_CONCURRENCY at once, returned
        when every pass has ended."""
        sem = asyncio.Semaphore(concurrency or config.PROJECTION_CONCURRENCY)

        async def one(gid):
            async with sem:
                return await self.project_graph(gid)

        return list(await asyncio.gather(*[one(g) for g in await self.pending_graphs(limit)]))

    async def project_graph(self, gid, *, respect_backoff=False):
        if gid in self.running:
            return {"noop": True, "skipped": "in-flight"}
        self.running.add(gid)
        self.most = max(self.most, len(self.running))
        try:
            await asyncio.sleep(0.01)
            if gid == self.held:
                await self.release.wait()
            if gid in self.lagging:
                self.lagging.remove(gid)
                self.landed.append(gid)
            return {"noop": False, "applied": 1}
        finally:
            self.running.discard(gid)


class _Stream:
    """The projection stream as one consumer reads it: each nudge once, up to ``count`` a read."""

    def __init__(self):
        self.messages = asyncio.Queue()

    def nudge(self, gid):
        self.messages.put_nowait((f"{gid}-0", {"graph_id": gid}))

    async def xreadgroup(self, group, consumer, streams, count=1, block=0):
        try:
            batch = [await asyncio.wait_for(self.messages.get(), timeout=block / 1000)]
        except asyncio.TimeoutError:
            return []
        while len(batch) < count and not self.messages.empty():
            batch.append(self.messages.get_nowait())
        return [("projection", batch)]

    async def xack(self, stream, group, msg_id):
        return 1

    async def xautoclaim(self, *args, **kwargs):
        return "0-0", [], []


@pytest.fixture
def stream(monkeypatch):
    """The projection lane's pool and its two feeds; every other loop of the lane idles."""
    fake = _Stream()

    async def nothing(*_a, **_k):
        return None

    async def idle(self):
        await self._stop.wait()

    monkeypatch.setattr(config, "PROJECTION_CONCURRENCY", SLOTS)
    monkeypatch.setattr(worker_mod, "get_broker_redis", lambda: fake)
    monkeypatch.setattr(worker_mod, "ensure_consumer_group", nothing)
    monkeypatch.setattr(effective, "refresh", nothing)
    for loop in ("_sweep_loop", "_capacity_loop", "_liveness_loop", "_retire_loop", "_tell_loop",
                 "_heads_identity_loop"):
        monkeypatch.setattr(ProjectionWorker, loop, idle)
    return fake


async def _until(what, cond, timeout=3.0):
    deadline = time.monotonic() + timeout
    while not cond():
        assert time.monotonic() < deadline, f"not within {timeout} s: {what}"
        await asyncio.sleep(0.01)


async def _stopped(worker, task):
    worker.stop()
    await asyncio.wait_for(task, 5)


def test_the_poll_lands_other_graphs_while_one_pass_runs(stream):
    """The poll started a pass of minutes. It goes on finding the graphs that fall behind
    meanwhile, and the other slot lands them while that pass runs."""
    async def main():
        proj = _Projector(held="big")
        proj.lagging = ["big"]
        worker = ProjectionWorker(proj, poll_secs=0.05, lanes={"projection"})
        task = asyncio.create_task(worker.run())
        await _until("the long pass starts", lambda: "big" in proj.running)
        proj.lagging += ["a", "b", "c"]
        await _until("the other graphs land", lambda: {"a", "b", "c"} <= set(proj.landed))
        assert "big" in proj.running and proj.most <= SLOTS
        proj.release.set()
        await _until("the long pass lands", lambda: "big" in proj.landed)
        await _stopped(worker, task)

    asyncio.run(main())


def test_nudges_land_while_a_nudged_pass_runs(stream):
    """A publish's nudge takes the next free slot: the nudges after a long pass's don't wait for
    it to end, nor for the poll."""
    async def main():
        proj = _Projector(held="big")
        worker = ProjectionWorker(proj, poll_secs=60, lanes={"projection"})
        task = asyncio.create_task(worker.run())
        await _until("the first poll", lambda: proj.polls >= 1)
        proj.lagging.append("big")
        stream.nudge("big")
        await _until("the long pass starts", lambda: "big" in proj.running)
        for gid in ("a", "b", "c"):
            proj.lagging.append(gid)
            stream.nudge(gid)
        await _until("the nudged graphs land", lambda: {"a", "b", "c"} <= set(proj.landed))
        assert "big" in proj.running and proj.most <= SLOTS
        proj.release.set()
        await _until("the long pass lands", lambda: "big" in proj.landed)
        await _stopped(worker, task)

    asyncio.run(main())


def test_a_nudged_graph_goes_before_the_polls(stream):
    """With the slots busy and the poll's graphs waiting, a nudged graph takes the next free
    slot."""
    async def main():
        proj = _Projector(held="big")
        proj.lagging = ["big"] + [f"due{i}" for i in range(20)]
        worker = ProjectionWorker(proj, poll_secs=60, lanes={"projection"})
        task = asyncio.create_task(worker.run())
        await _until("the poll's graphs start", lambda: proj.landed)
        proj.lagging.append("nudged")
        stream.nudge("nudged")
        await _until("the nudged graph lands", lambda: "nudged" in proj.landed)
        assert len(proj.landed) <= 5, proj.landed           # 20 of the poll's still waited
        proj.release.set()
        await _until("every graph lands", lambda: not proj.lagging)
        await _stopped(worker, task)

    asyncio.run(main())
