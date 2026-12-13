"""The required backend job is only a gate while it still reads the list.

`tests/ci-required-files.txt` names the test files that must pass before a
merge. A list like that fails quietly in two ways, and both have happened to
this repo's CI before: an entry stops pointing at a file that exists, so
pytest is handed a path it skips over; or the workflow step that reads it is
edited away, and the list sits there looking like coverage while gating
nothing at all.

Neither shows up as a red build. This is what makes them show up.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[2]
_LIST = Path(__file__).parent / "ci-required-files.txt"
_E2E_LIST = Path(__file__).parent / "ci-versioning-e2e-files.txt"
_IE_LIST = Path(__file__).parent / "ci-import-export-e2e-files.txt"
_WORKFLOW = _REPO / ".github" / "workflows" / "backend-tests.yml"


def _entries(path: Path = _LIST) -> list[str]:
    return [
        line.strip()
        for line in path.read_text().splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    ]


# GRAPHVER_E2E files the versioning-e2e job does not run, and why.
_E2E_NOT_RUN: dict[str, str] = {
    "tests/integration/test_system_status.py": (
        "probes every dev-stack service (aggregation control plane and worker, "
        "stats, graph service); the job starts only Postgres, FalkorDB and Redis"
    ),
}


def _graphver_e2e_files() -> set[str]:
    integration = _REPO / "backend" / "tests" / "integration"
    return {
        str(p.relative_to(_REPO / "backend"))
        for p in integration.glob("test_*.py")
        if "GRAPHVER_E2E" in p.read_text()
    }


@pytest.mark.parametrize("path", [_LIST, _E2E_LIST, _IE_LIST], ids=lambda p: p.name)
def test_every_listed_file_exists(path: Path) -> None:
    """A path that no longer resolves is handed to pytest and quietly does
    nothing — the file was renamed or deleted and its subject stopped being
    gated, with a green build the whole way."""
    missing = [e for e in _entries(path) if not (_REPO / "backend" / e).is_file()]
    assert missing == [], (
        f"{path.name} names files that do not exist: {missing}. Rename the "
        f"entry, or delete it if the subject is genuinely gone."
    )


@pytest.mark.parametrize("path", [_LIST, _E2E_LIST, _IE_LIST], ids=lambda p: p.name)
def test_the_list_is_sorted_and_has_no_duplicates(path: Path) -> None:
    """So a reviewer can see at a glance what a diff to it adds, and so the
    same file cannot be gated twice while another is missed."""
    entries = _entries(path)
    assert entries == sorted(set(entries)), (
        "Keep the list sorted with no duplicates: "
        "`sort -u` the non-comment lines."
    )


def test_the_required_job_actually_reads_the_list() -> None:
    """The list is not the gate — the workflow step that reads it is. Editing
    that step away leaves a file full of paths that looks exactly like
    coverage and enforces nothing.

    Read as YAML, not sliced out of the file's text. The text form asked
    whether ``continue-on-error`` appeared anywhere between the required job's
    name and ``full-suite:`` — so adding any job between the two (the live
    FalkorDB job, say, which is informational by design) put ITS
    ``continue-on-error`` inside the slice and failed this on a workflow that
    was perfectly correct. The question was always about one job; ask it of
    that job.
    """
    import yaml

    jobs = yaml.safe_load(_WORKFLOW.read_text())["jobs"]
    required = jobs.get("connectivity-suite")
    assert required is not None, (
        f"{_WORKFLOW.name} no longer has a `connectivity-suite` job — the one "
        f"that gates {_LIST.name}."
    )
    steps = yaml.safe_dump(required.get("steps", []))
    assert _LIST.name in steps, (
        f"The REQUIRED job in {_WORKFLOW.name} no longer reads {_LIST.name}. "
        f"Every file it names is ungated until it does."
    )
    assert not required.get("continue-on-error"), (
        "The job reading the list became informational; it gates nothing now."
    )
    assert "full-suite" in jobs, "Expected the informational full-suite job."


def test_the_graph_read_path_is_gated() -> None:
    """The subjects this list exists for.

    A keyword selector cannot be trusted to catch these — that is why the
    list exists — so name them. Each is a file whose failure a user would
    feel: the cache that decides whether opening a view costs ten seconds,
    the routing that decides whether the replicas do any work, and the
    capacity arithmetic that decides whether a rebuild OOMs a shard.
    """
    entries = set(_entries())
    for must in (
        "tests/test_graph_cache.py",
        "tests/test_falkordb_replica_reads.py",
        "tests/test_graph_store_topology.py",
        "tests/test_shard_capacity.py",
        "tests/test_aggregated_read_budget.py",
        "tests/test_label_cache_warmup.py",
        "tests/test_configmap_matches_manifests.py",
    ):
        assert must in entries, f"{must} is not gated by the required job"


def test_the_placement_contract_is_gated() -> None:
    """Which layer of a view an entity is in. The shared corpus holds the
    Python reference and the TypeScript twin together, and the legacy engine,
    layout, import and export tests are what pin "flag off = today's
    placement" — a user feels any of them as entities in the wrong column.
    """
    entries = set(_entries())
    for must in (
        "tests/test_placement_conformance.py",
        "tests/test_view_placement.py",
        "tests/test_assignment_engine.py",
        "tests/test_layout_config.py",
        "tests/test_import_view_assignments.py",
        "tests/test_export_view_scope.py",
        "tests/test_assignment_engine_contract.py",
        "tests/test_import_view_assignments_contract.py",
        "tests/test_view_layer_rule_validation.py",
        "tests/test_placement_legacy_parity.py",
        "tests/test_placement_dry_run.py",
    ):
        assert must in entries, f"{must} is not gated by the required job"


def test_the_versioned_graph_is_gated() -> None:
    """The versioned graph's own invariants: the three-way merge, the main
    write lock, the bootstrap windows, projection single-flight, purge's
    ownership guard, the ontology gate and the job leases. A user feels any
    of them failing as lost, overwritten or destroyed data."""
    entries = set(_entries())
    for must in (
        "tests/test_versioning_core.py",
        "tests/test_versioning_concurrency.py",
        "tests/test_bootstrap_worker_unit.py",
        "tests/test_projection_single_flight.py",
        "tests/test_purge_ownership_guard.py",
        "tests/test_versioning_ontology_rules.py",
        "tests/test_typed_patch_merge.py",
        "tests/test_fold_batch_ops.py",
        "tests/test_job_lease.py",
    ):
        assert must in entries, f"{must} is not gated by the required job"


def test_every_graphver_e2e_file_runs_or_is_excused() -> None:
    """A new GRAPHVER_E2E file that is in neither the job's list nor the
    excuses is skipped by every job, which is how the suite went unrun."""
    listed = set(_entries(_E2E_LIST))
    found = _graphver_e2e_files()
    unrun = sorted(found - listed - set(_E2E_NOT_RUN))
    assert unrun == [], (
        f"GRAPHVER_E2E files no job runs: {unrun}. Add them to {_E2E_LIST.name}, "
        f"or excuse them in _E2E_NOT_RUN with a reason."
    )
    assert not listed & set(_E2E_NOT_RUN), "A file is both listed and excused."


def test_the_versioning_e2e_job_reads_its_list() -> None:
    """The list gates nothing unless the job reads it with the E2E gates on."""
    import yaml

    job = yaml.safe_load(_WORKFLOW.read_text())["jobs"].get("versioning-e2e")
    assert job is not None, f"{_WORKFLOW.name} has no `versioning-e2e` job."
    assert _E2E_LIST.name in yaml.safe_dump(job.get("steps", []))
    env = job.get("env", {})
    assert env.get("GRAPHVER_E2E") == "1", "Without GRAPHVER_E2E every file skips."
    assert env.get("RUN_FALKOR_LIVE") == "1", "Without RUN_FALKOR_LIVE the live files skip."


def test_import_and_export_gate_the_merge() -> None:
    """The import and export E2E files fail the versioning-e2e job; the rest of
    its list does not. Their list must stay inside the E2E list (the rest step
    runs the E2E list without them, so a file only here would run nowhere else),
    hold every import and export file, and be read by a step the job does not
    excuse."""
    import yaml

    gated, e2e = _entries(_IE_LIST), _entries(_E2E_LIST)
    assert set(gated) <= set(e2e), f"Not in {_E2E_LIST.name}: {sorted(set(gated) - set(e2e))}"
    named = [e for e in e2e if re.match(r"tests/integration/test_(import|export)_", e)]
    for must in named + [
        "tests/integration/test_concurrent_imports.py",
        "tests/integration/test_offline_round_trip.py",
        "tests/integration/test_graph_changes_in_parts.py",
        "tests/integration/test_jsonb_number_spellings.py",
    ]:
        assert must in gated, f"{must} is not gated: add it to {_IE_LIST.name}"
    job = yaml.safe_load(_WORKFLOW.read_text())["jobs"]["versioning-e2e"]
    assert not job.get("continue-on-error"), "The job became informational; it gates nothing now."
    # The rest step names the list too, to leave its files out.
    runs = [s for s in job["steps"]
            if _IE_LIST.name in s.get("run", "") and _E2E_LIST.name not in s.get("run", "")]
    assert runs, f"No step of the versioning-e2e job runs {_IE_LIST.name}."
    assert not any(s.get("continue-on-error") for s in runs), (
        f"The step reading {_IE_LIST.name} became informational; it gates nothing now.")


@pytest.mark.parametrize("entry", _entries() + _entries(_E2E_LIST))
def test_each_entry_is_a_file_pytest_collects(entry: str) -> None:
    """A directory or a helper module in the list is not a no-op — pytest
    walks a directory and would silently widen the gate, and a non-`test_`
    module contributes nothing while reading as coverage."""
    assert entry.startswith("tests/"), entry
    assert Path(entry).name.startswith("test_"), entry
    assert entry.endswith(".py"), entry
    assert re.fullmatch(r"[\w./-]+", entry), f"{entry} needs shell quoting"
