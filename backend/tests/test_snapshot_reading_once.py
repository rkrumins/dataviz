"""A window's lookups read each entity once (``Snapshot.reading_once``).

An import window looks its entities up by id, then by key, then for their payloads: three reads of
each entity's heads and version. Within ``reading_once`` the first read answers the others; one
without the payload is read again only when the payload is asked for; outside it, every lookup reads.
"""
import asyncio

from backend.app.services.versioning.import_export.snapshot import Snapshot, Winner


class _Layer:
    """A layer holding ``held`` (``{id: live}``) that counts what it was asked for."""

    def __init__(self, held):
        self.held, self.asked = held, []

    async def lookup(self, kind, ids, payload=False):
        self.asked.append((kind, sorted(ids), payload))
        return {e: Winner(e, live, f"v{e}", payload="{}" if payload else None)
                for e, live in self.held.items() if e in ids}


def _snap(main, draft):
    return Snapshot([main, draft], graph_id="g", branch_id="d", main_branch_id="m", as_of_seq=1)


def test_within_the_block_each_entity_is_read_once():
    async def case():
        main, draft = _Layer({"A": True, "B": True, "C": True}), _Layer({"C": False})
        snap = _snap(main, draft)
        with snap.reading_once():
            assert set(await snap.lookup_live("node", ["A", "C", "Z"])) == {"A"}
            assert set(await snap.lookup_live("node", ["A", "C", "Z"])) == {"A"}
            assert draft.asked == [("node", ["A", "C", "Z"], False)]       # read once
            # The payload, asked for, reads again those read without it; a non-live one isn't.
            got = await snap.lookup_live("node", ["A", "B", "C"], payload=True)
            assert {e: w.payload for e, w in got.items()} == {"A": "{}", "B": "{}"}
            assert draft.asked[1:] == [("node", ["A", "B"], True)]
            # Read with its payload, an entity answers a read without it.
            assert set(await snap.lookup_live("node", ["B"])) == {"B"}
            assert len(draft.asked) == 2 and len(main.asked) == 2
        # Outside the block, every lookup reads.
        await snap.lookup_live("node", ["A"])
        await snap.lookup_live("node", ["A"])
        assert draft.asked[2:] == [("node", ["A"], False)] * 2
    asyncio.run(case())


def test_a_block_starts_afresh():
    async def case():
        main = _Layer({"A": True})
        snap = _snap(main, _Layer({}))
        with snap.reading_once():
            await snap.lookup_live("node", ["A"])
        main.held["A"] = False                                  # a window's write deleted it
        with snap.reading_once():
            assert await snap.lookup_live("node", ["A"]) == {}
        assert len(main.asked) == 2
    asyncio.run(case())
