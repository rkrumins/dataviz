"""Versioning worker — the projection, transfer and bootstrap LANES (``GRAPHVER_WORKER_LANES``).

The **projection** lane advances each graph's FalkorDB projection with two cooperating
mechanisms (matching the locked "inline nudge + reconciling worker" decision), which feed one
pool of ``PROJECTION_CONCURRENCY`` slots (:meth:`ProjectionWorker._slot`). A slot takes the next
waiting graph the moment it frees, nudged graphs first, so a long pass (a big publish, a seed)
holds only its own slot, never the graphs behind it:

* **Reconciling poll loop** (durable backstop, sufficient for correctness): every
  ``PROJECTION_POLL_SECS`` queue every graph whose ``projected < target``, most behind first.
* **Redis-stream consumer** (latency): consume ``{graph_id}`` wake-ups, queue them ahead of the
  poll's, ``XACK``; PEL recovery on boot via ``XAUTOCLAIM``.

``ProjectionStateORM`` is the durable queue, so a lost wake-up is still caught by
the poll loop. Per-``graph_id`` serialization keeps the two mechanisms from
projecting the same graph concurrently, and a worker on another pod skips a graph this one is
projecting (``FalkorProjector.project_graph``'s advisory lock), so pods share the graphs that lag
at once. Mirrors the aggregation worker runtime. A **liveness
loop** (every ``LIVENESS_SECS``) lowers the watermark of an idle graph whose FalkorDB key is gone
or restored behind it, so the poll reseeds it. A **retire loop** drops the old key a moved graph
left, once its new key has caught up (``keymigrate.retire_moved_keys``). A **capacity loop**
(``residency.CapacityLoop``) always runs: each pass reads the Graph residency switch (Admin →
Features) and decides — on, which keys FalkorDB holds; off, bringing evicted graphs back; unreadable,
nothing. The per-provider count budget (``evict_once``) is no longer run.

The **transfer** lane (import / export / publish, and a dedicated package-inspect slot) and the
**bootstrap** lane (bootstraps, purges) run jobs from ``graphver.jobs`` through one
:meth:`ProjectionWorker._slot_loop` each. Production runs each lane as its own pod; compose and
dev run all three in one process.
"""
from __future__ import annotations

import asyncio
import inspect
import logging
import time
from typing import Any, Awaitable, Callable, Dict, Iterable, Optional, Set, Union, TYPE_CHECKING

from backend.app.services.background import spawn_detached

from . import config, job_lease, keymigrate
from .messaging import (
    CONSUMER_GROUP,
    PROJECTION_STREAM,
    ensure_consumer_group,
    get_broker_redis,
)
from .cache_manager import CacheManager
from .projection import FalkorProjector

if TYPE_CHECKING:
    from .bootstrap_worker import BootstrapRunner
    from .import_export.runner import JobReaper, TransferRunner
    from .purge_worker import PurgeRunner, Reaper
    from .service import GraphVersioningService

logger = logging.getLogger(__name__)

# How often the transfer lane fails the jobs nothing will ever run (runner.JobReaper).
_JOB_REAP_SECS = 60


