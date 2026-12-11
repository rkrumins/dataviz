"""A big container's children, listed from the cache (R6.5).

A page of a container's children sorts every child on the server before its SKIP or its cursor:
FalkorDB sorts all a range holds before a LIMIT, so a page of a 100,000-child container cost
about 260 ms at offset 50,000 (R6.0). Where the board helpers are trusted, a container of more
than :data:`SET_MIN_CHILDREN` children is listed instead from a sorted set on the provider's
cache Redis, in the order the store pages it, and its page is read from there by rank (an offset)
or by member (a cursor), then read from the graph by urn: a few milliseconds wherever it falls.

**The same pages, or none.** A set lists a container only where it can give exactly the pages
the store gives (:func:`members_of`): every child with a name of its own (a non-empty string),
one containment relationship from this container, one label, and a urn no other child has; and
the source's identity is the urn. Then the store's order (``ORDER BY displayName, urn``: code
point by code point) is the set's (UTF-8 bytes compare as code points), each child is one row,
and a page's children, cursor, next offset and total are those the store's page gives — so a
reader can be served by the set on one page and by the store on the next without skipping or
repeating a child. A container it can't list so is marked as such for that generation and read
from the store, as before.

**Never an old list.** Each set carries, in a header that sorts before every member, the
container's generation (``gxGen``), which the projector moves in the same statement as any
change to which children it holds or how they sort (``board_helpers``); a read compares it with
the container's own and reads the store where they differ. The key carries the helpers' stamp's
``epoch``, which is new each time the helpers are made ready, so a key rebuilt or re-stamped never
reads a set from before. A set is written whole under another key and renamed into place; it
lives :data:`SET_TTL_S` from when it was built, which bounds how long a write the projector did
not make (a script's) can leave it out of order.

**Built after a read, never in one.** A read that finds no set, or an old one, is served by the
store and starts a build in the background: one read of every child (one row, below the row
cap), the generation read before and after it, and nothing written if it moved meanwhile. One
build of a container at a time across processes (a lock on the cache Redis, where losing it
costs a second build), and at most :data:`BUILDS_AT_ONCE` in a provider. A build that found its
container moving, or failed, keeps the lock :data:`PAUSE_AFTER_MS`, so a container being written
is not read whole again on every read of a page.

**The cache is optional.** Every call to it has a deadline; a failure, or no cache Redis at all,
reads the store, and after a failure the cache is left alone for :data:`DOWN_FOR_S`.
"""
from __future__ import annotations

import asyncio
import hashlib
import logging
import time
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Iterable, List, Optional, Set, Tuple

logger = logging.getLogger(__name__)

#: A container with more children than this is listed from a set; a smaller one sorts cheaply.
SET_MIN_CHILDREN = 2048
#: …and with at most this many: a set is built from one reply holding every child.
SET_MAX_CHILDREN = 200_000
#: How long a set lives from when it was built.
SET_TTL_S = 3600
#: One build of a container at a time, across processes.
BUILD_LOCK_MS = 120_000
#: After a build that found its container moving (written meanwhile), or failed, how long before
#: another build of it may start: a container being written is read from the store, as before,
#: without a read of every child on every read of a page.
PAUSE_AFTER_MS = 30_000
#: Builds a provider runs at once; a read that would start another is served by the store.
BUILDS_AT_ONCE = 2
#: A read of the cache that takes longer is given up (the store answers instead).
READ_S = 0.25
#: Each write of a build.
WRITE_S = 2.0
#: After the cache fails, how long it is left alone.
DOWN_FOR_S = 30.0
#: Members written per ZADD.
ZADD_CHUNK = 5000

VERSION = "v1"
#: Between a member's name, urn and label. No name, urn or label a set lists holds it.
SEP = "\x00"
#: The header's first character: it sorts before every member, whose first is a name's.
HEAD = "\x00"


def set_key(namespace: str, epoch: str, parent_urn: str) -> str:
    """The key of a container's set: the provider's cache namespace (the physical graph), the
    helpers' epoch, and the container (its urn hashed; the header names it too)."""
    digest = hashlib.sha1(parent_urn.encode("utf-8")).hexdigest()[:24]
    return f"{namespace}:kids:{VERSION}:{epoch}:{digest}"


