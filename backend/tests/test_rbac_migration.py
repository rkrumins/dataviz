"""Regression tests for the RBAC Phase 1 Alembic migration.

These tests don't run the migration against Postgres — that happens in
CI / integration tests. What they DO catch is drift between the parts
of the codebase that share the permission catalogue:

  * the seed lists in the migration file
  * the wildcard catalogue in ``permission_service``
  * the ``role_bindings`` / ``resource_grants`` enum constraints

A change to one without the other is the most likely class of bug for
this layer; these tests are the cheapest possible canary for it.
"""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest


_VERSIONS_DIR = Path(__file__).resolve().parent.parent / "alembic" / "versions"
_MIGRATION_PATH = _VERSIONS_DIR / "20260430_1200_rbac_schema.py"
# Phase 18 added the workspace read/manage split for ontology / catalog /
# provider. Those leaves are seeded here, not in the Phase-1 migration, so the
# seed-vs-collapser check must account for them too.
_WS_READS_MIGRATION_PATH = _VERSIONS_DIR / "20260605_1200_phase18_ws_reads.py"
# View-sharing rework added workspace:view:publish (gates enterprise
# visibility). Seeded by its own data migration, same pattern as Phase 18.
_VIEW_PUBLISH_MIGRATION_PATH = _VERSIONS_DIR / "20260731_1300_view_publish.py"
# Analytics added system:analytics:read — the dedicated platform privilege for
# the Analytics section. Same pattern again.
_ANALYTICS_PERM_MIGRATION_PATH = _VERSIONS_DIR / "20260823_1200_analytics_perm.py"
# ACCESS R0 added workspace:datasource:publish (advances a versioned data
# source's Published version) and the workspace_publisher role.
_DATASOURCE_PUBLISH_MIGRATION_PATH = (
    _VERSIONS_DIR / "20261017_1000_datasource_publish.py"
)
_PLAYGROUND_MIGRATION_PATH = _VERSIONS_DIR / "20261120_1000_playground.py"
# Layout templates added system:templates:manage — curating organization
# templates and hiding built-ins. Seeded by the layout-templates revision.
_TEMPLATES_MIGRATION_PATH = _VERSIONS_DIR / "20261018_1200_layout_templates.py"
# Workspace access added workspace:members:add and the Workspace steward role
# — answering access requests and adding people as viewers or members.
_WS_ACCESS_MIGRATION_PATH = _VERSIONS_DIR / "20261019_1000_ws_access.py"
# Service accounts added system:service-accounts:manage — creating them,
# choosing their managers and granting their workspace roles.
_SERVICE_ACCOUNTS_MIGRATION_PATH = _VERSIONS_DIR / "20261023_1200_service_accounts.py"
# Native queries added workspace:native-query:read — running one's own
# read-only queries on a workspace's data sources.
_NATIVE_QUERY_MIGRATION_PATH = _VERSIONS_DIR / "20261024_1000_native_query.py"
# Org-wide read for service accounts added the org_reader role.
_ORG_READ_MIGRATION_PATH = _VERSIONS_DIR / "20261026_1200_sa_org_read.py"
# The AI assistant added workspace:ai:use — asking it about a workspace's data.
_AI_ASSISTANT_MIGRATION_PATH = _VERSIONS_DIR / "20261121_1000_ai_assistant.py"
# Joining the AI line with main's granted it to the Playground member, made on main meanwhile.
_MERGE_AI_MIGRATION_PATH = _VERSIONS_DIR / "20261212_1000_merge_ai.py"
# Creating semantic layers split workspace:ontology:create off manage.
_ONTOLOGY_CREATE_MIGRATION_PATH = _VERSIONS_DIR / "20261201_1000_ontology_create.py"


