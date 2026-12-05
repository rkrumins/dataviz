"""Reading one page ahead (the versioned-graph setting ``updates.readAhead``, by default
``GRAPHVER_PROJECTION_LOOKAHEAD``): the next page of a paged read is fetched while its caller works
on the page before it."""
import asyncio
import contextlib
import threading
from typing import AsyncIterator, Iterator, TypeVar

from backend.app.services.settings import effective

from . import config

T = TypeVar("T")

_lock = threading.Lock()
_reading = 0                      # passes of this process reading ahead on a second connection


@contextlib.contextmanager
def second_connection() -> Iterator[bool]:
    """Whether a pass may read ahead on a second graphver connection, for the ``with``: while
    ``updates.readAhead`` is on, as this process last read its settings, and fewer passes of this
    process than the pool's overflow (``POOL_MAX_OVERFLOW``) are, which no lane's share of the pool
    counts on. A pass told no reads each page when it needs it."""
    global _reading
    wanted = effective.value("updates.readAhead")
    with _lock:
        ok = wanted and _reading < config.POOL_MAX_OVERFLOW
        if ok:
            _reading += 1
    try:
        yield ok
    finally:
        if ok:
            with _lock:
                _reading -= 1


async def _next(source):
    return await source.__anext__()


async def ahead(source: AsyncIterator[T], enabled: bool = True) -> AsyncIterator[T]:
    """Yield what the async generator ``source`` yields, its next item read while the caller works
    on this one: one item more held, never two. ``source`` must only read, and only what nothing
    the caller does changes, since it runs beside the caller. An error reading an item is raised
    when the caller asks for that item, as it is without this.

    Close it (``contextlib.aclosing``): a read in flight is then cancelled and waited for, so its
    session is closed before the caller goes on, and ``source`` is closed. ``enabled`` False: each
    item is read when the caller asks for it."""
    nxt = None
    try:
        if not enabled:
            async for item in source:
                yield item
            return
        nxt = asyncio.ensure_future(_next(source))
        while True:
            try:
                item = await nxt
            except StopAsyncIteration:
                return
            nxt = asyncio.ensure_future(_next(source))
            yield item
    finally:
        if nxt is not None and not nxt.done():
            nxt.cancel()
            await asyncio.wait([nxt])
        if nxt is not None and not nxt.cancelled():
            nxt.exception()               # an item the caller never asked for: its error is moot
        await source.aclose()
