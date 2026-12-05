"""Reading one page ahead (``versioning.lookahead``), as the paged landing, the streamed reconcile
and the deep verify use it.

Pins:
- Every item comes, in the source's order. The next one is read while the caller works on this
  one, and never more than one ahead. Off: each is read when it is asked for.
- An error reading an item is raised when the caller asks for that item, after every item before it.
- A caller that stops early, fails or is cancelled leaves no read running: the read in flight is
  cancelled and finished (its session closed) before the caller goes on, and the source is closed.
- A second connection goes to at most ``POOL_MAX_OVERFLOW`` passes at once, and to none with
  ``PROJECTION_LOOKAHEAD`` off.
- A system administrator's ``updates.readAhead`` and ``updates.checkPageSize`` are in force from
  the process's next read of its settings, over ``PROJECTION_LOOKAHEAD`` and
  ``PROJECTION_VERIFY_SCAN_PAGE``; with none saved, those are.
"""
from __future__ import annotations

import asyncio
import contextlib
import types

import pytest

from backend.app.services.settings import effective
from backend.app.services.versioning import config, lookahead, reconcile
from backend.app.services.versioning.lookahead import ahead, second_connection


class _Source:
    """An async generator of ``n`` items that records when each read starts and ends, and whether
    it was closed. ``fail_at``: the read of that item raises. ``slow``: each read takes this long."""

    def __init__(self, n, fail_at=None, slow=0.0):
        self.n, self.fail_at, self.slow = n, fail_at, slow
        self.log: list = []
        self.closed = False

    async def gen(self):
        try:
            for i in range(self.n):
                self.log.append(("read", i))
                await asyncio.sleep(self.slow)
                if i == self.fail_at:
                    raise RuntimeError(f"read {i} failed")
                self.log.append(("got", i))
                yield i
        finally:
            self.closed = True
            self.log.append(("closed",))


async def _drain(src, enabled=True, work=0.0):
    out = []
    async with contextlib.aclosing(ahead(src.gen(), enabled)) as read:
        async for item in read:
            src.log.append(("work", item))
            await asyncio.sleep(work)
            src.log.append(("worked", item))
            out.append(item)
    return out


async def test_every_item_in_order_the_next_read_while_this_one_is_worked_on():
    src = _Source(4)
    assert await _drain(src, work=0.01) == [0, 1, 2, 3]
    log = src.log
    # Item 1 is read while the caller works on item 0.
    assert log.index(("work", 0)) < log.index(("got", 1)) < log.index(("worked", 0))
    assert src.closed


async def test_never_more_than_one_item_ahead():
    src = _Source(5)
    async with contextlib.aclosing(ahead(src.gen())) as read:
        async for item in read:
            await asyncio.sleep(0.01)            # the read of the next one has every chance to run
            reads = sum(1 for e in src.log if e[0] == "read")
            assert reads <= item + 2, src.log


async def test_off_each_item_is_read_when_it_is_asked_for():
    src = _Source(3)
    assert await _drain(src, enabled=False, work=0.01) == [0, 1, 2]
    log = src.log
    assert log.index(("worked", 0)) < log.index(("read", 1))
    assert src.closed


async def test_an_error_reading_an_item_comes_when_that_item_is_asked_for():
    src = _Source(4, fail_at=2)
    got = []
    with pytest.raises(RuntimeError, match="read 2 failed"):
        async with contextlib.aclosing(ahead(src.gen())) as read:
            async for item in read:
                got.append(item)
    assert got == [0, 1]
    assert src.closed


@pytest.mark.parametrize("enabled", [True, False])
async def test_a_caller_that_stops_early_leaves_no_read_running(enabled):
    src = _Source(10, slow=0.05)
    async with contextlib.aclosing(ahead(src.gen(), enabled)) as read:
        async for item in read:
            if item == 1:
                break
    # The read of item 2 was cancelled and finished before the caller went on: the source is
    # closed, and nothing reads after.
    assert src.closed
    seen = len(src.log)
    await asyncio.sleep(0.1)
    assert len(src.log) == seen
    assert ("got", 2) not in src.log