def _load_migration(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(scope="module")
def migration_module():
    return _load_migration(_MIGRATION_PATH, "_rbac_migration")


@pytest.fixture(scope="module")
def ws_reads_migration_module():
    return _load_migration(_WS_READS_MIGRATION_PATH, "_rbac_ws_reads_migration")


def test_migration_file_exists():
    assert _MIGRATION_PATH.exists(), f"missing migration: {_MIGRATION_PATH}"


def test_migration_revision_chain(migration_module):
    """Down-revision must point at the previous migration on disk so the
    chain stays linear. If a later migration is appended, this test
    will fail and prompt updating the chain."""
    assert migration_module.revision == "20260430_1200_rbac_schema"
    assert migration_module.down_revision == "20260426_1600_job_event_log"


def test_permissions_catalogue_is_well_formed(migration_module):
    perms = migration_module._PERMISSIONS
    # No duplicate ids
    ids = [p[0] for p in perms]
    assert len(ids) == len(set(ids)), f"duplicate permission ids: {ids}"
    # Every category is one of the allowed values
    for _id, _desc, cat in perms:
        assert cat in {"system", "workspace", "resource"}, f"bad category for {_id}"


def test_admin_role_gets_every_permission(migration_module):
    perm_ids = {p[0] for p in migration_module._PERMISSIONS}
    admin_perms = {p for r, p in migration_module._ROLE_PERMISSIONS if r == "admin"}
    assert admin_perms == perm_ids, (
        "admin must be granted every permission in the catalogue. "
        f"Missing from admin: {perm_ids - admin_perms}; "
        f"Extra on admin: {admin_perms - perm_ids}"
    )


def test_user_role_subset_of_catalogue(migration_module):
    perm_ids = {p[0] for p in migration_module._PERMISSIONS}
    user_perms = {p for r, p in migration_module._ROLE_PERMISSIONS if r == "user"}
    assert user_perms <= perm_ids
    # Sanity: user role must include the minimum to do its job.
    assert "workspace:view:create" in user_perms
    assert "workspace:view:edit" in user_perms
    assert "workspace:view:read" in user_perms


def test_viewer_role_is_read_only(migration_module):
    viewer_perms = {p for r, p in migration_module._ROLE_PERMISSIONS if r == "viewer"}
    assert "workspace:view:read" in viewer_perms
    # Viewer must not have any write or admin perms
    forbidden = {p for p in viewer_perms if any(
        kw in p for kw in (":create", ":edit", ":delete", ":manage", ":admin")
    )}
    assert forbidden == set(), f"viewer has forbidden perms: {forbidden}"


def test_seed_leaves_match_catalogue(migration_module, ws_reads_migration_module):
    """The wildcard collapser in ``permission_service`` knows about a
    fixed set of leaves per prefix. They must match the seeded permission
    catalogue exactly — otherwise we'd either fail to collapse claims
    that should be wildcards, or emit a wildcard for a partially
    granted set.

    The catalogue is seeded across more than one migration: the Phase-1
    schema migration plus the Phase-18 workspace-reads migration (which
    owns the ontology / catalog / provider leaves) plus the view-publish
    migration (which owns ``workspace:view:publish``) plus the
    datasource-publish migration (which owns
    ``workspace:datasource:publish``)."""
    from backend.app.services.permission_service import _SEED_LEAVES

    assert _VIEW_PUBLISH_MIGRATION_PATH.exists(), (
        f"missing migration: {_VIEW_PUBLISH_MIGRATION_PATH}"
    )
    view_publish_module = _load_migration(
        _VIEW_PUBLISH_MIGRATION_PATH, "_rbac_view_publish_migration"
    )

    perm_ids = {p[0] for p in migration_module._PERMISSIONS}
    perm_ids |= {p[0] for p in ws_reads_migration_module._NEW_PERMISSIONS}
    perm_ids |= {p[0] for p in view_publish_module._NEW_PERMISSIONS}
    perm_ids |= {
        p[0] for p in _load_migration(
            _DATASOURCE_PUBLISH_MIGRATION_PATH, "_rbac_ds_publish_migration"
        )._NEW_PERMISSIONS
    }
    perm_ids.add(_load_migration(_ONTOLOGY_CREATE_MIGRATION_PATH, "_rbac_ont_create_migration")._PERMISSION)
    for prefix, leaves in _SEED_LEAVES.items():
        expected = {p for p in perm_ids if p.startswith(prefix + ":")}
        assert leaves == expected, (
            f"prefix {prefix!r}: collapser knows {sorted(leaves)} but "
            f"catalogue has {sorted(expected)}"
        )


def test_view_publish_seed_convergence():
    """``workspace:view:publish`` must exist in BOTH seed paths — the
    fresh-install seed (``rbac_seed``) and the migration chain — with the
    same role grants, and the resolver's collapse/implication sets must
    know the new leaf. Divergence here means fresh installs and migrated
    databases authorise publishing differently."""
    from backend.app.config import rbac_seed
    from backend.app.services.permission_service import (
        _SEED_LEAVES,
        _WORKSPACE_CATEGORY_LEAVES,
    )

    perm = "workspace:view:publish"

    assert _VIEW_PUBLISH_MIGRATION_PATH.exists(), (
        f"missing migration: {_VIEW_PUBLISH_MIGRATION_PATH}"
    )
    mod = _load_migration(_VIEW_PUBLISH_MIGRATION_PATH, "_view_publish_migration")

    # Migration side.
    migration_perm_ids = {p[0] for p in mod._NEW_PERMISSIONS}
    assert migration_perm_ids == {perm}
    migration_grants = set(mod._NEW_ROLE_PERMISSIONS)
    assert migration_grants == {("org_admin", perm), ("super_admin", perm)}, (
        "publish is granted to org_admin + super_admin explicitly; "
        "workspace_admin gets it via workspace:admin auto-implication, "
        f"got: {sorted(migration_grants)}"
    )

    # Fresh-install seed side.
    assert perm in {p["id"] for p in rbac_seed.PERMISSIONS}
    seed_grants = {(r, p) for r, p in rbac_seed.ROLE_GRANTS if p == perm}
    assert seed_grants == migration_grants, (
        f"rbac_seed grants {sorted(seed_grants)} but the migration grants "
        f"{sorted(migration_grants)}"
    )

    # No plain-member tier may hold publish in either path.
    for role in ("workspace_member", "workspace_data_engineer",
                 "workspace_viewer", "org_auditor"):
        assert (role, perm) not in set(rbac_seed.ROLE_GRANTS)

    # Resolver knowledge: the wildcard collapse set MUST include the new
    # leaf (otherwise legacy workspace:view:* wildcards silently imply
    # publish for plain members), and workspace:admin must auto-imply it.
    assert perm in _SEED_LEAVES["workspace:view"]
    assert perm in _WORKSPACE_CATEGORY_LEAVES


def test_datasource_publish_seed_convergence():
    """``workspace:datasource:publish`` and ``workspace_publisher`` must
    land the same in both seed paths — the migration chain and the
    fresh-install seed — and in ``SYSTEM_ROLE_DEFAULTS``, which "Reset to
    default" re-applies. The resolver must know the new leaf, or every
    member's read+manage pair collapses to ``workspace:datasource:*`` and
    satisfies publish."""
    import json

    from backend.app.config import rbac_seed
    from backend.app.services.permission_service import (
        _SEED_LEAVES,
        _WORKSPACE_CATEGORY_LEAVES,
    )
    from backend.common.role_defaults import SYSTEM_ROLE_DEFAULTS

    perm, role = "workspace:datasource:publish", "workspace_publisher"
    assert _DATASOURCE_PUBLISH_MIGRATION_PATH.exists(), (
        f"missing migration: {_DATASOURCE_PUBLISH_MIGRATION_PATH}"
    )
    mod = _load_migration(
        _DATASOURCE_PUBLISH_MIGRATION_PATH, "_ds_publish_migration"
    )
    assert (mod.revision, mod.down_revision) == (
        "20261017_1000_datasource_publish", "20261024_1000_native_query",
    )

    # Permission row: the same text in both paths.
    assert [p[0] for p in mod._NEW_PERMISSIONS] == [perm]
    seed_perm = next(p for p in rbac_seed.PERMISSIONS if p["id"] == perm)
    assert (seed_perm["category"], seed_perm["description"]) == (
        mod._NEW_PERMISSIONS[0][1], mod._NEW_PERMISSIONS[0][2],
    )
    assert seed_perm["long_description"] == mod._NEW_LONG_DESCRIPTIONS[perm]
    assert json.loads(seed_perm["examples"]) == mod._NEW_EXAMPLES[perm]

    # Role row: one description in the migration, the seed and the defaults.
    [(name, description, scope_type)] = mod._NEW_ROLES
    seed_role = next(r for r in rbac_seed.SYSTEM_ROLES if r["name"] == role)
    assert name == role
    assert (seed_role["description"], seed_role["scope_type"]) == (
        description, scope_type,
    )
    assert SYSTEM_ROLE_DEFAULTS[role].description == description

    # Grants: the migration adds exactly what the seed holds for them, less
    # what a later revision (20261121_1000_ai_assistant) granted the role too.
    seed_grants = {(r, p) for r, p in rbac_seed.ROLE_GRANTS if p != "workspace:ai:use"}
    assert set(mod._NEW_ROLE_PERMISSIONS) == {
        (r, p) for r, p in seed_grants if p == perm or r == role
    }
    holders = {r for r, p in seed_grants if p == perm}
    assert holders == {
        "org_admin", "super_admin", "workspace_data_engineer", role,
    }
    member = {p for r, p in seed_grants if r == "workspace_member"}
    assert {p for r, p in seed_grants if r == role} == member | {perm}
    assert SYSTEM_ROLE_DEFAULTS[role].permissions == member | {perm, "workspace:ai:use"}
    assert {
        n for n, d in SYSTEM_ROLE_DEFAULTS.items() if perm in d.permissions
    } == holders

    assert perm in _SEED_LEAVES["workspace:datasource"]
    assert perm in _WORKSPACE_CATEGORY_LEAVES


def test_every_workspace_template_role_reads_as_a_word():
    """Inbox messages name a workspace role through ``role_label``
    ("Your Publisher access ends…"), never its raw name."""
    from backend.common.roles import WORKSPACE_TEMPLATE_ROLES, role_label

    assert {r for r in WORKSPACE_TEMPLATE_ROLES if role_label(r) == r} == set()
    assert role_label("workspace_publisher") == "Publisher"


def test_every_role_reads_as_a_name_never_with_underscores():
    """The Playground's role has its own name, and so does every role the platform seeds; a
    custom role reads as its name in words."""
    from backend.app.config.rbac_seed import SYSTEM_ROLES as ROLES
    from backend.app.services import playground_policy
    from backend.common.roles import RoleName, role_label

    assert playground_policy.PLAYGROUND_ROLE == RoleName.WORKSPACE_PLAYGROUND_MEMBER.value
    assert role_label("workspace_playground_member") == "Playground member"
    assert [r["name"] for r in ROLES if "_" in role_label(r["name"])] == []
    assert role_label("marketing_lead") == "Marketing lead"
    assert role_label("data-quality__reviewers") == "Data quality reviewers"
    assert role_label("Finance Analysts") == "Finance Analysts"


def test_datasource_publish_migration_runs_and_reverts():
    """Upgrade twice (chain-replay over a seeded database is a no-op),
    then downgrade: the permission and its grants go, and the role goes
    only once nothing binds it — a bound publisher keeps member access."""
    import sqlalchemy as sa
    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    from backend.app.db.models import (
        Base,
        PermissionORM,
        RoleBindingORM,
        RoleORM,
        RolePermissionORM,
    )

    perm, role = "workspace:datasource:publish", "workspace_publisher"
    mod = _load_migration(
        _DATASOURCE_PUBLISH_MIGRATION_PATH, "_ds_publish_migration_run"
    )

    def run(conn, step):
        with Operations.context(MigrationContext.configure(conn)):
            getattr(mod, step)()

    def grants(conn):
        return set(conn.execute(sa.text(
            "SELECT role_name, permission_id FROM role_permissions"
        )).all())

    def roles(conn):
        return set(conn.execute(sa.text("SELECT name FROM roles")).scalars())

    with sa.create_engine("sqlite://").connect() as conn:
        Base.metadata.create_all(conn, tables=[
            PermissionORM.__table__, RoleORM.__table__,
            RolePermissionORM.__table__, RoleBindingORM.__table__,
        ])
        before = {"org_admin", "super_admin", "workspace_data_engineer",
                  "workspace_member"}
        for name in sorted(before):
            conn.execute(sa.text(
                "INSERT INTO roles (name, scope_type, is_system, created_at,"
                " updated_at) VALUES (:n, 'global', TRUE, 'now', 'now')"
            ), {"n": name})

        run(conn, "upgrade")
        run(conn, "upgrade")
        assert conn.execute(sa.text(
            "SELECT id FROM permissions"
        )).scalars().all() == [perm]
        assert conn.execute(sa.text(
            "SELECT is_system FROM roles WHERE name = :n"
        ), {"n": role}).scalar() in (True, 1)
        assert grants(conn) == set(mod._NEW_ROLE_PERMISSIONS)

        conn.execute(sa.text(
            "INSERT INTO role_bindings (id, subject_type, subject_id,"
            " role_name, scope_type, scope_id, granted_at, source)"
            " VALUES ('bnd_1', 'user', 'usr_1', :n, 'workspace', 'ws_1',"
            " 'now', 'local')"
        ), {"n": role})
        run(conn, "downgrade")
        assert conn.execute(sa.text("SELECT id FROM permissions")).all() == []
        assert roles(conn) == before | {role}
        assert grants(conn) == {
            (r, p) for r, p in mod._NEW_ROLE_PERMISSIONS
            if r == role and p != perm
        }

        conn.execute(sa.text("DELETE FROM role_bindings"))
        run(conn, "upgrade")
        run(conn, "downgrade")
        assert roles(conn) == before
        assert grants(conn) == set()


def test_phase_1_role_enum_matches_repo_validation():
    """The ``role_bindings`` check constraint is mirrored in
    ``binding_repo._validate``. They must agree so app-level errors
    match DB errors."""
    from backend.app.db.repositories import binding_repo

    # Roles allowed by the repo MUST be exactly the Phase 1 enum.
    assert binding_repo.VALID_ROLE_NAMES_PHASE_1 == {"admin", "user", "viewer"}


def test_grant_role_enum_is_narrower_than_global_role():
    """Resource grants intentionally use a smaller role enum to keep
    resource-scope semantics explicit. This guards against someone
    expanding the grant role enum to include 'admin' (which would
    confuse the action matrix)."""
    from backend.app.db.repositories import grant_repo, binding_repo

    assert grant_repo.VALID_GRANT_ROLES == {"editor", "viewer"}
    assert grant_repo.VALID_GRANT_ROLES <= binding_repo.VALID_ROLE_NAMES_PHASE_1 | {"editor"}


def test_analytics_permission_reaches_an_existing_database():
    """``system:analytics:read`` must be seeded by a migration, not only by
    ``rbac_seed``.

    ``seed_reference_data`` runs on the VIRGIN-database path only — an existing
    deployment has always taken its RBAC rows from the migration chain. A
    permission added to ``rbac_seed`` alone therefore reaches fresh installs and
    nothing else: the row is absent, the grants are absent, it cannot be given
    to a custom role, and it never appears in the role-matrix admin UI. The
    section then runs entirely on the older permissions kept for compatibility,
    which is the dedicated privilege doing nothing at all.
    """
    from backend.app.config import rbac_seed

    perm = "system:analytics:read"

    assert _ANALYTICS_PERM_MIGRATION_PATH.exists(), (
        f"missing migration: {_ANALYTICS_PERM_MIGRATION_PATH}"
    )
    mod = _load_migration(_ANALYTICS_PERM_MIGRATION_PATH, "_analytics_perm_migration")

    # Migration side.
    assert {p[0] for p in mod._NEW_PERMISSIONS} == {perm}
    migration_grants = set(mod._NEW_ROLE_PERMISSIONS)
    assert migration_grants == {
        ("org_admin", perm), ("org_auditor", perm), ("super_admin", perm),
    }, f"unexpected grants: {sorted(migration_grants)}"

    # Fresh-install seed side — the two paths must land on the same rows.
    assert perm in {p["id"] for p in rbac_seed.PERMISSIONS}
    seed_grants = {(r, p) for r, p in rbac_seed.ROLE_GRANTS if p == perm}
    assert seed_grants == migration_grants, (
        f"rbac_seed grants {sorted(seed_grants)} but the migration grants "
        f"{sorted(migration_grants)}"
    )


def test_templates_permission_reaches_an_existing_database():
    """``system:templates:manage`` is seeded by the migration AND ``rbac_seed``,
    with the same grants — fresh installs and migrated databases must agree on
    who curates the organization's templates. ``org_admin`` needs its row:
    ``system:org-admin`` passes workspace checks only, never a system one."""
    from backend.app.config import rbac_seed
    from backend.common.role_defaults import SYSTEM_ROLE_DEFAULTS

    perm = "system:templates:manage"
    assert _TEMPLATES_MIGRATION_PATH.exists(), f"missing migration: {_TEMPLATES_MIGRATION_PATH}"
    mod = _load_migration(_TEMPLATES_MIGRATION_PATH, "_layout_templates_migration")

    assert mod._PERMISSION == perm
    migration_grants = set(mod._ROLE_PERMISSIONS)
    assert migration_grants == {("org_admin", perm), ("super_admin", perm)}

    assert perm in {p["id"] for p in rbac_seed.PERMISSIONS}
    seed_grants = {(r, p) for r, p in rbac_seed.ROLE_GRANTS if p == perm}
    assert seed_grants == migration_grants
    # "Reset to default" re-applies these bundles; without the entry a reset
    # would quietly take curation away from both roles.
    for role, _ in migration_grants:
        assert perm in SYSTEM_ROLE_DEFAULTS[role].permissions, role


def test_members_add_permission_and_steward_reach_an_existing_database():
    """``workspace:members:add`` and ``workspace_steward`` arrive by migration
    AND ``rbac_seed``, with the same rows, and "Reset to default" restores the
    same bundles: fresh installs and migrated databases must agree on who may
    let people into a workspace. ``workspace:admin`` implies it in code, which
    is why ``workspace_admin`` carries no row of its own."""
    from backend.app.config import rbac_seed
    from backend.app.services.permission_service import _WORKSPACE_CATEGORY_LEAVES
    from backend.common.role_defaults import SYSTEM_ROLE_DEFAULTS

    perm, role = "workspace:members:add", "workspace_steward"
    assert _WS_ACCESS_MIGRATION_PATH.exists(), f"missing migration: {_WS_ACCESS_MIGRATION_PATH}"
    mod = _load_migration(_WS_ACCESS_MIGRATION_PATH, "_ws_access_migration")
    assert (mod._PERMISSION, mod._ROLE) == (perm, role)

    seed_perm = next(p for p in rbac_seed.PERMISSIONS if p["id"] == perm)
    assert (seed_perm["description"], seed_perm["long_description"]) == (
        mod._DESCRIPTION, mod._LONG_DESCRIPTION,
    )
    seed_role = next(r for r in rbac_seed.SYSTEM_ROLES if r["name"] == role)
    assert seed_role["description"] == mod._ROLE_DESCRIPTION

    migration_grants = set(mod._ROLE_PERMISSIONS)
    # Less what a later revision granted the role too.
    later = {(r, p) for r, p in rbac_seed.ROLE_GRANTS
             if p in ("workspace:native-query:read", "workspace:ai:use")}
    seed_grants = {(r, p) for r, p in rbac_seed.ROLE_GRANTS if p == perm or r == role} - later
    assert seed_grants == migration_grants
    for granted_role, granted in migration_grants:
        assert granted in SYSTEM_ROLE_DEFAULTS[granted_role].permissions, granted_role

    # A steward is a member who can also let people in.
    member = SYSTEM_ROLE_DEFAULTS["workspace_member"].permissions
    assert SYSTEM_ROLE_DEFAULTS[role].permissions == member | {perm}
    assert perm in _WORKSPACE_CATEGORY_LEAVES


def test_service_accounts_permission_reaches_an_existing_database():
    """``system:service-accounts:manage`` is seeded by the migration AND
    ``rbac_seed``, with the same text and grants, and "Reset to default"
    restores it: fresh installs and migrated databases must agree on who looks
    after service accounts. ``org_admin`` needs its row: ``system:org-admin``
    passes workspace checks only, never a system one."""
    from backend.app.config import rbac_seed
    from backend.common.role_defaults import SYSTEM_ROLE_DEFAULTS

    perm = "system:service-accounts:manage"
    assert _SERVICE_ACCOUNTS_MIGRATION_PATH.exists()
    mod = _load_migration(_SERVICE_ACCOUNTS_MIGRATION_PATH, "_service_accounts_migration")
    assert mod._PERMISSION == perm

    seed_perm = next(p for p in rbac_seed.PERMISSIONS if p["id"] == perm)
    assert seed_perm["category"] == "system"
    assert (seed_perm["description"], seed_perm["long_description"]) == (
        mod._DESCRIPTION, mod._LONG_DESCRIPTION,
    )
    assert json.loads(seed_perm["examples"]) == mod._EXAMPLES
    migration_grants = set(mod._ROLE_PERMISSIONS)
    assert migration_grants == {("org_admin", perm), ("super_admin", perm)}
    assert {(r, p) for r, p in rbac_seed.ROLE_GRANTS if p == perm} == migration_grants
    for role, _ in migration_grants:
        assert perm in SYSTEM_ROLE_DEFAULTS[role].permissions, role


def test_native_query_permission_reaches_an_existing_database():
    """``workspace:native-query:read`` arrives by migration AND ``rbac_seed``,
    with the same rows, and "Reset to default" restores it: every system role
    that reads data sources holds it, ``workspace:admin`` implies it in code,
    and org auditors reach it as a ``:read`` permission."""
    from backend.app.config import rbac_seed
    from backend.app.services.permission_service import _WORKSPACE_CATEGORY_LEAVES
    from backend.common.role_defaults import SYSTEM_ROLE_DEFAULTS

    perm = "workspace:native-query:read"
    assert _NATIVE_QUERY_MIGRATION_PATH.exists(), f"missing migration: {_NATIVE_QUERY_MIGRATION_PATH}"
    mod = _load_migration(_NATIVE_QUERY_MIGRATION_PATH, "_native_query_migration")
    assert mod._PERMISSION == perm

    seed_perm = next(p for p in rbac_seed.PERMISSIONS if p["id"] == perm)
    assert (seed_perm["description"], seed_perm["long_description"]) == (
        mod._DESCRIPTION, mod._LONG_DESCRIPTION,
    )
    migration_grants = set(mod._ROLE_PERMISSIONS)
    # workspace_publisher comes later, with 20261017_1000_datasource_publish, which grants it too;
    # and the Playground member, with the migration that makes the role.
    publish = _load_migration(_DATASOURCE_PUBLISH_MIGRATION_PATH, "_ds_publish_migration")
    playground = _load_migration(_PLAYGROUND_MIGRATION_PATH, "_playground_migration")
    later = {(r, p) for r, p in publish._NEW_ROLE_PERMISSIONS + playground._ROLE_PERMISSIONS if p == perm}
    assert later == {("workspace_publisher", perm), ("workspace_playground_member", perm)}
    assert migration_grants | later == {(r, perm) for r, p in rbac_seed.ROLE_GRANTS if p == perm}
    readers = {r for r, p in rbac_seed.ROLE_GRANTS if p == "workspace:datasource:read"}
    assert {r for r, _ in migration_grants | later} == readers
    for role, spec in SYSTEM_ROLE_DEFAULTS.items():
        reads = "workspace:datasource:read" in spec.permissions
        assert (perm in spec.permissions) == reads, role
    assert perm in _WORKSPACE_CATEGORY_LEAVES


def test_ontology_create_permission_reaches_an_existing_database():
    """``workspace:ontology:create`` arrives by migration AND ``rbac_seed``, with the same text and
    the same grants, and "Reset to default" restores it: every built-in role that manages
    semantic layers holds it, ``workspace:admin`` implies it in code, and it never collapses into
    a wildcard read+manage could stand for."""
    from backend.app.config import rbac_seed
    from backend.app.services.permission_service import _SEED_LEAVES, _WORKSPACE_CATEGORY_LEAVES
    from backend.common.role_defaults import SYSTEM_ROLE_DEFAULTS

    perm = "workspace:ontology:create"
    assert _ONTOLOGY_CREATE_MIGRATION_PATH.exists(), f"missing migration: {_ONTOLOGY_CREATE_MIGRATION_PATH}"
    mod = _load_migration(_ONTOLOGY_CREATE_MIGRATION_PATH, "_ontology_create_migration")
    assert mod._PERMISSION == perm
    assert mod.revision == _ONTOLOGY_CREATE_MIGRATION_PATH.stem and len(mod.revision) <= 32

    seed_perm = next(p for p in rbac_seed.PERMISSIONS if p["id"] == perm)
    assert (seed_perm["category"], seed_perm["description"], seed_perm["long_description"]) == (
        "workspace", mod._DESCRIPTION, mod._LONG_DESCRIPTION,
    )
    assert json.loads(seed_perm["examples"]) == mod._EXAMPLES
    seed_grants = {(r, p) for r, p in rbac_seed.ROLE_GRANTS if p == perm}
    assert set(mod._ROLE_PERMISSIONS) == seed_grants
    managers = {r for r, p in rbac_seed.ROLE_GRANTS if p == "workspace:ontology:manage"}
    assert {r for r, _ in seed_grants} == managers
    for role, spec in SYSTEM_ROLE_DEFAULTS.items():
        assert (perm in spec.permissions) == ("workspace:ontology:manage" in spec.permissions), role
    assert perm in _WORKSPACE_CATEGORY_LEAVES
    assert perm in _SEED_LEAVES["workspace:ontology"]


def test_the_org_reader_role_reaches_an_existing_database():
    """``org_reader`` is seeded by the migration AND ``rbac_seed``, with the
    same text and its one grant, and "Reset to default" restores it: fresh
    installs and migrated databases must agree on what reading every
    workspace gives a service account — ``system:org-viewer``, the one
    platform permission an account's claims keep, and nothing else."""
    from backend.app.config import rbac_seed
    from backend.common.role_defaults import SYSTEM_ROLE_DEFAULTS
    from backend.common.service_accounts import SERVICE_ACCOUNT_GLOBAL_PERMISSIONS

    role = "org_reader"
    assert _ORG_READ_MIGRATION_PATH.exists(), f"missing migration: {_ORG_READ_MIGRATION_PATH}"
    mod = _load_migration(_ORG_READ_MIGRATION_PATH, "_org_read_migration")
    assert mod._ROLE == role
    seed_role = next(r for r in rbac_seed.SYSTEM_ROLES if r["name"] == role)
    assert (seed_role["scope_type"], seed_role["description"]) == ("global", mod._ROLE_DESCRIPTION)
    assert set(mod._ROLE_PERMISSIONS) == {(role, "system:org-viewer")}
    assert {(r, p) for r, p in rbac_seed.ROLE_GRANTS if r == role} == set(mod._ROLE_PERMISSIONS)
    assert SYSTEM_ROLE_DEFAULTS[role].permissions == SERVICE_ACCOUNT_GLOBAL_PERMISSIONS


def test_the_ai_permission_reaches_an_existing_database():
    """``workspace:ai:use`` arrives by migration AND ``rbac_seed``, with the
    same text and grants, and "Reset to default" restores it: every system
    role that reads data sources holds it, and ``workspace:admin`` implies it
    in code."""
    from backend.app.config import rbac_seed
    from backend.app.services.permission_service import _WORKSPACE_CATEGORY_LEAVES
    from backend.common.role_defaults import SYSTEM_ROLE_DEFAULTS

    perm = "workspace:ai:use"
    assert _AI_ASSISTANT_MIGRATION_PATH.exists(), f"missing migration: {_AI_ASSISTANT_MIGRATION_PATH}"
    mod = _load_migration(_AI_ASSISTANT_MIGRATION_PATH, "_ai_assistant_migration")
    assert mod._PERMISSION == perm

    seed_perm = next(p for p in rbac_seed.PERMISSIONS if p["id"] == perm)
    assert seed_perm["category"] == "workspace"
    assert (seed_perm["description"], seed_perm["long_description"]) == (
        mod._DESCRIPTION, mod._LONG_DESCRIPTION,
    )
    assert json.loads(seed_perm["examples"]) == mod._EXAMPLES
    # The Playground member comes later, with the merge revision: the role may not exist yet here.
    merge = _load_migration(_MERGE_AI_MIGRATION_PATH, "_merge_ai_migration")
    later = {(r, p) for r, p in merge._ROLE_PERMISSIONS if p == perm}
    assert later == {("workspace_playground_member", perm)}
    grants = {(r, perm) for r in mod._ROLES} | later
    assert grants == {(r, p) for r, p in rbac_seed.ROLE_GRANTS if p == perm}
    readers = {r for r, p in rbac_seed.ROLE_GRANTS if p == "workspace:datasource:read"}
    assert {r for r, _ in grants} == readers
    for role, spec in SYSTEM_ROLE_DEFAULTS.items():
        reads = "workspace:datasource:read" in spec.permissions
        assert (perm in spec.permissions) == reads, role
    assert perm in _WORKSPACE_CATEGORY_LEAVES


def test_who_publishes_data_is_said_in_the_role_descriptions_everywhere():
    """Data engineer publishes versioned data sources by default and Workspace member doesn't — on
    a fresh install (the seed), a migrated database (20261017's grant) and after "Reset to default"
    (the defaults) — and each role's description, what a role picker shows, says so. The
    description migration moves only a description still at its seeded words, and the seed and
    the defaults hold its new words."""
    from backend.app.config import rbac_seed
    from backend.common.role_defaults import SYSTEM_ROLE_DEFAULTS

    publish = "workspace:datasource:publish"
    grants = set(rbac_seed.ROLE_GRANTS)
    granted = _load_migration(_DATASOURCE_PUBLISH_MIGRATION_PATH, "_ds_publish_for_words")
    for role, publishes in (("workspace_data_engineer", True), ("workspace_publisher", True),
                            ("workspace_member", False)):
        assert ((role, publish) in grants) is publishes, role
        assert (publish in SYSTEM_ROLE_DEFAULTS[role].permissions) is publishes, role
        assert ((role, publish) in set(granted._NEW_ROLE_PERMISSIONS)) is publishes, role

    path = _VERSIONS_DIR / "20261109_1200_publish_words.py"
    assert path.exists(), f"missing migration: {path}"
    mod = _load_migration(path, "_publish_words_migration")
    assert (mod.revision, mod.down_revision) == (
        "20261109_1200_publish_words", "20261103_1200_subset_views",
    )
    assert set(mod.DESCRIPTIONS) == {"workspace_data_engineer", "workspace_member"}
    seed = {r["name"]: r["description"] for r in rbac_seed.SYSTEM_ROLES}
    for role, (before, now) in mod.DESCRIPTIONS.items():
        assert before != now, role
        assert seed[role] == now == SYSTEM_ROLE_DEFAULTS[role].description, role
    assert "publishes" in mod.DESCRIPTIONS["workspace_data_engineer"][1]
    assert "Publishing them needs Publisher" in mod.DESCRIPTIONS["workspace_member"][1]


def test_the_analytics_permission_is_offered_to_the_client():
    """The server's privileged list and the nav catalogue's must agree.

    ``useAnalyticsAccess`` reads the catalogue entry to decide whether a caller
    is privileged. While the catalogue omitted the dedicated permission, a
    holder of it was not merely missing a nav item — the route guard refused
    them with a panel saying the section was not open on this deployment, which
    was untrue: the server would have served them the whole document.
    """
    from backend.app.services.analytics_scope import PRIVILEGED_PERMISSIONS
    from backend.app.services.nav_catalogue import get_catalogue

    spec = get_catalogue().sidebar["analytics"].spec
    assert set(spec.perms) == set(PRIVILEGED_PERMISSIONS), (
        "nav catalogue and analytics_scope disagree about who is privileged: "
        f"{sorted(set(spec.perms) ^ set(PRIVILEGED_PERMISSIONS))}"
    )