@dataclass(frozen=True)
class Header:
    """What a set says of itself: the container's generation it was built at, whether it lists
    the container (``covered``) or only marks that it can't, and which container it is."""

    gen: str
    covered: bool
    parent: str

    def member(self) -> str:
        return HEAD + "|".join((VERSION, self.gen, "1" if self.covered else "0", self.parent))

    @staticmethod
    def parse(member: Any) -> Optional["Header"]:
        """The header a set's first member holds, or None where it holds none this reader wrote."""
        if not isinstance(member, str) or not member.startswith(HEAD):
            return None
        parts = member[len(HEAD):].split("|", 3)
        if len(parts) != 4 or parts[0] != VERSION or parts[2] not in ("0", "1"):
            return None
        return Header(gen=parts[1], covered=parts[2] == "1", parent=parts[3])


def gen_text(gen: Any) -> Optional[str]:
    """A container's generation as a header holds it, or None where it has none to hold."""
    if isinstance(gen, bool) or not isinstance(gen, (int, float)):
        return None
    return str(int(gen))


def members_of(rows: Iterable[Any]) -> Optional[List[str]]:
    """A container's members, ``name SEP urn SEP label`` each, from its children's rows
    ``[urn, displayName, labels, relationships]`` — or None where a set could not give the pages
    the store gives: a child without a name of its own (none, empty, or not text: the store sorts
    those apart from the name it is shown by), held by more than one relationship (a row each in
    the store's pages), under more or fewer than one label or one a statement can't name as it
    is, sharing its urn, or holding ``SEP``."""
    seen: Set[str] = set()
    out: List[str] = []
    for row in rows:
        try:
            urn, name, labels, held = row
        except (TypeError, ValueError):
            return None
        if not isinstance(name, str) or not name or SEP in name:
            return None
        if not isinstance(urn, str) or not urn or SEP in urn or urn in seen:
            return None
        if not isinstance(labels, (list, tuple)) or len(labels) != 1:
            return None
        label = labels[0]
        if not isinstance(label, str) or not label or not all(ch.isalnum() or ch == "_" for ch in label):
            return None
        if held != 1:
            return None
        seen.add(urn)
        out.append(f"{name}{SEP}{urn}{SEP}{label}")
    return out


def member_parts(member: str) -> Optional[Tuple[str, str, str]]:
    """A member's ``(name, urn, label)``, or None where it is not one."""
    parts = member.split(SEP)
    if len(parts) != 3 or not all(parts):
        return None
    return parts[0], parts[1], parts[2]


def after(name: str, urn: Optional[str]) -> str:
    """ZRANGEBYLEX's lower bound for the members past a cursor at ``(name, urn)`` — as the store's
    page reads past it: a greater name, or the same name and a greater urn. Without a urn (a
    cursor from before the urn joined it), past every child of that name. Exclusive: ``\\x01``
    sorts after the ``SEP`` that ends the cursor's own member, and before anything a greater urn
    or name holds there."""
    return "(" + (f"{name}{SEP}{urn}\x01" if urn else f"{name}\x01")