class ProjectionWorker:
    def __init__(
        self,
        projector: FalkorProjector,
        *,
        poll_secs: Optional[int] = None,
        consumer_name: str = "proj-1",
        versioning: Optional["GraphVersioningService"] = None,
        sweep_secs: Optional[int] = None,
        evict_budget: Optional[Callable[[str], Union[int, Awaitable[int]]]] = None,
        evict_secs: Optional[int] = None,
        bootstrap: Optional["BootstrapRunner"] = None,
        purge: Optional["PurgeRunner"] = None,
        reaper: Optional["Reaper"] = None,
        transfers: Optional[TransferRunner] = None,
        inspections: Optional[TransferRunner] = None,
        job_reaper: Optional["JobReaper"] = None,
        lanes: Optional[Iterable[str]] = None,
    ):
        self._lanes = frozenset(lanes) if lanes is not None else config.worker_lanes()
        self._proj = projector
        self._poll = poll_secs or config.PROJECTION_POLL_SECS
        self._consumer = consumer_name
        self._inflight: Set[str] = set()
        self._lock = asyncio.Lock()
        self._stop = asyncio.Event()
        # The graphs waiting for a slot of the pool (:meth:`_slot`), each once, nudged ones first;
        # ``_queued`` wakes the idle slots.
        self._nudged: Dict[str, None] = {}
        self._due: Dict[str, None] = {}
        self._queued = asyncio.Event()
        self._versioning = versioning            # enables the idle-draft sweep loop
        self._sweep_secs = sweep_secs or config.DRAFT_SWEEP_SECS
        self._evict_budget = evict_budget        # provider_id -> max resident graphs; enables eviction
        self._evict_secs = evict_secs or config.EVICT_SECS
        self._cache = CacheManager(projector) if evict_budget is not None else None
        self._bootstrap = bootstrap              # enables the "enable version control" ingest loop
        self._purge = purge                      # enables reclaiming deleted graphs
        self._reaper = reaper                    # enables expiring the undo window
        self._transfers = transfers              # enables running queued import/export/publish jobs
        self._inspections = inspections          # enables the dedicated package-inspect slot
        self._job_reaper = job_reaper            # enables failing transfer jobs nothing will run

    def stop(self) -> None:
        self._stop.set()
        self._queued.set()                       # the pool's idle slots end

    async def _project_one(self, graph_id: str, *, respect_backoff: bool = True):
        async with self._lock:
            if graph_id in self._inflight:
                return None                      # already being projected — skip
            self._inflight.add(graph_id)
        try:
            # A nudge (a publish, a merge) waits out a failed pass's backoff like the poll does.
            return await self._proj.project_graph(graph_id, respect_backoff=respect_backoff)
        finally:
            async with self._lock:
                self._inflight.discard(graph_id)

    def _want(self, graph_id: str) -> None:
        """Queue a nudged graph for the next free slot, ahead of the poll's, once. One this worker
        is projecting is left to that pass, and what it doesn't reach to the next poll."""
        if graph_id in self._inflight or graph_id in self._nudged:
            return
        self._due.pop(graph_id, None)
        self._nudged[graph_id] = None
        self._queued.set()

    def _queue_due(self, graph_ids: Iterable[str]) -> None:
        """The poll's graphs, in its order, in place of the last poll's: one that has caught up
        since, here or on another worker, no longer waits."""
        self._due = dict.fromkeys(g for g in graph_ids
                                  if g not in self._inflight and g not in self._nudged)
        if self._due:
            self._queued.set()

    async def _slot(self) -> None:
        """One slot of the projection pool: project the next waiting graph, nudged ones first, one
        at a time, until stopped. A pass that fails is logged; the poll tries the graph again."""
        while not self._stop.is_set():
            waiting = self._nudged or self._due
            if not waiting:
                self._queued.clear()
                await self._queued.wait()
                continue
            graph_id = next(iter(waiting))
            del waiting[graph_id]
            try:
                await self._project_one(graph_id, respect_backoff=waiting is self._nudged)
            except Exception:
                logger.exception("projection for %s failed", graph_id)

    async def reconcile_once(self):
        """One pass of the durable backstop: project every lagging graph."""
        return await self._proj.project_pending()

    async def sweep_once(self):
        """One pass of the idle-draft janitor (plan §17 #8); no-op without a service. Open drafts
        idle longer than their workspace's ``drafts.idleCloseDays`` are closed. What a swept
        draft held in views goes with it, as on abandon, and any draft whose views were left
        unsettled by its publish or abandon is settled (``draft_views``). Import/export artifacts
        older than ``OBJECT_STORE_TTL_HOURS`` are swept from the object store — but never the
        inputs a job may still read — and the staged rows of imports finished more than
        ``STAGING_GC_DAYS`` ago from ``import_rows``. Drafts merged or abandoned longer ago than
        their workspace's retention window (``draft_retention``) have their changes removed, for
        at most ``DRAFT_PRUNE_PASS_SECS`` a pass. Each window is run once, for the graphs it holds
        for (``settings.effective.by_workspace``); forever skips it, and while the settings can't
        be read nothing is closed or removed."""
        if self._versioning is None:
            return []
        from backend.app.services.settings import effective

        swept = []
        for days, workspace_ids, except_ids in await effective.by_workspace(
                "drafts.idleCloseDays") or ():
            if days != "forever":
                swept += await self._versioning.sweep_idle_drafts(
                    ttl_days=days, workspace_ids=workspace_ids, except_workspace_ids=except_ids)
        from backend.app.services import draft_views

        try:
            if swept:
                await draft_views.discard(swept)
            await draft_views.settle(self._versioning)
        except Exception:  # noqa: BLE001 — the drafts are swept; their views settle next pass
            logger.exception("settling the views of finished drafts failed")
        try:
            from .import_export.import_worker import sweep_staged_rows

            await sweep_staged_rows(older_than_days=config.STAGING_GC_DAYS)
        except Exception:  # noqa: BLE001 — tried again next pass
            logger.exception("sweeping finished imports' staged rows failed")
        try:
            from .draft_retention import KEY

            deadline = time.monotonic() + config.DRAFT_PRUNE_PASS_SECS    # for every window
            for days, workspace_ids, except_ids in await effective.by_workspace(KEY) or ():
                if days != "forever":
                    await self._versioning.prune_closed_drafts(
                        older_than_days=days, budget_secs=max(0.0, deadline - time.monotonic()),
                        workspace_ids=workspace_ids, except_workspace_ids=except_ids)
        except Exception:  # noqa: BLE001 — carried on next pass
            logger.exception("removing closed drafts' changes failed")
        try:
            # Read right before anything is deleted: an input of a queued, running or resumable job
            # is kept however old. Unread, nothing is deleted this pass.
            from .import_export.uploads import jobs_input_prefixes

            keep = await jobs_input_prefixes()
        except Exception:  # noqa: BLE001 — tried again next pass
            logger.exception("reading the inputs jobs still need failed; nothing is swept this pass")
            return swept
        try:
            from backend.app.services.view_transfer.package import prune_uploads

            await prune_uploads(keep_prefixes=keep)
        except Exception:  # noqa: BLE001 — tried again next pass
            logger.exception("pruning view package uploads failed")
        try:
            from backend.app.services.storage.object_store import get_object_store

            await get_object_store().sweep(older_than_hours=config.OBJECT_STORE_TTL_HOURS,
                                           keep_prefixes=keep)
        except Exception:  # noqa: BLE001 — tried again next pass
            logger.exception("sweeping expired import/export artifacts failed")
        return swept

    async def evict_once(self):
        """One pass of the per-provider RAM-budget cache janitor (plan §16.5 #9-10):
        within each FalkorDB provider, evict the coldest resident graphs above that
        provider's budget. Pinned/in-flight graphs are skipped (evicting deeper to
        compensate); no-op without a budget resolver."""
        if self._cache is None:
            return []
        evicted = []
        for provider in await self._cache.resident_providers():
            raw = self._evict_budget(provider)
            budget = await raw if inspect.isawaitable(raw) else raw
            if budget <= 0:
                continue                          # 0 ⇒ unlimited for this provider
            resident = await self._cache.resident_count(provider)
            need = resident - budget
            if need <= 0:
                continue
            done = 0
            for gid in await self._cache.lru_candidates(provider, limit=resident):
                if done >= need:
                    break
                if await self._cache.evict(gid, drop_graph=self._proj.drop_graph):
                    evicted.append(gid)
                    done += 1
        return evicted

    async def run(self) -> None:
        """Run the enabled lanes until :meth:`stop`. Each lane runs only what was given to it, and
        nothing of a lane that is not enabled — the consumer group included, so a transfer pod
        never joins the projection stream."""
        loops = []
        if "projection" in self._lanes:
            await ensure_consumer_group()
            await self._reclaim_pending()
            loops += [self._poll_loop(), self._stream_loop(),
                      *(self._slot() for _ in range(max(1, config.PROJECTION_CONCURRENCY)))]
            if self._versioning is not None:
                loops.append(self._sweep_loop())
            # Each pass reads the switch and decides; the count budget is not run: off, what it
            # evicted would only be loaded back.
            loops.append(self._capacity_loop())
            if config.LIVENESS_SECS > 0:
                loops.append(self._liveness_loop())
            loops.append(self._retire_loop())
            loops.append(self._tell_loop())
            loops.append(self._heads_identity_loop())
        if "transfer" in self._lanes:
            if self._transfers is not None:
                loops.append(self._slot_loop(self._transfers, slots=config.TRANSFER_SLOTS,
                                             name="transfer", poll_secs=config.TRANSFER_POLL_SECS))
            if self._inspections is not None:
                loops.append(self._slot_loop(self._inspections, slots=1, name="inspect",
                                             poll_secs=config.TRANSFER_POLL_SECS))
            if self._job_reaper is not None:
                loops.append(self._job_reap_loop())
        if "bootstrap" in self._lanes:
            # "Enable version control" and package seeds, then purges. ``JobORM`` is the durable
            # queue for both, so a job survives a worker restart and one whose worker died is taken
            # over once its heartbeat goes stale — no second Redis stream to keep alive.
            if self._bootstrap is not None:
                loops.append(self._slot_loop(self._bootstrap, slots=config.BOOTSTRAP_SLOTS,
                                             name="bootstrap", poll_secs=config.INGEST_POLL_SECS))
            if self._purge is not None:
                loops.append(self._slot_loop(self._purge, slots=1, name="purge",
                                             poll_secs=config.INGEST_POLL_SECS))
            if self._reaper is not None:
                loops.append(self._reap_loop())
        await asyncio.gather(*loops)

    async def _slot_loop(self, runner, *, slots: int, name: str, poll_secs: float) -> None:
        """Run ``runner``'s jobs, up to ``slots`` at a time, each a task of its own, until stopped.

        The runner protocol: ``claim_one()`` returns what it claimed — a :class:`job_lease.Lease`,
        or (a runner not yet on the lease) a job id — or None when nothing is claimable; and
        ``run_job(claimed)`` runs it to the end, recording any failure on the job rather than
        raising. A claimed lease is kept alive by the process's LeaseKeeper while it runs.

        On stop it claims nothing more and DRAINS: every running lease is told to stop at its next
        boundary (``lease.drain``), where it hands its job back (``Lease.release``: pending again,
        cursor kept) for another worker to resume; those still running after ``DRAIN_SECS`` are
        cancelled, and release under a shield on their way out."""
        running: Dict[asyncio.Task, Any] = {}
        try:
            while not self._stop.is_set():
                running = {t: c for t, c in running.items() if not t.done()}
                try:
                    while len(running) < slots and not self._stop.is_set():
                        claimed = await runner.claim_one()
                        if claimed is None:
                            break
                        job_id = getattr(claimed, "job_id", claimed)
                        running[spawn_detached(self._run_claimed(runner, claimed),
                                               name=f"{name} {job_id}")] = claimed
                except Exception:
                    logger.exception("%s slot loop error", name)
                try:
                    await asyncio.wait_for(self._stop.wait(), timeout=poll_secs)
                except asyncio.TimeoutError:
                    pass                          # not stopping: look for claimable jobs again
            await self._drain(name, running)
        except asyncio.CancelledError:
            # The loop itself was cancelled (an in-process worker shut down without waiting out
            # the drain): cancel its jobs too, so they release now rather than go stale and wait
            # for a takeover.
            for task in running:
                task.cancel()
            raise

    @staticmethod
    async def _drain(name: str, running: Dict[asyncio.Task, Any]) -> None:
        live = {t: c for t, c in running.items() if not t.done()}
        if not live:
            return
        for claimed in live.values():
            if isinstance(claimed, job_lease.Lease):
                claimed.drain.set()
        logger.info("%s: draining %d running job(s) for up to %ss", name, len(live),
                    config.DRAIN_SECS)
        _, late = await asyncio.wait(live, timeout=config.DRAIN_SECS)
        for task in late:
            task.cancel()
        await asyncio.gather(*late, return_exceptions=True)

    @staticmethod
    async def _run_claimed(runner, claimed) -> None:
        """``runner.run_job(claimed)``, with a claimed lease renewed by the process's LeaseKeeper
        for exactly as long as it runs."""
        keeper = job_lease.running_keeper()
        lease = claimed if isinstance(claimed, job_lease.Lease) else None
        if keeper is not None and lease is not None:
            keeper.register(lease)
        try:
            await runner.run_job(claimed)
        finally:
            if keeper is not None and lease is not None:
                keeper.unregister(lease)

    async def _job_reap_loop(self) -> None:
        """Fail the transfer jobs nothing will ever run (see ``runner.JobReaper``), then hand back
        the drafts held ``publishing`` by a publish job that ended without landing, and the fork
        reviews held ``merging`` by such a merge job; and tell the people whose bulk property jobs
        have ended what became of them (``import_export.job_notices``)."""
        while not self._stop.is_set():
            try:
                await self._job_reaper.run_once()
            except Exception:
                logger.exception("job reaper error")
            try:
                from .service import GraphVersioningService
                released = await GraphVersioningService().release_publishing()
                if released:
                    logger.info("reopened %d draft(s) whose publish job ended", len(released))
                handed_back = await GraphVersioningService().release_merging()
                if handed_back:
                    logger.info("handed back %d fork review(s) whose merge job ended",
                                len(handed_back))
            except Exception:
                logger.exception("publishing release error")
            try:
                from .import_export.job_notices import JobNotices
                await JobNotices().run_once()
            except Exception:
                logger.exception("job notices error")
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=_JOB_REAP_SECS)
            except asyncio.TimeoutError:
                pass

    async def _reap_loop(self) -> None:
        """Expire the undo window. The ONLY thing that ever turns a soft delete into a real one.

        Every other path leaves a deleted data source fully restorable; this asks, on a slow
        timer, which tombstones are older than the grace period and queues their purge. If this
        loop never runs, nothing is destroyed — which is the correct failure mode for the loop
        whose job is destruction."""
        while not self._stop.is_set():
            try:
                await self._reaper.run_once()
            except Exception:
                logger.exception("reaper error")
            try:
                await self._reaper.fork_rows()          # each fork's data source, with its graph
            except Exception:
                logger.exception("reaper fork rows error")
            try:
                await self._reaper.fork_copies()        # earlier releases' copies of forks
            except Exception:
                logger.exception("reaper fork copies error")
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=config.REAP_POLL_SECS)
            except asyncio.TimeoutError:
                pass

    async def _poll_loop(self) -> None:
        from backend.app.services.settings import effective

        while not self._stop.is_set():
            # The projector's pacing reads the versioned-graph settings per statement, as this
            # process last refreshed them (build_policy.current): refreshed here, each poll, never
            # raising.
            await effective.refresh()
            try:
                self._queue_due(await self._proj.pending_graphs())
            except Exception:
                logger.exception("projection poll loop error")
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=self._poll)
            except asyncio.TimeoutError:
                pass

    async def _sweep_loop(self) -> None:
        while not self._stop.is_set():
            try:
                swept = await self.sweep_once()
                if swept:
                    logger.info("auto-abandoned %d idle draft(s)", len(swept))
            except Exception:
                logger.exception("draft sweep loop error")
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=self._sweep_secs)
            except asyncio.TimeoutError:
                pass

    async def _evict_loop(self) -> None:
        while not self._stop.is_set():
            try:
                evicted = await self.evict_once()
                if evicted:
                    logger.info("evicted %d cold graph(s) from the FalkorDB cache", len(evicted))
            except Exception:
                logger.exception("eviction loop error")
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=self._evict_secs)
            except asyncio.TimeoutError:
                pass

    async def _capacity_loop(self) -> None:
        """Residency (doc 17): a capacity pass every policy interval — evictions by class, idle
        time and each master's memory, and the loads admission lets start, as the Graph residency
        switch read at the start of the pass allows. One leader across workers: a pass another
        worker holds is skipped here."""
        from .residency import CapacityLoop
        from .residency_policy import resolve

        capacity = CapacityLoop(self._proj)
        while not self._stop.is_set():
            try:
                await capacity.run_once()
            except Exception:
                logger.exception("capacity loop error")
            try:
                await asyncio.wait_for(self._stop.wait(),
                                       timeout=(await resolve()).capacity_interval_secs)
            except asyncio.TimeoutError:
                pass                                # the interval elapsed: run the next pass

    async def _liveness_loop(self) -> None:
        while not self._stop.is_set():
            try:
                reset = await self._proj.check_liveness()
                if reset:
                    logger.warning("liveness reset the projection watermark of %d graph(s)",
                                   len(reset))
            except Exception:
                logger.exception("projection liveness loop error")
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=config.LIVENESS_SECS)
            except asyncio.TimeoutError:
                pass

    async def _retire_loop(self) -> None:
        """Drop the old keys moved graphs have left, once each may go (doc 14 KeyMigration)."""
        while not self._stop.is_set():
            try:
                done = await keymigrate.retire_moved_keys(self._proj)
                if done:
                    logger.warning("retired %d old projection key(s) of moved graphs", len(done))
            except Exception:
                logger.exception("projection key retire loop error")
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=config.LIVENESS_SECS or 60)
            except asyncio.TimeoutError:
                pass

    async def _heads_identity_loop(self) -> None:
        """Upkeep of the heads' identity (heads_identity.py): build its indexes online and backfill
        the graphs made before its columns, a few minutes a pass, until both are done — then a look
        an hour, which finds nothing to do. Until a graph is done its reads search the version log."""
        from . import heads_identity

        while not self._stop.is_set():
            wait = 3600.0
            try:
                out = await heads_identity.maintain(budget_secs=240)
                if out.get("skipped") is None and not (out.get("indexes") and not out.get("pending")):
                    wait = 30.0
                elif out.get("graphs"):
                    logger.info("heads identity: %s", out)
            except Exception:
                logger.exception("heads identity upkeep failed")
                wait = 300.0
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=wait)
            except asyncio.TimeoutError:
                pass

    async def _tell_loop(self) -> None:
        """Tell the people watching each graph of the versions it published since they were told
        (``digest.tell_pending``), off every commit's path: at most one unread notification per
        graph each, nobody twice, and one worker at a time per graph."""
        from . import digest

        while not self._stop.is_set():
            try:
                await digest.tell_pending()
            except Exception:
                logger.exception("watcher telling loop error")
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=digest.TELL_POLL_SECS)
            except asyncio.TimeoutError:
                pass

    async def _stream_loop(self) -> None:
        from backend.common.adapters.redis_bus import bus_error_retry_delay

        client = get_broker_redis()
        while not self._stop.is_set():
            try:
                resp = await client.xreadgroup(
                    CONSUMER_GROUP, self._consumer, {PROJECTION_STREAM: ">"},
                    count=16, block=1000,
                )
            except Exception as exc:
                # Auth-aware (same contract as the other consumer loops):
                # NOAUTH/WRONGPASS — a rotated or wrong bus credential —
                # backs off long with an actionable message instead of
                # hot-looping at 1/s with a generic traceback.
                await asyncio.sleep(bus_error_retry_delay(
                    exc, logger, what="projection stream XREADGROUP",
                ))
                continue
            # Queued for the pool, then acknowledged: a wake-up lost with this process is a graph
            # that still lags, which the next poll, here or on another pod, queues again.
            for _stream, msgs in resp or []:
                for msg_id, fields in msgs:
                    gid = (fields or {}).get("graph_id")
                    if gid:
                        self._want(gid)
                    await client.xack(PROJECTION_STREAM, CONSUMER_GROUP, msg_id)

    async def _reclaim_pending(self) -> None:
        """Re-claim messages a crashed consumer left un-ACKed (PEL recovery), queued for the pool."""
        try:
            client = get_broker_redis()
            _cursor, msgs, _ = await client.xautoclaim(
                PROJECTION_STREAM, CONSUMER_GROUP, self._consumer,
                min_idle_time=60000, count=64,
            )
            for msg_id, fields in msgs or []:
                gid = (fields or {}).get("graph_id")
                if gid:
                    self._want(gid)
                await client.xack(PROJECTION_STREAM, CONSUMER_GROUP, msg_id)
        except Exception:   # pragma: no cover - infra / older redis without XAUTOCLAIM
            logger.debug("projection PEL recovery skipped", exc_info=True)


