"""Every FalkorDB this repository starts is one version, and one the board may trust.

FalkorDB before 4.22.3, and the 6.x line, loses an index's zero entries when it builds the index
again from an RDB (a restart, a failover, a replica's full sync: FalkorDB #3512), and the board
then reads its top level walking every entity's parents (``falkordb_engine``). The compose files,
CI's services, Helm, the image the Kubernetes overlays build, the topologies and the scripts that
start one each name the image's version. A pin that moves alone (Dependabot once moved the
Kubernetes image by itself) runs an engine nothing else is tested on, and an image named without
a version is whatever ``latest`` is that day (the 6.x line). The benchmark's notion of production
follows the same pin.
"""
from __future__ import annotations

import ast
import re
from pathlib import Path

from backend.app.providers.falkordb_engine import keeps_index_zeros

ROOT = Path(__file__).resolve().parents[2]
IMAGE = re.compile(r"falkordb/falkordb(?::(?P<tag>[\w.-]+))?")
#: Where a FalkorDB image is chosen. ``docs/`` is left out: it records which version each
#: measurement was taken on.
PLACES = [
    *ROOT.glob("docker-compose*.yml"),
    *(ROOT / ".github" / "workflows").glob("*.y*ml"),
    *(p for p in (ROOT / "deploy").rglob("*") if p.suffix in {".yml", ".yaml", ".md"}),
    *(ROOT / "data").rglob("Dockerfile*"),
    *ROOT.glob("*.sh"),
    *(ROOT / "scripts").glob("*.sh"),
    ROOT / "backend" / "scripts" / "README.md",
]
#: Each of these must name the image: a scan that found nothing would pass on nothing.
MUST_NAME = {"docker-compose.yml", "docker-compose.test.yml", ".github/workflows/backend-tests.yml",
             ".github/workflows/versioning-scale.yml", "deploy/helm/dataviz/values.yaml",
             "data/quickstart/Dockerfile.falkordb", "start_services.sh"}


def _pins() -> list[tuple[str, int, str | None]]:
    found = []
    for path in sorted(set(PLACES)):
        if not path.is_file():
            continue
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            for match in IMAGE.finditer(line):
                found.append((path.relative_to(ROOT).as_posix(), number, match["tag"]))
    return found


def _version(tag: str) -> int:
    major, minor, patch = (int(part) for part in tag.lstrip("v").split("."))
    return major * 10000 + minor * 100 + patch


def _bench_production() -> str:
    tree = ast.parse((ROOT / "backend" / "scripts" / "bench_board_scale.py").read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(getattr(t, "id", None) == "PRODUCTION_FALKORDB"
                                                for t in node.targets):
            return node.value.value
    raise AssertionError("bench_board_scale.py has no PRODUCTION_FALKORDB")


def test_every_place_that_starts_falkordb_names_one_version():
    pins = _pins()
    assert MUST_NAME <= {path for path, _, _ in pins}, MUST_NAME - {path for path, _, _ in pins}
    unpinned = [f"{path}:{number}" for path, number, tag in pins if not tag]
    assert not unpinned, f"FalkorDB named without a version (whatever latest is): {unpinned}"
    tags = {tag for _, _, tag in pins}
    assert len(tags) == 1, f"FalkorDB pinned to several versions: {sorted(pins, key=lambda p: p[2])}"


def test_the_pinned_version_keeps_an_index_s_zero_entries():
    (tag,) = {tag for _, _, tag in _pins()}
    assert re.fullmatch(r"v\d+\.\d+\.\d+", tag), tag
    assert keeps_index_zeros(_version(tag)), f"{tag} loses its indexes' zero entries on a reload"


def test_the_benchmark_takes_the_pinned_version_for_production():
    (tag,) = {tag for _, _, tag in _pins()}
    assert _bench_production() == tag.lstrip("v")


def test_the_scan_finds_what_it_should_and_nothing_else():
    """The pattern reads a tag where there is one, and none where the image is named bare."""
    assert [m["tag"] for m in IMAGE.finditer("image: falkordb/falkordb:v4.22.6 # was v4.18.11")] == ["v4.22.6"]
    assert [m["tag"] for m in IMAGE.finditer("docker run -d falkordb/falkordb")] == [None]
    assert [m["tag"] for m in IMAGE.finditer("FROM falkordb/falkordb:latest AS base")] == ["latest"]
    assert [m["tag"] for m in IMAGE.finditer("image: REGISTRY/falkordb:latest")] == []
    assert _version("v4.22.6") == 42206 and not keeps_index_zeros(_version("v4.18.11"))