async def test_a_caller_that_fails_leaves_no_read_running():
    src = _Source(10, slow=0.05)
    with pytest.raises(ValueError):
        async with contextlib.aclosing(ahead(src.gen())) as read:
            async for item in read:
                if item == 1:
                    raise ValueError("the caller's own error")
    assert src.closed
    assert ("got", 2) not in src.log


async def test_a_cancelled_caller_leaves_no_read_running():
    src = _Source(10, slow=0.05)
    started = asyncio.Event()

    async def caller():
        async with contextlib.aclosing(ahead(src.gen())) as read:
            async for _item in read:
                started.set()
                await asyncio.sleep(10)

    task = asyncio.ensure_future(caller())
    await started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert src.closed
    seen = len(src.log)
    await asyncio.sleep(0.15)
    assert len(src.log) == seen


async def test_an_error_on_an_item_never_asked_for_is_not_raised():
    src = _Source(3, fail_at=1, slow=0.0)
    async with contextlib.aclosing(ahead(src.gen())) as read:
        async for item in read:
            await asyncio.sleep(0.02)            # item 1's read fails meanwhile
            break
    assert item == 0 and src.closed


def test_a_second_connection_goes_to_at_most_the_pools_overflow(monkeypatch):
    monkeypatch.setattr(config, "PROJECTION_LOOKAHEAD", True)
    monkeypatch.setattr(config, "POOL_MAX_OVERFLOW", 2)
    with contextlib.ExitStack() as stack:
        got = [stack.enter_context(second_connection()) for _ in range(4)]
        assert got == [True, True, False, False]
    # All handed back: the next pass gets one again.
    with second_connection() as again:
        assert again
    assert lookahead._reading == 0


def test_no_second_connection_with_the_lookahead_off(monkeypatch):
    monkeypatch.setattr(config, "PROJECTION_LOOKAHEAD", False)
    with second_connection() as ok:
        assert ok is False
    assert lookahead._reading == 0


async def test_a_saved_read_ahead_wins_over_the_environment(settings_world, monkeypatch):
    monkeypatch.setattr(config, "POOL_MAX_OVERFLOW", 2)
    monkeypatch.setattr(config, "PROJECTION_LOOKAHEAD", True)
    settings_world.set("updates.readAhead", "platform", "", False)
    with second_connection() as ok:
        assert ok is True                         # saved, but not read by this process yet
    await effective.refresh()
    with second_connection() as ok:
        assert ok is False
    monkeypatch.setattr(config, "PROJECTION_LOOKAHEAD", False)
    settings_world.set("updates.readAhead", "platform", "", True)
    await effective.refresh()
    with second_connection() as ok:
        assert ok is True
    settings_world.set("updates.readAhead", "platform", "", None)      # unset: the environment's
    await effective.refresh()
    with second_connection() as ok:
        assert ok is False
    assert lookahead._reading == 0


async def test_a_saved_check_page_size_is_each_steps_page(settings_world, monkeypatch):
    """The full check's scan (``reconcile._scan_falkor``) reads ``updates.checkPageSize`` rows a
    step, every row once, in order."""
    asked = []

    async def query(client, cypher, params=None):
        asked.append((params["s"], params["l"]))
        rows = range(params["s"], min(params["s"] + params["l"], 1_500))
        return types.SimpleNamespace(result_set=[[i] for i in rows])

    async def scan():
        asked.clear()
        scanner = reconcile.ProjectionReconciler(None, None)
        assert [r async for r in scanner._scan_falkor(None, "SCAN")] == [[i] for i in range(1_500)]
        return asked

    monkeypatch.setattr(reconcile, "_bounded_query", query)
    monkeypatch.setattr(config, "PROJECTION_VERIFY_SCAN_PAGE", 40_000)
    assert await scan() == [(0, 40_000)]
    settings_world.set("updates.checkPageSize", "platform", "", 1_000)
    await effective.refresh()
    assert await scan() == [(0, 1_000), (1_000, 1_000)]