class ChildrenSets:
    """A provider's sets on its cache Redis: reads with a deadline, a pause after a failure, and
    builds run in the background, one per container and :data:`BUILDS_AT_ONCE` in all."""

    def __init__(self, redis: Any):
        self.redis = redis
        self._down_until = 0.0
        self._builds: Set[asyncio.Task] = set()
        self._building: Set[str] = set()

    def up(self) -> bool:
        """Whether the cache may be asked: it has not failed within :data:`DOWN_FOR_S`."""
        return time.monotonic() >= self._down_until

    def _down(self, what: str, exc: BaseException) -> None:
        self._down_until = time.monotonic() + DOWN_FOR_S
        logger.debug("children's sets: the cache failed (%s), left alone for %ss: %r",
                     what, DOWN_FOR_S, exc)

    async def page(self, key: str, *, start: int, bound: Optional[str],
                   count: int) -> Optional[Tuple[Optional[Header], List[str]]]:
        """The set's header and up to ``count`` members: from rank ``start`` (an offset), or past
        ``bound`` (:func:`after`). In one transaction, so the two describe the same set. None
        where the cache failed; ``(None, [])`` where there is no set."""

        async def _read():
            async with self.redis.pipeline(transaction=True) as pipe:
                pipe.zrange(key, 0, 0)
                if bound is None:
                    pipe.zrange(key, start + 1, start + count)
                else:
                    pipe.zrangebylex(key, bound, "+", 0, count)
                return await pipe.execute()

        try:
            head, members = await asyncio.wait_for(_read(), READ_S)
        except Exception as exc:                        # noqa: BLE001 — the store answers instead
            self._down("read", exc)
            return None
        header = Header.parse(head[0]) if head else None
        return header, [m for m in (members or []) if isinstance(m, str)]

    def _running(self) -> List[asyncio.Task]:
        """The builds still running (a finished one leaves when the loop next runs its callbacks)."""
        return [task for task in self._builds if not task.done()]

    def start_build(self, key: str, build: Callable[[], Awaitable[None]]) -> bool:
        """Starts ``build`` in the background unless this container's is running, or
        :data:`BUILDS_AT_ONCE` are."""
        if key in self._building or len(self._running()) >= BUILDS_AT_ONCE:
            return False
        self._building.add(key)

        async def _run():
            try:
                await build()
            finally:
                self._building.discard(key)

        task = asyncio.ensure_future(_run())
        self._builds.add(task)
        task.add_done_callback(self._builds.discard)
        return True

    async def settle(self) -> None:
        """Waits for the builds running now, and any they start."""
        while True:
            running = self._running()
            if not running:
                return
            await asyncio.gather(*running, return_exceptions=True)

    def cancel(self) -> None:
        for task in list(self._builds):
            task.cancel()

    async def lock(self, key: str, token: str) -> bool:
        """Whether this build may run: no other holds the container's lock."""
        try:
            return bool(await asyncio.wait_for(
                self.redis.set(f"{key}:build", token, nx=True, px=BUILD_LOCK_MS), READ_S))
        except Exception as exc:                        # noqa: BLE001
            self._down("lock", exc)
            return False

    async def pause(self, key: str, token: str) -> bool:
        """Keeps the lock :data:`PAUSE_AFTER_MS` from now if it is still this build's: no build of
        the container starts meanwhile. Whether it was kept."""
        try:
            if await asyncio.wait_for(self.redis.get(f"{key}:build"), READ_S) == token:
                return bool(await asyncio.wait_for(
                    self.redis.pexpire(f"{key}:build", PAUSE_AFTER_MS), READ_S))
        except Exception:                               # noqa: BLE001 — it expires anyway
            pass
        return False

    async def unlock(self, key: str, token: str) -> None:
        """Lets the lock go if it is still this build's (not atomic: at worst a second build)."""
        try:
            if await asyncio.wait_for(self.redis.get(f"{key}:build"), READ_S) == token:
                await asyncio.wait_for(self.redis.delete(f"{key}:build"), READ_S)
        except Exception:                               # noqa: BLE001 — it expires anyway
            pass

    async def write(self, key: str, header: Header, members: List[str], token: str) -> None:
        """Writes a set whole under another key, which expires if the build stops part way, and
        renames it into place: a reader sees the old set or the new one, never part of one."""
        tmp = f"{key}:tmp:{token}"
        r = self.redis
        await asyncio.wait_for(r.zadd(tmp, {header.member(): 0}), WRITE_S)
        await asyncio.wait_for(r.expire(tmp, SET_TTL_S), WRITE_S)
        for at in range(0, len(members), ZADD_CHUNK):
            await asyncio.wait_for(r.zadd(tmp, {m: 0 for m in members[at:at + ZADD_CHUNK]}), WRITE_S)
        await asyncio.wait_for(r.rename(tmp, key), WRITE_S)