def build_worker(projector: FalkorProjector, graph_factory, *, lanes: Iterable[str],
                 import_export: Callable[[], object], consumer: Optional[str] = None,
                 evict_budget: Optional[Callable[[str], Union[int, Awaitable[int]]]] = None,
                 ) -> ProjectionWorker:
    """The worker for ``lanes``, with what each enabled lane runs and nothing of the others — ONE
    wiring, shared by the standalone worker (``__main__``) and the dev in-process path (``main.py``),
    so the two cannot drift (the in-process path once lacked the transfer lane altogether).

    ``import_export`` builds the API's ImportExportService for the transfer lane's jobs;
    ``consumer`` names this process (the pod's hostname) to the projection stream and the logs."""
    from .bootstrap_worker import BootstrapRunner
    from .import_export.runner import INSPECT_TYPES, JobReaper, TransferRunner
    from .purge_worker import PurgeRunner, Reaper
    from .service import GraphVersioningService

    lanes = frozenset(lanes)
    projection, transfer, bootstrap = ("projection" in lanes, "transfer" in lanes,
                                       "bootstrap" in lanes)
    return ProjectionWorker(
        projector, lanes=lanes, consumer_name=consumer or "proj-1",
        versioning=GraphVersioningService() if projection else None,
        evict_budget=evict_budget if projection else None,
        # "Enable version control" jobs: a 10M-entity source is copied here, off the web tier, in
        # resumable windows (see bootstrap_worker). With the projector's rollup-rebuild hook: a
        # duplicate collapse deletes copies from the source graph, and the :AGGREGATED rollups
        # computed over them must be rebuilt as a publish's would be. With the projector itself:
        # a new data source seeded from a view package is projected into its new key by the job.
        bootstrap=BootstrapRunner(
            graph_factory, consumer=consumer or "boot-1",
            on_rollups_stale=getattr(projector, "_on_rollups_stale", None),
            projector=projector,
        ) if bootstrap else None,
        purge=PurgeRunner(graph_factory, consumer=consumer or "purge-1") if bootstrap else None,
        reaper=Reaper(graph_factory=graph_factory) if bootstrap else None,
        transfers=TransferRunner(import_export) if transfer else None,
        inspections=TransferRunner(import_export, types=INSPECT_TYPES) if transfer else None,
        job_reaper=JobReaper() if transfer else None,
    )
