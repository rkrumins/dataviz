"""
Pydantic models for the management database layer.
Covers: graph connections, ontology configs, assignment rule sets, saved views.
"""
import json
import math
from typing import List, Literal, Optional, Dict, Any
from urllib.parse import urlparse
from pydantic import BaseModel, Field, field_validator, model_validator
from enum import Enum


class ProviderType(str, Enum):
    FALKORDB = "falkordb"
    NEO4J = "neo4j"
    DATAHUB = "datahub"
    SPANNER = "spanner"


# ============================================
# Connection Models
# ============================================

# Service-account JSON key shape we require for Spanner registrations
# (anything less and the google-cloud-spanner client can't construct
# `service_account.Credentials.from_service_account_info`). Validated
# at request boundary so a bad paste returns 400 with a clear message
# instead of a 500 deep in the provider's first probe.
_SPANNER_SA_REQUIRED_KEYS = {"type", "project_id", "private_key", "client_email"}


class ConnectionCredentials(BaseModel):
    username: Optional[str] = None
    password: Optional[str] = None
    token: Optional[str] = None
    # Spanner-specific. Both are snake_case to match the FE wizard payload.
    project_id: Optional[str] = None
    service_account_json: Optional[str] = None
    # FalkorDB per-provider dedicated cache Redis URL. Carried as a
    # credential (Fernet-encrypted, never returned) because the URL may
    # embed a password — unlike the non-secret topology config which rides
    # extra_config. Overrides the process-wide CACHE_REDIS_URL env.
    cache_redis_url: Optional[str] = None
    # ── Dedicated CACHE endpoint credentials (Fernet-encrypted, never returned).
    # The non-secret half (host/port/db/tls paths) rides extra_config.cacheConnection.
    cache_username: Optional[str] = None
    cache_password: Optional[str] = None
    cache_sentinel_username: Optional[str] = None
    cache_sentinel_password: Optional[str] = None
    # ── FalkorDB SENTINEL daemon credentials. These used to live in
    # extra_config.falkordbConnection.sentinel — an UNENCRYPTED column that
    # ProviderResponse returns to clients. Moved here; the old location is still
    # read for one release (see falkordb_connection.load_connection_config).
    sentinel_username: Optional[str] = None
    sentinel_password: Optional[str] = None

    class Config:
        populate_by_name = True
        extra = "forbid"  # silent drops are how B2 happened — fail loudly instead


class ConnectionCreateRequest(BaseModel):
    name: str
    provider_type: ProviderType
    host: Optional[str] = None
    port: Optional[int] = None
    graph_name: Optional[str] = None
    credentials: Optional[ConnectionCredentials] = None
    tls_enabled: bool = False
    extra_config: Optional[Dict[str, Any]] = Field(None, alias="extraConfig")

    class Config:
        populate_by_name = True


class ConnectionUpdateRequest(BaseModel):
    name: Optional[str] = None
    host: Optional[str] = None
    port: Optional[int] = None
    graph_name: Optional[str] = Field(None, alias="graphName")
    credentials: Optional[ConnectionCredentials] = None
    tls_enabled: Optional[bool] = Field(None, alias="tlsEnabled")
    is_active: Optional[bool] = Field(None, alias="isActive")
    extra_config: Optional[Dict[str, Any]] = Field(None, alias="extraConfig")

    class Config:
        populate_by_name = True


class ConnectionResponse(BaseModel):
    id: str
    name: str
    provider_type: ProviderType = Field(alias="providerType")
    host: Optional[str] = None
    port: Optional[int] = None
    graph_name: Optional[str] = Field(None, alias="graphName")
    tls_enabled: bool = Field(alias="tlsEnabled")
    is_primary: bool = Field(alias="isPrimary")
    is_active: bool = Field(alias="isActive")
    extra_config: Optional[Dict[str, Any]] = Field(None, alias="extraConfig")
    created_at: str = Field(alias="createdAt")
    updated_at: str = Field(alias="updatedAt")
    # credentials are NEVER returned

    class Config:
        populate_by_name = True


class ConnectionTestResult(BaseModel):
    success: bool
    latency_ms: Optional[float] = Field(None, alias="latencyMs")
    error: Optional[str] = None
    provider_version: Optional[str] = Field(None, alias="providerVersion")

    class Config:
        populate_by_name = True


class GraphListResponse(BaseModel):
    graphs: List[str]
    connection_id: str = Field(alias="connectionId")

    class Config:
        populate_by_name = True


# ============================================
# Assignment Rule Set Models
# ============================================

class RuleSetCreateRequest(BaseModel):
    name: str
    description: Optional[str] = None
    layers_config: List[Dict[str, Any]] = Field(alias="layersConfig")
    is_default: bool = Field(False, alias="isDefault")

    class Config:
        populate_by_name = True


class RuleSetResponse(BaseModel):
    id: str
    connection_id: str = Field(alias="connectionId")
    name: str
    description: Optional[str] = None
    is_default: bool = Field(alias="isDefault")
    layers_config: List[Dict[str, Any]] = Field(alias="layersConfig")
    created_at: str = Field(alias="createdAt")
    updated_at: str = Field(alias="updatedAt")

    class Config:
        populate_by_name = True


# ============================================
# Management DB Config Model
# ============================================

class StorageBackend(str, Enum):
    SQLITE = "sqlite"
    POSTGRES = "postgres"
    FALKORDB = "falkordb"


class ManagementDbConfig(BaseModel):
    storage_backend: StorageBackend = Field(StorageBackend.SQLITE, alias="storageBackend")
    falkordb_conn_id: Optional[str] = Field(None, alias="falkordbConnId")
    falkordb_graph_name: Optional[str] = Field(None, alias="falkordbGraphName")
    postgres_url: Optional[str] = Field(None, alias="postgresUrl")
    updated_at: Optional[str] = Field(None, alias="updatedAt")

    class Config:
        populate_by_name = True


# ============================================
# Provider Models (workspace-centric)
# ============================================

_FALKORDB_MODES = {"standalone", "sentinel", "cluster"}


def _validate_node_list(nodes: Any, path: str) -> None:
    """Validate a list of host:port nodes (accepts [host, port] pairs,
    {host, port} objects, or "host:port" strings — matching the backend's
    falkordb_connection._parse_nodes). ``path`` is the full dotted config
    path to use in error messages (e.g. "falkordbConnection.sentinel.nodes"),
    so this helper is reusable across any topology block, not just FalkorDB's."""
    if not isinstance(nodes, list) or len(nodes) == 0:
        raise ValueError(
            f"{path} must be a non-empty list of host:port nodes."
        )
    for n in nodes:
        host = port = None
        if isinstance(n, str):
            host, _, port = n.rpartition(":")
        elif isinstance(n, dict):
            host, port = n.get("host"), n.get("port")
        elif isinstance(n, (list, tuple)) and len(n) == 2:
            host, port = n[0], n[1]
        if not host or not str(host).strip():
            raise ValueError(
                f"{path}: each node needs a non-empty host (got {n!r})."
            )
        try:
            int(port)
        except (TypeError, ValueError):
            raise ValueError(
                f"{path}: each node needs an integer port (got {n!r})."
            )


def _validate_falkordb_connection(extra_config: Optional[Dict[str, Any]]) -> None:
    """Validate extra_config.falkordbConnection shape (no-op when absent →
    standalone). Mirrors the server-side gate pattern used for Spanner so the
    wizard gets a clear 422 before anything is persisted."""
    fc = (extra_config or {}).get("falkordbConnection")
    if fc is None:
        return
    if not isinstance(fc, dict):
        raise ValueError("extra_config.falkordbConnection must be an object.")
    # Same unencrypted-column exposure as cacheConnection (see
    # _validate_cache_connection) — refuse a secret-named key carrying a real
    # value anywhere under this block, not just the fields this function
    # otherwise knows about.
    _reject_secret_keys(fc, path="falkordbConnection")
    mode = fc.get("mode") or "standalone"
    if mode not in _FALKORDB_MODES:
        raise ValueError(
            f"falkordbConnection.mode must be one of {sorted(_FALKORDB_MODES)} (got {mode!r})."
        )
    if mode == "sentinel":
        sent = fc.get("sentinel") or {}
        if not str(sent.get("masterName") or "").strip():
            raise ValueError(
                "falkordbConnection.sentinel.masterName is required in sentinel mode."
            )
        _validate_node_list(sent.get("nodes"), "falkordbConnection.sentinel.nodes")
    elif mode == "cluster":
        clus = fc.get("cluster") or {}
        _validate_node_list(clus.get("startupNodes"), "falkordbConnection.cluster.startupNodes")
    for key, caster, label in (
        ("socketTimeout", float, "a positive number"),
        ("graphPoolSize", int, "a positive integer"),
    ):
        val = fc.get(key)
        if val is None:
            continue
        try:
            if caster(val) <= 0:
                raise ValueError
        except (TypeError, ValueError):
            raise ValueError(f"falkordbConnection.{key} must be {label}.")
    # Per-provider auth gate. Optional; when present must be a bool. False
    # disables FalkorDB graph AUTH for this provider (anonymous connect).
    if "authEnabled" in fc and not isinstance(fc.get("authEnabled"), bool):
        raise ValueError("falkordbConnection.authEnabled must be a boolean.")
    # Per-provider TLS / mutual-TLS. Optional object; cert inputs are file
    # PATHS (non-secret). Applies to the graph (all topologies), preflight,
    # and the cache.
    tls = fc.get("tls")
    if tls is not None:
        if not isinstance(tls, dict):
            raise ValueError("falkordbConnection.tls must be an object.")
        if "enabled" in tls and not isinstance(tls.get("enabled"), bool):
            raise ValueError("falkordbConnection.tls.enabled must be a boolean.")
        if "checkHostname" in tls and not isinstance(tls.get("checkHostname"), bool):
            raise ValueError("falkordbConnection.tls.checkHostname must be a boolean.")
        verify = tls.get("verifyMode")
        if verify is not None and str(verify).strip().lower() not in (
            "required", "optional", "none",
        ):
            raise ValueError(
                "falkordbConnection.tls.verifyMode must be one of "
                "'required', 'optional', 'none'."
            )
        for path_key in ("caCertPath", "certPath", "keyPath"):
            val = tls.get(path_key)
            if val is not None and not isinstance(val, str):
                raise ValueError(f"falkordbConnection.tls.{path_key} must be a string path.")


_SECRET_HINTS = (
    "pass", "pwd", "pw", "secret", "token", "credential",
    "apikey", "accesskey", "privatekey", "signingkey",
)


def _normalize_secret_key(key: str) -> str:
    """Lowercase and strip "_"/"-" so "api_key", "apiKey", "API-KEY" all match
    the single normalized hint "apikey"."""
    return key.lower().replace("_", "").replace("-", "")


def _looks_like_secret_key(key: str) -> bool:
    normalized = _normalize_secret_key(key)
    return any(hint in normalized for hint in _SECRET_HINTS)


def _is_redaction_placeholder(value: Any) -> bool:
    """True for ``redact_extra_config``'s own mask ("***") and empty/None
    values — i.e. NOT a newly-introduced secret. A client that GETs a
    provider (secrets already masked to "***") and PUTs it back unmodified
    must not be rejected for echoing back its own placeholder."""
    if value is None:
        return True
    if isinstance(value, str) and (value == "***" or not value.strip()):
        return True
    return False


def _reject_secret_keys(block: Any, *, path: str) -> None:
    """Recursively reject any secret-named key (see _SECRET_HINTS) carrying a
    real value anywhere under ``block`` (dicts and lists). ``path`` is the
    full dotted prefix to use in error messages (e.g. "cacheConnection" or
    "falkordbConnection") — shared by both connection validators so they
    can't drift out of sync (same ``path``-param idiom as _validate_node_list).
    """
    if isinstance(block, dict):
        for k, v in block.items():
            sub_path = f"{path}.{k}" if path else k
            if _looks_like_secret_key(k) and not _is_redaction_placeholder(v):
                raise ValueError(
                    f"{sub_path} looks like a secret. extra_config is stored "
                    f"unencrypted and returned by the API — put it in "
                    f"credentials instead."
                )
            _reject_secret_keys(v, path=sub_path)
    elif isinstance(block, list):
        for item in block:
            _reject_secret_keys(item, path=path)


def _redact_url_userinfo(value: str) -> str:
    """Mask the password in a URL's userinfo, e.g.
    ``redis://user:pw@host:6379/0`` -> ``redis://user:***@host:6379/0``.

    Catches secrets that ride INSIDE a value under a non-secret-looking key —
    e.g. legacy Neo4j ``extra_config["redisUrl"]`` — which ``redact_extra_config``'s
    key-name scan alone would miss. Non-URL strings pass through untouched.
    """
    if "://" not in value or "@" not in value:
        return value
    try:
        parsed = urlparse(value)
    except ValueError:
        return value
    if not parsed.password:
        return value
    netloc = f"{parsed.username or ''}:***@{parsed.hostname or ''}"
    if parsed.port:
        netloc += f":{parsed.port}"
    return parsed._replace(netloc=netloc).geturl()


def redact_extra_config(extra: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """Mask secret-looking values anywhere in extra_config before it leaves the API.

    extra_config is an UNENCRYPTED column and ProviderResponse/DataSourceResponse
    return it, so any secret written there is both stored in the clear and echoed
    back. This function is purely NAME-based: it masks a secret-looking KEY
    anywhere in the tree (dicts and lists, case/separator-insensitive — see
    _SECRET_HINTS) and a password embedded in a URL's userinfo under an
    innocuous key (e.g. the legacy Neo4j ``redisUrl``). It is not a general
    secret-detection heuristic beyond those two cases.

    The schema validators (``_validate_cache_connection`` /
    ``_validate_falkordb_connection``, via the shared ``_reject_secret_keys``)
    reject a secret-named key carrying a real value at write time, in both
    ``cacheConnection`` and ``falkordbConnection``. This function is the
    belt-and-braces pass that also covers rows already in the database from
    before those validators existed.
    """
    if not extra:
        return extra

    def _walk(node: Any) -> Any:
        if isinstance(node, dict):
            return {
                k: ("***" if _looks_like_secret_key(k) and node[k]
                    else _walk(v))
                for k, v in node.items()
            }
        if isinstance(node, list):
            return [_walk(v) for v in node]
        if isinstance(node, str):
            return _redact_url_userinfo(node)
        return node

    return _walk(extra)


def _validate_cache_connection(extra: Optional[Dict[str, Any]]) -> None:
    """Validate extra_config.cacheConnection.

    extra_config is a PLAINTEXT column AND is returned by ProviderResponse, so a
    secret in here is stored in the clear and echoed back. Refuse them outright
    rather than trusting a redaction pass to catch every future key.
    """
    if not extra:
        return
    conn = extra.get("cacheConnection")
    if conn is None:
        return
    if not isinstance(conn, dict):
        raise ValueError("cacheConnection must be an object")

    _reject_secret_keys(conn, path="cacheConnection")

    mode = (conn.get("mode") or "standalone").strip().lower()
    if mode == "cluster":
        raise ValueError(
            "cacheConnection.mode 'cluster' is not supported. The cache uses SCAN + "
            "multi-key DEL and a non-zero DB index, neither of which works on a "
            "Redis Cluster. Use 'standalone' or 'sentinel'. (Cluster IS supported "
            "for the FalkorDB graph — see falkordbConnection.)"
        )
    if mode not in ("standalone", "sentinel"):
        raise ValueError(f"cacheConnection.mode must be standalone|sentinel, got {mode!r}")
    if mode == "sentinel":
        s = conn.get("sentinel") or {}
        if not s.get("masterName") or not s.get("nodes"):
            raise ValueError(
                "cacheConnection sentinel mode requires sentinel.masterName and "
                "sentinel.nodes"
            )
        # Shape-check the node list itself — without this, a malformed entry
        # (e.g. a bare string with no port) passes the 422 gate here and only
        # blows up later inside the resolver's node parsing, where it is
        # swallowed and silently degrades to cache-disabled.
        _validate_node_list(s.get("nodes"), "cacheConnection.sentinel.nodes")


class ProviderCreateRequest(BaseModel):
    name: str
    provider_type: ProviderType = Field(alias="providerType")
    host: Optional[str] = None
    port: Optional[int] = None
    credentials: Optional[ConnectionCredentials] = None
    tls_enabled: bool = Field(False, alias="tlsEnabled")
    extra_config: Optional[Dict[str, Any]] = Field(None, alias="extraConfig")
    falkor_max_resident: Optional[int] = Field(None, alias="falkorMaxResident")
    # Node-identity mapping DEFAULTS for every data source on this provider.
    # None = unset (fall through to the workspace, then the platform default);
    # "" clears an existing value back to unset. See
    # ``backend.app.services.node_identity``.
    identity_property: Optional[str] = Field(None, alias="identityProperty")
    name_property: Optional[str] = Field(None, alias="nameProperty")

    class Config:
        populate_by_name = True

    @model_validator(mode="after")
    def _validate_falkordb_connection_cfg(self) -> "ProviderCreateRequest":
        _validate_falkordb_connection(self.extra_config)
        _validate_cache_connection(self.extra_config)
        return self

    @model_validator(mode="after")
    def _validate_spanner_credentials(self) -> "ProviderCreateRequest":
        # Only Spanner has shape requirements on the credentials JSON; for
        # other provider types, the existing username/password/token fields
        # are validated by the dispatch (or not — that's a separate audit
        # item). Emulator mode skips auth entirely so credentials are
        # optional in that branch.
        if self.provider_type != ProviderType.SPANNER:
            return self
        use_emulator = bool((self.extra_config or {}).get("useEmulator"))
        if use_emulator:
            return self
        sa_json = (self.credentials.service_account_json
                   if self.credentials else None)
        if not sa_json:
            raise ValueError(
                "Spanner provider requires credentials.service_account_json "
                "(unless extra_config.useEmulator is true)."
            )
        try:
            parsed = json.loads(sa_json)
        except json.JSONDecodeError as exc:
            raise ValueError(
                f"credentials.service_account_json is not valid JSON: {exc.msg}"
            ) from exc
        if not isinstance(parsed, dict):
            raise ValueError(
                "credentials.service_account_json must be a JSON object."
            )
        missing = _SPANNER_SA_REQUIRED_KEYS - parsed.keys()
        if missing:
            raise ValueError(
                "credentials.service_account_json is missing required keys: "
                f"{sorted(missing)}. Expected a Google service-account key "
                f"with at least {sorted(_SPANNER_SA_REQUIRED_KEYS)}."
            )
        return self


class ProviderUpdateRequest(BaseModel):
    name: Optional[str] = None
    host: Optional[str] = None
    port: Optional[int] = None
    credentials: Optional[ConnectionCredentials] = None
    # Credentials updates MERGE with the stored blob (an omitted field keeps its
    # existing value) — see provider_repo.update_provider. This is the explicit
    # way to REMOVE a key outright, since "send it as null" is indistinguishable
    # from "didn't touch it" once merged.
    credentials_clear: Optional[List[str]] = Field(None, alias="credentialsClear")
    tls_enabled: Optional[bool] = Field(None, alias="tlsEnabled")
    is_active: Optional[bool] = Field(None, alias="isActive")
    extra_config: Optional[Dict[str, Any]] = Field(None, alias="extraConfig")
    falkor_max_resident: Optional[int] = Field(None, alias="falkorMaxResident")
    # Node-identity mapping DEFAULTS for every data source on this provider.
    # None = unset (fall through to the workspace, then the platform default);
    # "" clears an existing value back to unset. See
    # ``backend.app.services.node_identity``.
    identity_property: Optional[str] = Field(None, alias="identityProperty")
    name_property: Optional[str] = Field(None, alias="nameProperty")

    class Config:
        populate_by_name = True

    @model_validator(mode="after")
    def _validate_falkordb_connection_cfg(self) -> "ProviderUpdateRequest":
        _validate_falkordb_connection(self.extra_config)
        _validate_cache_connection(self.extra_config)
        return self


class ProviderResponse(BaseModel):
    id: str
    name: str
    provider_type: ProviderType = Field(alias="providerType")
    host: Optional[str] = None
    port: Optional[int] = None
    tls_enabled: bool = Field(alias="tlsEnabled")
    is_active: bool = Field(alias="isActive")
    extra_config: Optional[Dict[str, Any]] = Field(None, alias="extraConfig")
    falkor_max_resident: Optional[int] = Field(None, alias="falkorMaxResident")
    permitted_workspaces: List[str] = Field(default_factory=lambda: ["*"], alias="permittedWorkspaces")
    created_at: str = Field(alias="createdAt")
    updated_at: str = Field(alias="updatedAt")
    # credentials are NEVER returned. These non-secret flags say only WHETHER a
    # graph / cache credential is stored — so an edit form can show "stored —
    # leave blank to keep" instead of an empty field that reads as "no
    # credentials". They carry no value and are safe to return on every path.
    auth_configured: bool = Field(False, alias="authConfigured")
    cache_auth_configured: bool = Field(False, alias="cacheAuthConfigured")
    # FalkorDB sentinel-DAEMON credentials (sentinel_username/sentinel_password
    # in the blob) — the daemons authenticate separately from the data plane.
    sentinel_auth_configured: bool = Field(False, alias="sentinelAuthConfigured")
    # The provider's OWN node-identity defaults. None = this provider sets none;
    # a data source under it may still resolve one from the workspace or the
    # platform default.
    identity_property: Optional[str] = Field(None, alias="identityProperty")
    name_property: Optional[str] = Field(None, alias="nameProperty")

    class Config:
        populate_by_name = True


# ============================================
# Ontology Definition Models (standalone, versioned)
# ============================================

class OntologyCreateRequest(BaseModel):
    name: str
    description: Optional[str] = None
    version: int = 1
    scope: str = "universal"  # "universal" | "workspace"
    # Schema evolution policy: what happens when this ontology is updated and published.
    # reject   — block publish if it breaks existing data (default, safest).
    # deprecate — mark removed/renamed types deprecated; still served.
    # migrate  — apply a migration manifest to remap types automatically.
    evolution_policy: str = Field("reject", alias="evolutionPolicy")
    containment_edge_types: List[str] = Field(default_factory=list, alias="containmentEdgeTypes")
    lineage_edge_types: List[str] = Field(default_factory=list, alias="lineageEdgeTypes")
    edge_type_metadata: Dict[str, Any] = Field(default_factory=dict, alias="edgeTypeMetadata")
    entity_type_hierarchy: Dict[str, Any] = Field(default_factory=dict, alias="entityTypeHierarchy")
    root_entity_types: List[str] = Field(default_factory=list, alias="rootEntityTypes")
    entity_type_definitions: Dict[str, Any] = Field(default_factory=dict, alias="entityTypeDefinitions")
    relationship_type_definitions: Dict[str, Any] = Field(default_factory=dict, alias="relationshipTypeDefinitions")

    class Config:
        populate_by_name = True


class OntologyUpdateRequest(BaseModel):
    name: Optional[str] = None
    description: Optional[str] = None
    evolution_policy: Optional[str] = Field(None, alias="evolutionPolicy")
    containment_edge_types: Optional[List[str]] = Field(None, alias="containmentEdgeTypes")
    lineage_edge_types: Optional[List[str]] = Field(None, alias="lineageEdgeTypes")
    edge_type_metadata: Optional[Dict[str, Any]] = Field(None, alias="edgeTypeMetadata")
    entity_type_hierarchy: Optional[Dict[str, Any]] = Field(None, alias="entityTypeHierarchy")
    root_entity_types: Optional[List[str]] = Field(None, alias="rootEntityTypes")
    entity_type_definitions: Optional[Dict[str, Any]] = Field(None, alias="entityTypeDefinitions")
    relationship_type_definitions: Optional[Dict[str, Any]] = Field(None, alias="relationshipTypeDefinitions")

    class Config:
        populate_by_name = True


class OntologyImportRequest(BaseModel):
    """
    Validated import payload — mirrors the export JSON format exactly.
    All semantic fields are required so we can detect what changed.
    Metadata fields (id, timestamps, status flags) are accepted but ignored on import.
    """
    # Metadata (accepted from export JSON, ignored during import)
    id: Optional[str] = None
    version: Optional[int] = None
    scope: Optional[str] = None
    is_published: Optional[bool] = Field(None, alias="isPublished")
    is_system: Optional[bool] = Field(None, alias="isSystem")
    created_at: Optional[str] = Field(None, alias="createdAt")
    updated_at: Optional[str] = Field(None, alias="updatedAt")

    # Required semantic content
    name: str
    description: Optional[str] = None
    evolution_policy: str = Field("reject", alias="evolutionPolicy")
    entity_type_definitions: Dict[str, Any] = Field(default_factory=dict, alias="entityTypeDefinitions")
    relationship_type_definitions: Dict[str, Any] = Field(default_factory=dict, alias="relationshipTypeDefinitions")
    containment_edge_types: List[str] = Field(default_factory=list, alias="containmentEdgeTypes")
    lineage_edge_types: List[str] = Field(default_factory=list, alias="lineageEdgeTypes")
    edge_type_metadata: Dict[str, Any] = Field(default_factory=dict, alias="edgeTypeMetadata")
    entity_type_hierarchy: Dict[str, Any] = Field(default_factory=dict, alias="entityTypeHierarchy")
    root_entity_types: List[str] = Field(default_factory=list, alias="rootEntityTypes")

    class Config:
        populate_by_name = True


class OntologyImportResponse(BaseModel):
    """Result of an import operation."""
    ontology: "OntologyDefinitionResponse"
    status: str  # "created" | "updated" | "new_version" | "no_changes"
    summary: str
    changes: Optional[Dict[str, Any]] = None  # type diff if applicable

    class Config:
        populate_by_name = True


class OntologyDefinitionResponse(BaseModel):
    id: str
    name: str
    description: Optional[str] = None
    version: int
    evolution_policy: str = Field("reject", alias="evolutionPolicy")
    containment_edge_types: List[str] = Field(alias="containmentEdgeTypes")
    lineage_edge_types: List[str] = Field(alias="lineageEdgeTypes")
    edge_type_metadata: Dict[str, Any] = Field(alias="edgeTypeMetadata")
    entity_type_hierarchy: Dict[str, Any] = Field(alias="entityTypeHierarchy")
    root_entity_types: List[str] = Field(alias="rootEntityTypes")
    entity_type_definitions: Dict[str, Any] = Field(default_factory=dict, alias="entityTypeDefinitions")
    relationship_type_definitions: Dict[str, Any] = Field(default_factory=dict, alias="relationshipTypeDefinitions")
    is_published: bool = Field(alias="isPublished")
    is_system: bool = Field(False, alias="isSystem")
    scope: str = "universal"
    schema_id: str = Field("", alias="schemaId")
    revision: int = Field(0)
    created_by: Optional[str] = Field(None, alias="createdBy")
    updated_by: Optional[str] = Field(None, alias="updatedBy")
    published_by: Optional[str] = Field(None, alias="publishedBy")
    published_at: Optional[str] = Field(None, alias="publishedAt")
    deleted_by: Optional[str] = Field(None, alias="deletedBy")
    deleted_at: Optional[str] = Field(None, alias="deletedAt")
    created_at: str = Field(alias="createdAt")
    updated_at: str = Field(alias="updatedAt")
    #: The workspace that owns it (a Playground maker's own layer, or one that moved with a
    #: graph); None for an org layer.
    owner_workspace_id: Optional[str] = Field(None, alias="ownerWorkspaceId")
    #: An owned layer's reach: ``private`` to its maker, or ``workspace``.
    owner_visibility: Optional[str] = Field(None, alias="ownerVisibility")
    #: What the reader may do with it, filled in by the routes that answer with it.
    access: Optional["LayerAccess"] = None

    class Config:
        populate_by_name = True


class LayerAccess(BaseModel):
    """What the reader may do with one semantic layer: an org layer by the semantic-layer
    permission and switches, a Playground layer of one's own by being its maker."""
    can_edit: bool = Field(False, alias="canEdit")
    can_publish: bool = Field(False, alias="canPublish")
    can_delete: bool = Field(False, alias="canDelete")
    can_clone: bool = Field(False, alias="canClone")
    can_share: bool = Field(False, alias="canShare")
    can_assign: bool = Field(False, alias="canAssign")
    is_own: bool = Field(False, alias="isOwn")

    class Config:
        populate_by_name = True


OntologyDefinitionResponse.model_rebuild()


class OntologyAuditEntry(BaseModel):
    id: str
    ontology_id: str = Field(alias="ontologyId")
    schema_id: str = Field(alias="schemaId")
    action: str
    actor: Optional[str] = None
    version: Optional[int] = None
    summary: Optional[str] = None
    changes: Optional[Dict[str, Any]] = None
    created_at: str = Field(alias="createdAt")

    class Config:
        populate_by_name = True


class OntologyValidationIssue(BaseModel):
    severity: str  # "error" | "warning"
    code: str
    message: str
    affected: Optional[str] = None


class OntologyValidationResponse(BaseModel):
    is_valid: bool = Field(alias="isValid")
    issues: List[OntologyValidationIssue] = Field(default_factory=list)

    class Config:
        populate_by_name = True


class OntologyCoverageResponse(BaseModel):
    coverage_percent: float = Field(alias="coveragePercent")
    covered_entity_types: List[str] = Field(default_factory=list, alias="coveredEntityTypes")
    uncovered_entity_types: List[str] = Field(default_factory=list, alias="uncoveredEntityTypes")
    extra_entity_types: List[str] = Field(default_factory=list, alias="extraEntityTypes")
    covered_relationship_types: List[str] = Field(default_factory=list, alias="coveredRelationshipTypes")
    uncovered_relationship_types: List[str] = Field(default_factory=list, alias="uncoveredRelationshipTypes")

    class Config:
        populate_by_name = True


class OntologyResolutionRelGap(BaseModel):
    """A relationship type missing classification flags."""
    id: str
    name: str
    is_containment: Optional[bool] = Field(None, alias="isContainment")
    is_lineage: Optional[bool] = Field(None, alias="isLineage")

    class Config:
        populate_by_name = True


class OntologyResolutionHierarchyGap(BaseModel):
    """An entity type with an incomplete hierarchy field. Advisory."""
    entity_type: str = Field(alias="entityType")
    missing_field: str = Field(alias="missingField")

    class Config:
        populate_by_name = True


class OntologyResolutionResponse(BaseModel):
    """Per-data-source ontology resolution gate report.

    Drives the AssetOnboardingWizard SchemaReviewStep and is enforced
    by AggregationService.trigger before any aggregation job is created.
    """
    resolved: bool
    ontology_id: Optional[str] = Field(None, alias="ontologyId")
    ontology_version: Optional[int] = Field(None, alias="ontologyVersion")
    ontology_is_published: bool = Field(False, alias="ontologyIsPublished")
    missing_entity_types: List[str] = Field(default_factory=list, alias="missingEntityTypes")
    missing_edge_types: List[str] = Field(default_factory=list, alias="missingEdgeTypes")
    unclassified_relationships: List[OntologyResolutionRelGap] = Field(
        default_factory=list, alias="unclassifiedRelationships"
    )
    has_lineage: bool = Field(False, alias="hasLineage")
    has_containment: bool = Field(False, alias="hasContainment")
    hierarchy_warnings: List[OntologyResolutionHierarchyGap] = Field(
        default_factory=list, alias="hierarchyWarnings"
    )
    advisory_warnings: List[str] = Field(default_factory=list, alias="advisoryWarnings")
    blocking_reasons: List[str] = Field(default_factory=list, alias="blockingReasons")
    # Share of introspected types covered by the ontology; None without introspection data.
    coverage_percent: Optional[float] = Field(None, alias="coveragePercent")
    fingerprint: Optional[str] = None

    class Config:
        populate_by_name = True


class TypeCaseDrift(BaseModel):
    """One physical spelling that drifts from its declared spelling by case only."""
    id: str          # the physical spelling observed in the graph
    declared: str    # the declared spelling it should match
    count: int = 0

    class Config:
        populate_by_name = True


class OntologyMatchResult(BaseModel):
    ontology_id: str = Field(alias="ontologyId")
    ontology_name: str = Field(alias="ontologyName")
    version: int
    jaccard_score: float = Field(alias="jaccardScore")
    covered_entity_types: List[str] = Field(default_factory=list, alias="coveredEntityTypes")
    uncovered_entity_types: List[str] = Field(default_factory=list, alias="uncoveredEntityTypes")
    covered_relationship_types: List[str] = Field(default_factory=list, alias="coveredRelationshipTypes")
    uncovered_relationship_types: List[str] = Field(default_factory=list, alias="uncoveredRelationshipTypes")
    total_entity_types: int = Field(0, alias="totalEntityTypes")
    total_relationship_types: int = Field(0, alias="totalRelationshipTypes")
    # Relationship types the graph USES that this ontology declares but leaves UNCLASSIFIED
    # (neither containment nor lineage — i.e. stuck in "Other"). The name-overlap jaccardScore
    # ignores classification, so a 100% match can still be non-functional for aggregation; this
    # qualifies it so the UI can warn "N edges uncategorized" instead of implying a working setup.
    uncategorized_relationship_types: List[str] = Field(
        default_factory=list, alias="uncategorizedRelationshipTypes"
    )
    # Edge types the graph uses that match a declared type case-INSENSITIVELY but not exactly
    # (physical `To` vs declared `TO`). They resolve via the alias map but do NOT hit FalkorDB's
    # per-label index, so a "100% name match" can still be case-drifted. Same signal Health's
    # adoption view shows (backend.app.ontology.adoption case_drift) — surfaced here so onboarding
    # sees it before assigning.
    case_drift_relationship_types: List[TypeCaseDrift] = Field(
        default_factory=list, alias="caseDriftRelationshipTypes"
    )

    class Config:
        populate_by_name = True


class MergedTypeVariant(BaseModel):
    spelling: str
    count: int = 0


class OntologySuggestResponse(BaseModel):
    #: The draft layer made from the graph's types; None where nothing is drafted (the
    #: Playground's scoring of the layers on offer).
    suggested: Optional[OntologyCreateRequest] = None
    matching_ontologies: List[OntologyMatchResult] = Field(default_factory=list, alias="matchingOntologies")
    # Canonical suggested type id → the source spellings merged into it (Task E §1c).
    # Present only for types the source spelled >1 way; the suggest-review UI shows these
    # inline with a "split" affordance so a same-source multi-variant is a visible decision.
    merged_variants: Dict[str, List[MergedTypeVariant]] = Field(
        default_factory=dict, alias="mergedVariants")

    class Config:
        populate_by_name = True


# ============================================
# Data Source Models (workspace data sources)
# ============================================

class DataSourceCreateRequest(BaseModel):
    provider_id: Optional[str] = Field(None, alias="providerId")
    catalog_item_id: Optional[str] = Field(None, alias="catalogItemId")
    graph_name: Optional[str] = Field(None, alias="graphName")
    ontology_id: Optional[str] = Field(None, alias="ontologyId")
    label: Optional[str] = None
    access_level: Optional[str] = Field(None, alias="accessLevel")  # read | write | admin
    extra_config: Optional[dict] = Field(None, alias="extraConfig")  # per-data-source config (schema mapping, etc.)
    # Node-identity property — the URN-equivalent for this physical graph.
    # None → "urn" (default). Set to e.g. "id" for onboarded graphs that key
    # nodes by a differently-named property.
    identity_property: Optional[str] = Field(None, alias="identityProperty")
    # Node display-name property. None → "name" (default). Set when the graph
    # stores its human name under a differently-named property (e.g. "title").
    name_property: Optional[str] = Field(None, alias="nameProperty")

    class Config:
        populate_by_name = True

    @model_validator(mode="after")
    def _validate_extra_config_cfg(self) -> "DataSourceCreateRequest":
        # A data source's extra_config merges with (and can override) its
        # provider's — see ProviderManager._merge_extra_config — and rides the
        # same unencrypted column echoed back by DataSourceResponse. It must be
        # held to the same gate as a provider's extra_config, or this endpoint
        # is a side door around Provider's secret/cluster-mode validation.
        _validate_falkordb_connection(self.extra_config)
        _validate_cache_connection(self.extra_config)
        return self


class DataSourceUpdateRequest(BaseModel):
    provider_id: Optional[str] = Field(None, alias="providerId")
    graph_name: Optional[str] = Field(None, alias="graphName")
    ontology_id: Optional[str] = Field(None, alias="ontologyId")
    label: Optional[str] = None
    is_active: Optional[bool] = Field(None, alias="isActive")
    projection_mode: Optional[str] = Field(None, alias="projectionMode")  # None | "in_source" | "dedicated"
    dedicated_graph_name: Optional[str] = Field(None, alias="dedicatedGraphName")  # graph name when dedicated
    is_restricted: Optional[bool] = Field(None, alias="isRestricted")
    extra_config: Optional[dict] = Field(None, alias="extraConfig")  # per-data-source config (schema mapping, etc.)
    # Node-identity property — the URN-equivalent for this physical graph.
    # None → field untouched on update (partial-update semantics); an explicit
    # value (incl. "urn") overwrites it. Editable across the data source's whole
    # lifecycle; the next aggregation run freezes and uses the current value.
    identity_property: Optional[str] = Field(None, alias="identityProperty")
    # Node display-name property. None → field untouched on update; "" resets to
    # the default "name".
    name_property: Optional[str] = Field(None, alias="nameProperty")

    class Config:
        populate_by_name = True

    @model_validator(mode="after")
    def _validate_extra_config_cfg(self) -> "DataSourceUpdateRequest":
        _validate_falkordb_connection(self.extra_config)
        _validate_cache_connection(self.extra_config)
        return self


class DataSourceVersioning(BaseModel):
    """Version control on a data source, as the data-source list reports it when asked
    (``include=versioning``)."""
    #: A live versioned graph backs the source in this workspace, and turning version control
    #: on has finished. False for an external graph (mastered elsewhere, so it has no history
    #: here) and while version control is still being turned on.
    enabled: bool
    graph_id: Optional[str] = Field(None, alias="graphId")
    kind: Optional[str] = None  # manual | authoritative | hybrid | blank
    #: The head of ``main`` — the newest published revision. A change watermark: the commit log
    #: has something new only when it moved.
    main_head_commit_seq: Optional[int] = Field(None, alias="mainHeadCommitSeq")
    main_head_commit_id: Optional[str] = Field(None, alias="mainHeadCommitId")
    main_head_committed_at: Optional[str] = Field(None, alias="mainHeadCommittedAt")

    class Config:
        populate_by_name = True


class DataSourceForkOf(BaseModel):
    """What a fork's data source was forked from: its parent data source and graph."""
    data_source_id: str = Field(alias="dataSourceId")
    graph_id: Optional[str] = Field(None, alias="graphId")

    class Config:
        populate_by_name = True


class DataSourceResponse(BaseModel):
    id: str
    workspace_id: str = Field(alias="workspaceId")
    provider_id: Optional[str] = Field(None, alias="providerId")
    catalog_item_id: Optional[str] = Field(None, alias="catalogItemId")
    graph_name: Optional[str] = Field(None, alias="graphName")
    ontology_id: Optional[str] = Field(None, alias="ontologyId")
    label: Optional[str] = None
    is_primary: bool = Field(alias="isPrimary")
    is_active: bool = Field(alias="isActive")
    projection_mode: Optional[str] = Field(None, alias="projectionMode")
    dedicated_graph_name: Optional[str] = Field(None, alias="dedicatedGraphName")
    #: Views over a restricted source always need the publish permission,
    #: even where the workspace lets members publish freely.
    is_restricted: bool = Field(False, alias="isRestricted")
    access_level: Optional[str] = Field(None, alias="accessLevel")  # read | write | admin
    extra_config: Optional[dict] = Field(None, alias="extraConfig")
    # Node-identity property (URN-equivalent), RESOLVED across all four scopes
    # (this source → its provider → its workspace → the platform default).
    # Always populated on the way out, so a client never special-cases NULL and
    # every badge shows what is actually in force rather than only what this row
    # happens to store.
    identity_property: str = Field("urn", alias="identityProperty")
    # Node display-name property; resolved the same way.
    name_property: str = Field("name", alias="nameProperty")
    # WHICH level each resolved value came from: "data_source" | "provider" |
    # "workspace" | "global" | "default". This is what lets the UI say
    # "inherited from provider" instead of presenting an inherited value as if
    # this source had chosen it — and what tells the editor whether clearing the
    # field would change anything.
    identity_property_source: str = Field("default", alias="identityPropertySource")
    name_property_source: str = Field("default", alias="namePropertySource")
    # Provenance: "managed" = in-app writable graph (blank/versioned models),
    # "federated" = external system of record. None on legacy rows — clients
    # derive from shape (no catalog item → managed), mirroring the ORM comment.
    source_mode: Optional[str] = Field(None, alias="sourceMode")  # "managed" | "federated"
    write_back_enabled: bool = Field(False, alias="writeBackEnabled")
    #: A fork's data source: what it was forked from. Null on every other data source.
    fork_of: Optional[DataSourceForkOf] = Field(None, alias="forkOf")
    #: Version control — set by the data-source list when asked (``include=versioning``), null
    #: wherever it wasn't asked for. Null says nothing about whether the source is versioned.
    versioning: Optional[DataSourceVersioning] = None
    # Aggregation state
    aggregation_status: str = Field("none", alias="aggregationStatus")
    last_aggregated_at: Optional[str] = Field(None, alias="lastAggregatedAt")
    aggregation_edge_count: int = Field(0, alias="aggregationEdgeCount")
    aggregation_schedule: Optional[str] = Field(None, alias="aggregationSchedule")
    #: Its details (``data_source_repo.metadata_fields``). ``catalog_description`` is the catalog
    #: item's, when the read loaded it — shown when the source has no description of its own.
    description: Optional[str] = None
    catalog_description: Optional[str] = Field(None, alias="catalogDescription")
    tags: List[str] = Field(default_factory=list)
    classification: Optional[str] = None   # public | internal | confidential | restricted
    trust_status: Optional[str] = Field(None, alias="trustStatus")   # certified | in_review | deprecated
    #: Who made it — in the Playground, the person whose experiment it is.
    created_by: Optional[str] = Field(None, alias="createdBy")
    created_at: str = Field(alias="createdAt")
    updated_at: str = Field(alias="updatedAt")

    class Config:
        populate_by_name = True


# ============================================
# Workspace Models (workspace-centric)
# ============================================

class WorkspaceCreateRequest(BaseModel):
    name: str
    description: Optional[str] = None
    data_sources: List[DataSourceCreateRequest] = Field(alias="dataSources")

    class Config:
        populate_by_name = True


class WorkspaceUpdateRequest(BaseModel):
    name: Optional[str] = None
    description: Optional[str] = None
    is_active: Optional[bool] = Field(None, alias="isActive")
    # 'request' (members ask, a publisher answers) | 'open' (anyone who
    # can change a view's visibility may publish it directly).
    publish_policy: Optional[str] = Field(None, alias="publishPolicy")
    # Node-identity mapping DEFAULTS for the sources in this workspace.
    # None = untouched by this request; "" clears back to unset (fall through
    # to the platform default). See ``backend.app.services.node_identity``.
    identity_property: Optional[str] = Field(None, alias="identityProperty")
    name_property: Optional[str] = Field(None, alias="nameProperty")
    # The layout template new views here start from: a built-in, an
    # organization template or this workspace's own. None = untouched; "" clears.
    default_layout_template_id: Optional[str] = Field(None, alias="defaultLayoutTemplateId")
    # Joining: listed in Find a workspace; who decides membership ('app' —
    # approvers here, 'idp' — the identity provider's groups); and a note for
    # people asking. None = untouched; "" clears the note.
    directory_listed: Optional[bool] = Field(None, alias="directoryListed")
    access_mode: Optional[Literal["app", "idp"]] = Field(None, alias="accessMode")
    access_note: Optional[str] = Field(None, alias="accessNote", max_length=500)
    # How it takes requests: 'approval', 'open' (anyone joins as a Viewer at
    # once — app-decided workspaces only) or 'closed'. None = untouched.
    request_policy: Optional[Literal["approval", "open", "closed"]] = Field(None, alias="requestPolicy")

    class Config:
        populate_by_name = True


class WorkspaceResponse(BaseModel):
    id: str
    name: str
    description: Optional[str] = None
    data_sources: List[DataSourceResponse] = Field(default_factory=list, alias="dataSources")
    is_default: bool = Field(alias="isDefault")
    is_active: bool = Field(alias="isActive")
    created_at: str = Field(alias="createdAt")
    updated_at: str = Field(alias="updatedAt")
    #: People and groups with access. The cards could not show "who works here"
    #: without it, and asking per-workspace would be one request per card.
    member_count: int = Field(0, alias="memberCount")
    #: Live views built on this workspace that the caller can open — set by the
    #: full list only; None where it was not counted.
    view_count: Optional[int] = Field(None, alias="viewCount")
    #: Who may publish a view platform-wide here — 'request' | 'open'.
    publish_policy: str = Field("open", alias="publishPolicy")
    #: The workspace's OWN node-identity defaults. None = it sets none; sources
    #: under it may still resolve one from their provider or the platform.
    identity_property: Optional[str] = Field(None, alias="identityProperty")
    name_property: Optional[str] = Field(None, alias="nameProperty")
    #: The layout template a new view here starts from, if any.
    default_layout_template_id: Optional[str] = Field(None, alias="defaultLayoutTemplateId")
    #: Joining: listed in Find a workspace, who decides membership, and the
    #: note shown to people asking.
    directory_listed: bool = Field(True, alias="directoryListed")
    access_mode: str = Field("app", alias="accessMode")
    access_note: Optional[str] = Field(None, alias="accessNote")
    request_policy: str = Field("approval", alias="requestPolicy")
    #: 'standard', or 'playground' — the shared sandbox (see playground_policy).
    kind: str = Field("standard", alias="kind")

    class Config:
        populate_by_name = True

    @property
    def primary_data_source(self) -> Optional[DataSourceResponse]:
        """Return the primary data source, or first if none marked primary."""
        return next(
            (ds for ds in self.data_sources if ds.is_primary),
            self.data_sources[0] if self.data_sources else None,
        )

    @property
    def provider_id(self) -> Optional[str]:
        """Convenience: provider_id from primary data source (backward compat)."""
        ds = self.primary_data_source
        return ds.provider_id if ds else None

    @property
    def graph_name(self) -> Optional[str]:
        """Convenience: graph_name from primary data source (backward compat)."""
        ds = self.primary_data_source
        return ds.graph_name if ds else None

    @property
    def ontology_id(self) -> Optional[str]:
        """Convenience: ontology_id from primary data source."""
        ds = self.primary_data_source
        return ds.ontology_id if ds else None


# ============================================
# Workspace summary — the estate's numbers, defined once
# ============================================

class WorkspaceSourceSummary(BaseModel):
    """One data source's share of a workspace row."""
    nodes: int = 0
    edges: int = 0
    #: Its statistics are still being computed: counted as a source, not in the sums.
    pending: bool = False
    #: Live views the caller can read that name this source.
    views: int = 0


class WorkspaceSummaryRow(BaseModel):
    id: str
    name: str
    is_default: bool = Field(False, alias="isDefault")
    data_sources: int = Field(0, alias="dataSources")
    active_data_sources: int = Field(0, alias="activeDataSources")
    pending_data_sources: int = Field(0, alias="pendingDataSources")
    nodes: int = 0
    edges: int = 0
    entity_types: List[str] = Field(default_factory=list, alias="entityTypes")
    views: int = 0
    sources: Dict[str, WorkspaceSourceSummary] = Field(default_factory=dict)

    class Config:
        populate_by_name = True


class WorkspaceSummaryTotals(BaseModel):
    workspaces: int = 0
    data_sources: int = Field(0, alias="dataSources")
    active_data_sources: int = Field(0, alias="activeDataSources")
    pending_data_sources: int = Field(0, alias="pendingDataSources")
    #: Each physical graph counted once, however many workspaces mount it.
    nodes: int = 0
    edges: int = 0
    entity_types: List[str] = Field(default_factory=list, alias="entityTypes")
    #: Live views the caller can read — the Explorer's total.
    views: int = 0
    #: Graphs mounted in more than one of the caller's workspaces.
    shared_graphs: int = Field(0, alias="sharedGraphs")

    class Config:
        populate_by_name = True


class WorkspaceSummaryResponse(BaseModel):
    #: 'all' when the caller sees every workspace, 'granted' when only their own.
    coverage: Literal["all", "granted"]
    totals: WorkspaceSummaryTotals
    workspaces: List[WorkspaceSummaryRow] = Field(default_factory=list)


class WorkspaceSummaryTrendResponse(BaseModel):
    """The summary's totals day by day, oldest first — each list one value per
    entry of ``days`` (UTC dates, today last)."""
    days: List[str] = Field(default_factory=list)
    workspaces: List[int] = Field(default_factory=list)
    data_sources: List[int] = Field(default_factory=list, alias="dataSources")
    views: List[int] = Field(default_factory=list)
    #: None for a day before anything was measured — not zero.
    nodes: List[Optional[int]] = Field(default_factory=list)
    edges: List[Optional[int]] = Field(default_factory=list)


# ============================================
# View Models (visual rendering of context models)
# ============================================

class ViewCreateRequest(BaseModel):
    name: str
    description: Optional[str] = None
    context_model_id: Optional[str] = Field(None, alias="contextModelId")
    #: The version of that template whose layers were applied (current when absent).
    context_model_version: Optional[int] = Field(None, alias="contextModelVersion")
    workspace_id: str = Field(alias="workspaceId")
    data_source_id: Optional[str] = Field(None, alias="dataSourceId")
    view_type: str = Field("graph", alias="viewType")
    config: Dict[str, Any] = Field(default_factory=dict)
    visibility: str = "private"
    tags: Optional[List[str]] = None
    is_pinned: bool = Field(False, alias="isPinned")

    class Config:
        populate_by_name = True


class ViewTemplateVersionRequest(BaseModel):
    """``PUT /views/{id}/template-version``: the version of the view's layout
    template its layers now match."""
    version: int = Field(ge=1)


class ViewUpdateRequest(BaseModel):
    name: Optional[str] = None
    description: Optional[str] = None
    context_model_id: Optional[str] = Field(None, alias="contextModelId")
    context_model_version: Optional[int] = Field(None, alias="contextModelVersion")
    view_type: Optional[str] = Field(None, alias="viewType")
    config: Optional[Dict[str, Any]] = None
    visibility: Optional[str] = None
    tags: Optional[List[str]] = None
    is_pinned: Optional[bool] = Field(None, alias="isPinned")
    #: Whether the view is meant to show everything in its source ('complete': new top-level
    #: entities are offered as they arrive) or only what it was made to show ('specialised'),
    #: stored as ``config.coverage``. Sent on its own, so a caller never sends the whole config
    #: to change it. Absent from a view's config, the view is specialised.
    coverage: Optional[str] = Field(None, alias="coverage")

    class Config:
        populate_by_name = True

    @model_validator(mode="after")
    def _validate_coverage(self) -> "ViewUpdateRequest":
        if self.coverage is not None and self.coverage not in ("complete", "specialised"):
            raise ValueError("coverage must be 'complete' or 'specialised'")
        return self


class ViewCheckpointRequest(BaseModel):
    """Ask a layout write to record the resulting design as a version.

    The wizard sends this on the LAST write of a save, so one save is one version and the
    version holds exactly what was saved. Only the sources a client legitimately causes are
    accepted — the wizard's create and save, and applying a layout template's update;
    import, restore and the rest are recorded by the server itself.
    """
    source: str
    message: Optional[str] = Field(None, max_length=500)

    @model_validator(mode="after")
    def _validate_source(self) -> "ViewCheckpointRequest":
        if self.source not in ("create", "wizard", "template"):
            raise ValueError("checkpoint.source must be 'create', 'wizard' or 'template'")
        return self


class ViewLayoutUpdateRequest(BaseModel):
    """Body for ``PUT /views/{id}/layout`` — a layout-only update (layer
    definitions + the flattened urn->assignment map), decoupled from the
    rest of the view's config (name/description/content/filters/...). See
    ``backend.app.services.layout_config.parse_reference_layout`` for the
    canonical shape ``reference_layout`` must match.
    """
    reference_layout: Dict[str, Any] = Field(alias="referenceLayout")
    entity_scope: Optional[str] = Field(None, alias="entityScope")
    # Accepted from older clients and ignored: a view's display rules are
    # written through its library (PUT /views/{id}/library/rules/{ruleId}).
    display_rules: Optional[List[Dict[str, Any]]] = Field(None, alias="displayRules")
    # Record the saved design as a version. Ignored on a draft (``?branchId``) write: a draft
    # is not the view yet, and its design is versioned when the draft is promoted.
    checkpoint: Optional[ViewCheckpointRequest] = None

    class Config:
        populate_by_name = True

    @model_validator(mode="after")
    def _validate_reference_layout_shape(self) -> "ViewLayoutUpdateRequest":
        if not isinstance(self.reference_layout.get("layers"), list):
            raise ValueError("referenceLayout.layers must be a list")
        if not isinstance(self.reference_layout.get("assignments"), dict):
            raise ValueError("referenceLayout.assignments must be a dict")
        return self

    @model_validator(mode="after")
    def _validate_entity_scope(self) -> "ViewLayoutUpdateRequest":
        if self.entity_scope is not None and self.entity_scope not in ("all", "curated"):
            raise ValueError("entityScope must be 'all' or 'curated'")
        return self


#: Entities a Graph view's arrangement may name in each list (open, shown more of, moved by hand).
ARRANGEMENT_MAX_IDS = 5000
#: A saved arrangement, serialized, at most.
ARRANGEMENT_MAX_BYTES = 256 * 1024


class ArrangementPin(BaseModel):
    """Where a card moved by hand sits, relative to what holds it."""
    x: float
    y: float

    @model_validator(mode="after")
    def _finite(self) -> "ArrangementPin":
        if not (math.isfinite(self.x) and math.isfinite(self.y)):
            raise ValueError("a pin's position must be finite")
        return self


class ArrangementViewport(BaseModel):
    x: float
    y: float
    zoom: float

    @model_validator(mode="after")
    def _in_range(self) -> "ArrangementViewport":
        if not (math.isfinite(self.x) and math.isfinite(self.y)):
            raise ValueError("the viewport must be finite")
        if not 0.01 <= self.zoom <= 4:
            raise ValueError("the viewport's zoom must be between 0.01 and 4")
        return self


class GraphArrangement(BaseModel):
    """A Graph view's arrangement on the new Graph canvas (``graphExplorerEnabled``): how its
    containment is drawn, what is open, where the reader is drilled into, how many of each
    container's children show, and the cards moved by hand. A view's default is stored at
    ``config.layout.graphArrangement`` (``PUT /views/{id}/arrangement``); each reader's own is
    kept in their browser, in this same shape."""
    v: Literal[1] = 1
    # Islands ("nested"), Tree or Flow; directions and pins belong to the first two.
    arrangement: Literal["nested", "tree", "flow"] = "nested"
    directions: Dict[Literal["nested", "tree"], Literal["LR", "TB"]] = Field(default_factory=dict)
    expanded: List[str] = Field(default_factory=list, max_length=ARRANGEMENT_MAX_IDS)
    scope: List[str] = Field(default_factory=list, max_length=64)
    windows: Dict[str, int] = Field(default_factory=dict)
    pins: Dict[Literal["nested", "tree"], Dict[str, ArrangementPin]] = Field(default_factory=dict)
    viewport: Optional[ArrangementViewport] = None
    saved_at: Optional[str] = Field(None, alias="savedAt", max_length=64)

    model_config = {"populate_by_name": True, "extra": "forbid"}

    @model_validator(mode="after")
    def _bounded(self) -> "GraphArrangement":
        if len(self.windows) > ARRANGEMENT_MAX_IDS:
            raise ValueError(f"an arrangement shows more of at most {ARRANGEMENT_MAX_IDS} containers")
        if any(n < 1 or n > 10_000 for n in self.windows.values()):
            raise ValueError("a container shows between 1 and 10,000 of its children")
        if any(len(p) > ARRANGEMENT_MAX_IDS for p in self.pins.values()):
            raise ValueError(f"an arrangement holds at most {ARRANGEMENT_MAX_IDS} cards moved by hand")
        ids = [*self.expanded, *self.scope, *self.windows, *(k for p in self.pins.values() for k in p)]
        if any(not i or len(i) > 2048 for i in ids):
            raise ValueError("an entity id in an arrangement must be 1 to 2,048 characters")
        if len(json.dumps(self.model_dump(mode="json", by_alias=True))) > ARRANGEMENT_MAX_BYTES:
            raise ValueError(f"an arrangement is at most {ARRANGEMENT_MAX_BYTES // 1024} KB")
        return self


class ViewArrangementUpdateRequest(BaseModel):
    """Body for ``PUT /views/{id}/arrangement``: the view's default arrangement on the new
    Graph canvas, or ``null`` to clear it."""
    arrangement: Optional[GraphArrangement]


class ViewAudience(BaseModel):
    """How far this view currently reaches, in people.

    'Workspace' is an abstraction until it has a number attached, and
    the sharer cannot count it client-side: the workspace list their
    browser holds is scoped to their own memberships.
    """
    workspace_member_count: int = Field(0, alias="workspaceMemberCount")
    explicit_grant_count: int = Field(0, alias="explicitGrantCount")
    #: Active accounts on the whole deployment — what "anyone signed in"
    #: comes to. Without it the enterprise tier is the only choice whose
    #: audience is a phrase rather than a number.
    platform_user_count: int = Field(0, alias="platformUserCount")

    class Config:
        populate_by_name = True


class ViewPublishRequest(BaseModel):
    """A pending ask to publish this view platform-wide."""
    requested_by: str = Field(alias="requestedBy")
    requested_by_name: Optional[str] = Field(None, alias="requestedByName")
    requested_at: str = Field(alias="requestedAt")
    note: Optional[str] = None

    class Config:
        populate_by_name = True


class ViewHealthInfo(BaseModel):
    """Whether a view's scope is still intact — computed SERVER-side.

    This used to be derived in the browser by looking the view's
    workspace and data source up in the workspace store, which only
    lists workspaces the caller is bound to. Any view outside those (a
    shared or enterprise view, or anything an admin can see) failed the
    lookup and rendered as "Source deleted". The server is the only
    party that can tell "you're not a member" apart from "it's gone",
    so it answers, and every surface renders the same verdict — which
    also keeps the badge and the ``attentionOnly`` list filter using
    one definition of broken.
    """
    # 'healthy' | 'warning' | 'broken' | 'stale'
    status: str
    reason: Optional[str] = None


class ViewAccessInfo(BaseModel):
    """The caller's capabilities on ONE view, computed server-side.

    Returned only by the single-view read (never in list payloads — no
    per-row grant math). The frontend drives its entire edit/share/
    read-only UI off this envelope instead of re-deriving rules from
    permission claims, so the two sides can't drift.

    ``data_access`` describes what the DATA plane will accept for this
    caller: ``full`` (holds ``workspace:datasource:manage``) or
    ``readonly`` (view-capability reach — expand/trace/search work,
    mutations don't). An ``editor`` grantee edits the view's config yet
    stays ``readonly`` on graph data.
    """
    can_edit: bool = Field(alias="canEdit")
    can_manage_grants: bool = Field(alias="canManageGrants")
    can_change_visibility: bool = Field(alias="canChangeVisibility")
    can_publish: bool = Field(alias="canPublish")
    # Cannot publish, but may ASK someone who can. This is what turns a
    # greyed-out Enterprise option into a route instead of a wall.
    can_request_publish: bool = Field(False, alias="canRequestPublish")
    # May approve/deny a pending publish request on this view.
    can_answer_publish_request: bool = Field(False, alias="canAnswerPublishRequest")
    # WHY publishing is unavailable: 'platform' (the deployment's ceiling),
    # 'workspace' (its policy), 'source' (the data source is restricted),
    # or null. The same disabled tile means three different things, and
    # "your organisation doesn't allow this" is not the sentence
    # "a workspace admin has to approve this" — the UI needs to tell them
    # apart or the only way to find out is to go and ask someone.
    publish_blocked_by: Optional[str] = Field(None, alias="publishBlockedBy")
    # The enterprise tier exists on this deployment at all. False HIDES
    # the option rather than disabling it: a choice nobody here can ever
    # make is noise, not information.
    enterprise_available: bool = Field(True, alias="enterpriseAvailable")
    # May run their own read-only queries on the view's data source — as a
    # reader of the workspace's sources, or through a share that opts in.
    can_query_data_source: bool = Field(False, alias="canQueryDataSource")
    # May tick "can query its data source" on a share of this view.
    can_grant_source_query: bool = Field(False, alias="canGrantSourceQuery")
    # The engine those queries run on — 'falkordb' | 'neo4j' — when the
    # caller may run them and the source takes them; null otherwise.
    native_query_engine: Optional[str] = Field(None, alias="nativeQueryEngine")
    # 'owner' | 'admin' | 'grant' | 'workspace' | 'enterprise'
    access_via: str = Field(alias="accessVia")
    # 'full' | 'readonly'
    data_access: str = Field(alias="dataAccess")

    class Config:
        populate_by_name = True


class ViewResponse(BaseModel):
    id: str
    name: str
    description: Optional[str] = None
    context_model_id: Optional[str] = Field(None, alias="contextModelId")
    context_model_name: Optional[str] = Field(None, alias="contextModelName")
    #: The template version this view's layers last matched.
    context_model_version: Optional[int] = Field(None, alias="contextModelVersion")
    workspace_id: str = Field(alias="workspaceId")
    workspace_name: Optional[str] = Field(None, alias="workspaceName")
    data_source_id: Optional[str] = Field(None, alias="dataSourceId")
    data_source_name: Optional[str] = Field(None, alias="dataSourceName")
    #: The data source's trust, for "Built on" badges: null when it has none, or is deleted.
    data_source_classification: Optional[str] = Field(None, alias="dataSourceClassification")
    data_source_trust_status: Optional[str] = Field(None, alias="dataSourceTrustStatus")
    view_type: str = Field(alias="viewType")
    # Layout algorithm (reference | hierarchical | force | …). Projected from
    # config.layoutType so metadata-only consumers (e.g. the ViewWizard's
    # scope resolver) can branch on it without parsing the full config.
    layout_type: Optional[str] = Field(None, alias="layoutType")
    config: Dict[str, Any] = Field(default_factory=dict)
    visibility: str = "private"
    created_by: Optional[str] = Field(None, alias="createdBy")
    # Human-readable display for the creator, resolved server-side so
    # every UI surface can show "Alex Smith" rather than "usr_abc123".
    # Nullable for legacy rows where the user record has since been
    # deleted — callers fall back to ``created_by`` in that case.
    created_by_name: Optional[str] = Field(None, alias="createdByName")
    created_by_email: Optional[str] = Field(None, alias="createdByEmail")
    # Who last edited the view. NULL until the first edit after the
    # updated_by migration; names NULL whenever the user can't be resolved
    # (deleted record / anonymous), resolved server-side like created_by.
    updated_by: Optional[str] = Field(None, alias="updatedBy")
    updated_by_name: Optional[str] = Field(None, alias="updatedByName")
    updated_by_email: Optional[str] = Field(None, alias="updatedByEmail")
    # When/who last changed the view's UNDERLYING DATA (a publish / PR merge /
    # revert on its data source) — separate from updated_* (settings edits) so
    # both stories stay truthful. NULL until the first post-migration publish;
    # the name resolves in the same batched user lookup as created_by.
    data_updated_at: Optional[str] = Field(None, alias="dataUpdatedAt")
    data_updated_by: Optional[str] = Field(None, alias="dataUpdatedBy")
    data_updated_by_name: Optional[str] = Field(None, alias="dataUpdatedByName")
    data_updated_by_email: Optional[str] = Field(None, alias="dataUpdatedByEmail")
    # Each of those people's chosen avatar illustration (UserORM.avatar_id), from
    # the same lookup as their name, so the contributor trail can show it; None
    # when they picked none or cannot be resolved.
    created_by_avatar_id: Optional[str] = Field(None, alias="createdByAvatarId")
    updated_by_avatar_id: Optional[str] = Field(None, alias="updatedByAvatarId")
    data_updated_by_avatar_id: Optional[str] = Field(None, alias="dataUpdatedByAvatarId")
    tags: Optional[List[str]] = None
    is_pinned: bool = Field(False, alias="isPinned")
    favourite_count: int = Field(0, alias="favouriteCount")
    is_favourited: bool = Field(False, alias="isFavourited")
    created_at: str = Field(alias="createdAt")
    updated_at: str = Field(alias="updatedAt")
    deleted_at: Optional[str] = Field(None, alias="deletedAt")
    # Ontology digest captured at view save time. When the wizard opens a
    # view for edit, it compares this against the currently-resolved ontology
    # digest; a mismatch surfaces a non-blocking drift banner so the user
    # knows some entity classifications may have changed since creation.
    # NULL on legacy rows → wizard treats as "drift check unavailable".
    ontology_digest: Optional[str] = Field(None, alias="ontologyDigest")
    # Provider backing the view's (resolved) data source. Populated by
    # the single-view read so the canvas can boot without the
    # membership-gated workspace list; None in list payloads.
    provider_id: Optional[str] = Field(None, alias="providerId")
    # Caller-specific capability envelope — single-view read only.
    access: Optional[ViewAccessInfo] = None
    # Scope integrity (workspace/data-source still present and active).
    health: Optional[ViewHealthInfo] = None
    # Set while a publication request is awaiting an answer.
    publish_request: Optional[ViewPublishRequest] = Field(None, alias="publishRequest")
    # Reach, in people — single-view read only.
    audience: Optional[ViewAudience] = None
    # The identity this view carries between environments (see ViewORM.portable_id).
    portable_id: Optional[str] = Field(None, alias="portableId")
    # Set while the view exists only in a draft, waiting to go live (see ViewORM.draft_branch_id).
    draft_branch_id: Optional[str] = Field(None, alias="draftBranchId")
    # Whether the data it reads (its own source, else its workspace's default) is
    # versioned on this platform or mastered elsewhere. Set by the view reads
    # (backend.app.services.view_source_kinds); None = unknown, or no source at all.
    source_kind: Optional[Literal["versioned", "external"]] = Field(None, alias="sourceKind")

    class Config:
        populate_by_name = True


class ViewListResponse(BaseModel):
    """Paginated view listing envelope.

    Returned by GET /api/v1/views/ so callers get an authoritative
    ``total`` count and a pre-computed ``has_more`` flag instead of
    guessing from ``len(items) >= limit``. ``next_offset`` is the
    offset to pass for the next page, or None when ``has_more`` is
    False.

    ``popular`` is populated only when the caller passes
    ``?include=popular`` so the Explorer can grab its list + trending
    strip in one round-trip. Absent (None) otherwise.
    """
    items: List[ViewResponse]
    total: int
    has_more: bool = Field(alias="hasMore")
    next_offset: Optional[int] = Field(None, alias="nextOffset")
    popular: Optional[List[ViewResponse]] = None

    class Config:
        populate_by_name = True


class ViewFacetValue(BaseModel):
    """A single facet value with its row count."""
    value: str
    count: int


class ViewFacetCreator(BaseModel):
    """A creator facet row, enriched with display metadata."""
    user_id: str = Field(alias="userId")
    display_name: str = Field(alias="displayName")
    email: Optional[str] = None
    count: int

    class Config:
        populate_by_name = True


class ViewFacetContributor(BaseModel):
    """A person behind views, for the Explorer's contributor filter.

    ``count`` is the views they created or last edited, each counted once —
    what ``contributorIn`` matches by default. ``publishedCount`` (views whose
    data they published last) is kept apart and out of ``count``: a publish
    stamps every view of the source, read or not.
    """
    user_id: str = Field(alias="userId")
    display_name: str = Field(alias="displayName")
    email: Optional[str] = None
    avatar_id: Optional[str] = Field(None, alias="avatarId")
    count: int
    created_count: int = Field(alias="createdCount")
    edited_count: int = Field(alias="editedCount")
    published_count: int = Field(alias="publishedCount")

    class Config:
        populate_by_name = True


class ViewFacetWorkspace(BaseModel):
    """A workspace facet row; ``name`` falls back to the id when unresolvable."""
    id: str
    name: str
    count: int


class ViewFacetDataSource(BaseModel):
    """A data-source facet row. ``kind`` is None when the versioned set is
    unknown; ``name`` falls back to the id when the source has no label."""
    id: str
    name: str
    workspace_id: Optional[str] = Field(None, alias="workspaceId")
    workspace_name: Optional[str] = Field(None, alias="workspaceName")
    kind: Optional[Literal["versioned", "external"]] = None
    count: int

    class Config:
        populate_by_name = True


class ViewFacetSourceKinds(BaseModel):
    """How many views each Versioned / External choice would leave."""
    versioned: int
    external: int


class ViewCountResponse(BaseModel):
    """``GET /views/count`` — the list's ``total`` without the rows."""
    total: int


class ViewScopeCountsResponse(BaseModel):
    """``GET /views/counts`` — the live views the caller can read: in all, per
    workspace and per data source. A view with no data source is in the total and
    its workspace's count, but in no source's."""
    total: int
    by_workspace: Dict[str, int] = Field(alias="byWorkspace")
    by_data_source: Dict[str, int] = Field(alias="byDataSource")

    class Config:
        populate_by_name = True


class ViewHistogramBucket(BaseModel):
    """Views in one UTC bucket: ``t`` is ``YYYY-MM-DDTHH`` (hour) or
    ``YYYY-MM-DDTHH:M`` (ten minutes, M the first digit of the minutes)."""
    t: str
    n: int


class ViewHistogramResponse(BaseModel):
    """``GET /views/histogram`` — views created or changed per bucket of a window.

    ``after`` / ``before`` echo the window as normalised (UTC); buckets are
    sparse and ascending, and ``total`` is their sum.
    """
    field: Literal["created", "updated"]
    grain: Literal["hour", "10min"]
    after: str
    before: str
    total: int
    buckets: List[ViewHistogramBucket]


class SavedViewFilterResponse(BaseModel):
    """A person's saved Explorer filter set (``/views/saved-filters``).

    ``query`` is the Explorer's address query (no leading ``?``), as saved;
    empty means all views. ``position`` orders the person's list from 0.
    """
    id: str
    name: str
    query: str
    position: int
    created_at: str = Field(alias="createdAt")
    updated_at: str = Field(alias="updatedAt")

    class Config:
        populate_by_name = True


class SavedViewFilterCreateRequest(BaseModel):
    name: str
    query: str


class SavedViewFilterUpdateRequest(BaseModel):
    """Either or both; a field left out keeps its value."""
    name: Optional[str] = None
    query: Optional[str] = None


class SavedViewFilterOrderRequest(BaseModel):
    """Every one of the caller's saved filter ids, once each, in the new order."""
    ids: List[str]


class ViewCatalogStats(BaseModel):
    """Aggregate catalog counts surfaced in the Explorer stats bar.

    Returned by ``GET /api/v1/views/stats`` which accepts the same
    filter params as the list endpoint — so the numbers always
    describe the current query, not a stale "entire catalog" snapshot.
    """
    total: int
    recently_added: int = Field(alias="recentlyAdded")
    needs_attention: int = Field(alias="needsAttention")
    last_activity_at: Optional[str] = Field(None, alias="lastActivityAt")

    class Config:
        populate_by_name = True


class ViewFacetsResponse(BaseModel):
    """Aggregate facets across the views table.

    Used by the Explorer's filter dropdowns, from the real set of values in
    the database rather than a derived-from-current-page approximation.
    Each facet is counted under every active filter except its own, so a
    count says what choosing that option would leave (see
    ``view_repo.get_view_facets``). A facet the caller did not ask for
    (``fields``) is empty, and ``source_kinds`` None.
    """
    tags: List[ViewFacetValue]
    view_types: List[ViewFacetValue] = Field(alias="viewTypes")
    creators: List[ViewFacetCreator]
    contributors: List[ViewFacetContributor] = Field(default_factory=list)
    workspaces: List[ViewFacetWorkspace] = Field(default_factory=list)
    data_sources: List[ViewFacetDataSource] = Field(default_factory=list, alias="dataSources")
    visibilities: List[ViewFacetValue] = Field(default_factory=list)
    # None when not asked for, or while the versioned set cannot be read.
    source_kinds: Optional[ViewFacetSourceKinds] = Field(None, alias="sourceKinds")

    class Config:
        populate_by_name = True


# ─── Impact / Blast-radius models ─────────────────────────────────────────────

class ImpactedEntity(BaseModel):
    """A single entity (workspace, view, catalog item) affected by a deletion."""
    id: str
    name: str
    type: str  # e.g. "workspace", "view", "catalog_item"


class ProviderImpactResponse(BaseModel):
    """Blast-radius report when deleting a Provider."""
    catalogItems: List[ImpactedEntity] = []
    workspaces: List[ImpactedEntity] = []
    views: List[ImpactedEntity] = []
    # Versioned graphs projected into the provider (type "versioned_graph", named by key).
    versionedGraphs: List[ImpactedEntity] = []


class DraftImpact(BaseModel):
    """An unpublished draft that a delete would destroy, and the person who will lose it.

    Not an `ImpactedEntity`: that model's `type` is a KIND ("view", "workspace"), and an owner is
    not a kind. Drafts are overwhelmingly named "Untitled draft", so the name alone identifies
    nothing — the OWNER is the load-bearing field here.
    """

    id: str
    name: str
    owner: str = ""                            # resolved to a human name by the repository layer


class VersioningImpact(BaseModel):
    """What deleting a data source destroys in its VERSIONED graph — and what it does not.

    The second half matters as much as the first. A data source is usually pinned to the
    customer's own FalkorDB graph (`nexus_lineage`), and a user about to delete something is
    entitled to know, before they click, that their actual graph data is not going anywhere.
    A confirmation that only lists horrors teaches people to click through it.
    """

    versioned: bool = False
    commits: int = 0
    openDrafts: List[DraftImpact] = []         # WHO has work in flight — the forgotten casualty
    openReviews: int = 0
    forks: int = 0                             # live forks; they move with the graph
    curatedEntities: int = 0                   # entities a HUMAN edited: the irreplaceable part
    storageBytes: int = 0

    # ── the reassurance ──
    falkorGraphName: Optional[str] = None
    falkorGraphOwned: bool = False             # False -> "your graph data will NOT be touched"

    # NOTE: there is deliberately no `gracePeriodDays` here. It was, and then it was a lie: the
    # delete path is a hard DELETE with no restore, so a dialog promising a 30-day undo would have
    # been promising something the backend cannot honour. The tombstone on `graphs.deleted_at`
    # exists to hide a graph WHILE ITS PURGE RUNS, not to offer an undo window. If we ever want a
    # real one it needs the data-source row soft-deleted too — until then we say "cannot be
    # undone", and we mean it.

    class Config:
        populate_by_name = True


class DeletedDataSource(BaseModel):
    """A data source in the trash, and whether it can still be brought back."""

    id: str
    label: str
    deletedAt: Optional[str] = None
    deletedBy: str = "someone"
    daysLeft: int = 0
    restoreWindowDays: int = 30
    # A purge is queued or running: it is being dismantled and there is nothing left to restore.
    purging: bool = False
    restorable: bool = True
    # none | queued | failed | blocked (live forks read its history, so it is never purged).
    purgeState: str = "none"
    # Why a purge failed, or what blocks it.
    purgeReason: Optional[str] = None
    liveForks: int = 0

    class Config:
        populate_by_name = True


class WorkspaceDataSourceImpactResponse(BaseModel):
    """Blast-radius report when removing a Data Source from a Workspace."""
    views: List[ImpactedEntity] = []
    versioning: Optional[VersioningImpact] = None
    # How long the delete can be undone for. The dialog's whole register depends on this: a
    # reversible action does not deserve the same friction as an irreversible one.
    restoreWindowDays: int = 30


# ─── Moving a data source between workspaces ──────────────────────────────────

class DataSourceMoveRequest(BaseModel):
    """Re-home a data source into another workspace, with its views.

    ``previewToken`` is the token of the preview the caller confirmed: if
    anything it showed has changed since, the move is refused
    (``preview_stale``) rather than doing something nobody read. It is required
    whenever anyone would lose access to moved views (``preview_required``):
    the preview is where that is said."""

    target_workspace_id: str = Field(alias="targetWorkspaceId", max_length=200)
    preview_token: Optional[str] = Field(None, alias="previewToken", max_length=64)

    class Config:
        populate_by_name = True


class TransferAccept(BaseModel):
    """Accepting a transfer request: the preview the reviewer read."""
    preview_token: str = Field(alias="previewToken", max_length=64)

    class Config:
        populate_by_name = True


class TransferResolve(BaseModel):
    """Declining or cancelling a transfer request, with an optional note."""
    note: Optional[str] = Field(None, max_length=500)


class TransferWorkspaceRef(BaseModel):
    id: str
    #: None when the reader can't open that workspace: its name stays its own.
    name: Optional[str] = None


class TransferPersonRef(BaseModel):
    id: str
    name: str
    email: Optional[str] = None


class TransferIssue(BaseModel):
    """Something the mover must resolve (a blocker) or should know (a note).

    A ``transient`` blocker clears by itself — an aggregation run finishing —
    so a request may be filed while it holds, but not accepted."""
    code: str
    message: str
    severity: Literal["blocker", "warning", "info"]
    transient: bool = False
    items: List[ImpactedEntity] = []


class TransferView(BaseModel):
    id: str
    name: str
    visibility: str
    ownerId: Optional[str] = None
    ownerName: Optional[str] = None
    trashed: bool = False
    #: Has no data source of its own and reads this one as the workspace default.
    followsDefault: bool = False
    publishRequested: bool = False


class TransferViewCounts(BaseModel):
    total: int = 0                # every view that moves, trashed included
    trashed: int = 0
    followsDefault: int = 0
    private: int = 0              # live views, by visibility
    workspace: int = 0
    enterprise: int = 0
    publishRequested: int = 0


class TransferSubject(BaseModel):
    """A person or group who reads moved views today and would lose them."""
    type: Literal["user", "group"]
    id: str
    name: str
    email: Optional[str] = None
    memberCount: Optional[int] = None
    role: str                     # their role in the source workspace, in words
    views: int                    # how many moved views they'd lose
    #: Where the access came from, which says how to restore it: ``app`` (granted
    #: in the app), ``group``, or ``idp`` (an identity provider decides).
    via: Literal["app", "group", "idp"] = "app"


class TransferAccess(BaseModel):
    creators: int = 0             # people who created moved views: they keep them
    sharedWith: int = 0           # people and teams the views are shared with: they keep them
    everyone: int = 0             # views published to everyone: nothing changes
    gainsPeople: int = 0          # the destination's audience for workspace views
    gainsViews: int = 0
    adminViews: int = 0           # private views the destination's admins can now open
    requestPolicy: str = "approval"  # the destination's: how anyone losing access gets in
    loses: List[TransferSubject] = []


class TransferVersioning(BaseModel):
    commits: int = 0
    openDrafts: int = 0
    openReviews: int = 0
    forks: int = 0


class TransferPrimary(BaseModel):
    wasPrimary: bool = False      # flagged primary in the source workspace
    wasDefault: bool = False      # what views with no source of their own read there
    becomesPrimary: bool = False  # the destination has no live source, so it becomes primary
    #: The destination source flagged primary so the move can't change its default.
    pinsDestinationDefault: Optional[str] = None


class TransferIdentity(BaseModel):
    """The node-identity mapping kept on the source because the destination
    would resolve it differently (None for a property that doesn't change)."""
    identityProperty: Optional[str] = None
    nameProperty: Optional[str] = None


class TransferPreview(BaseModel):
    dataSource: ImpactedEntity
    fromWorkspace: TransferWorkspaceRef
    toWorkspace: TransferWorkspaceRef
    #: What the caller may do: move now, ask the destination's admins, or neither.
    mode: Optional[Literal["direct", "request"]] = None
    blockers: List[TransferIssue] = []
    notes: List[TransferIssue] = []
    views: List[TransferView] = []
    viewCounts: TransferViewCounts
    access: TransferAccess
    versioning: Optional[TransferVersioning] = None
    primary: TransferPrimary
    identity: Optional[TransferIdentity] = None
    #: Changes whenever anything a reviewer must re-read changes.
    token: str


class TransferDestination(BaseModel):
    id: str
    name: str
    description: Optional[str] = None
    dataSourceCount: int = 0
    mode: Optional[Literal["direct", "request"]] = None
    #: Why the source can't go there, when ``mode`` is None.
    reason: Optional[str] = None


class TransferLostAccess(BaseModel):
    """How many people and groups stopped (or, for a request, would stop) reading moved views."""
    people: int = 0
    groups: int = 0


class DataSourceTransferResponse(BaseModel):
    id: str
    kind: Literal["move", "request"]
    status: Literal["pending", "completed", "declined", "cancelled", "expired", "undone"]
    dataSource: ImpactedEntity
    fromWorkspace: TransferWorkspaceRef
    toWorkspace: TransferWorkspaceRef
    createdBy: Optional[TransferPersonRef] = None
    createdAt: str
    reason: Optional[str] = None
    expiresAt: Optional[str] = None
    resolvedBy: Optional[TransferPersonRef] = None
    resolvedAt: Optional[str] = None
    resolutionNote: Optional[str] = None
    completedAt: Optional[str] = None
    undoneBy: Optional[TransferPersonRef] = None
    undoneAt: Optional[str] = None
    viewCount: int = 0
    lostAccess: TransferLostAccess = Field(default_factory=lambda: TransferLostAccess())
    undoUntil: Optional[str] = None
    canAccept: bool = False
    canDecline: bool = False
    canCancel: bool = False
    canUndo: bool = False
    undoBlockedBy: Optional[str] = None


class TransferChanges(BaseModel):
    """What changed between a request being sent and being read."""
    viewsAdded: int = 0
    viewsRemoved: int = 0
    newPeople: int = 0


class DataSourceTransferDetail(BaseModel):
    transfer: DataSourceTransferResponse
    preview: Optional[TransferPreview] = None
    changesSinceRequest: Optional[TransferChanges] = None
    #: Once the move happened: who lost access, as it stood then.
    lost: List[TransferSubject] = []


class WorkspaceImpactResponse(BaseModel):
    """Blast-radius report for DELETING a whole workspace.

    Deleting a workspace is not a soft delete of a container — the FK from
    ``views.workspace_id`` is ON DELETE CASCADE, so every view inside it is
    HARD-deleted (it never reaches the soft-delete/restore path that the
    Explorer's own delete uses). Data sources, workspace-scoped role bindings
    and workspace-scoped custom roles go with it. The UI must be able to say all
    of that BEFORE the click, not after.
    """
    views: List[ImpactedEntity] = []
    data_sources: List[ImpactedEntity] = Field(default_factory=list, alias="dataSources")
    member_count: int = Field(0, alias="memberCount")
    custom_role_count: int = Field(0, alias="customRoleCount")
    #: Entities held by the workspace's graphs — the data itself is NOT deleted
    #: from the provider, and the dialog says so rather than implying it is.
    node_count: int = Field(0, alias="nodeCount")

    class Config:
        populate_by_name = True


# ─── Physical asset stats ──────────────────────────────────────────────────────

class PhysicalGraphStatsResponse(BaseModel):
    """Raw node/edge counts and type breakdowns for a physical graph/database."""
    nodeCount: int = 0
    edgeCount: int = 0
    entityTypeCounts: Dict[str, int] = {}
    edgeTypeCounts: Dict[str, int] = {}


# ============================================
# Announcement Models (global banners)
# ============================================

#: Schemes an announcement CTA may use. The banner renders the URL
#: straight into an ``href`` shown to every signed-in user, so a
#: ``javascript:`` or ``data:`` CTA would turn "edit an announcement"
#: into stored XSS against the whole platform. Writing announcements is
#: admin-only, which bounds who can try it -- not what it would do.
_CTA_URL_SCHEMES = ("http://", "https://")


def _validated_cta_url(value: Optional[str]) -> Optional[str]:
    """Absolute http(s), or a site-relative path. Nothing else.

    Rejected rather than sanitised: there is no safe reading of a
    ``javascript:`` CTA to recover, and a silent rewrite would hide the
    mistake from the admin who made it. The client applies the same rule
    again at render time -- this is the authoritative half, that one
    also covers rows written before this existed.
    """
    if value is None:
        return None
    url = value.strip()
    if not url:
        return None
    if url.lower().startswith(_CTA_URL_SCHEMES):
        return url
    # Site-relative, but not protocol-relative ("//evil.com" inherits the
    # page scheme and leaves the origin) and not a backslash variant,
    # which browsers normalise to "/" in the relative-slash state.
    if url.startswith("/") and not url.startswith("//") and "\\" not in url:
        return url
    raise ValueError(
        "ctaUrl must be an http(s) URL or a site-relative path starting "
        f"with '/'; got {value!r}"
    )


class AnnouncementCreateRequest(BaseModel):
    title: str
    message: str
    banner_type: str = Field(default="info", alias="bannerType")
    is_active: bool = Field(default=True, alias="isActive")
    snooze_duration_minutes: int = Field(default=0, alias="snoozeDurationMinutes")  # 0 = no snooze
    cta_text: Optional[str] = Field(None, alias="ctaText")
    cta_url: Optional[str] = Field(None, alias="ctaUrl")

    @field_validator("cta_url")
    @classmethod
    def _check_cta_url(cls, value: Optional[str]) -> Optional[str]:
        return _validated_cta_url(value)

    class Config:
        populate_by_name = True


class AnnouncementUpdateRequest(BaseModel):
    title: Optional[str] = None
    message: Optional[str] = None
    banner_type: Optional[str] = Field(None, alias="bannerType")
    is_active: Optional[bool] = Field(None, alias="isActive")
    snooze_duration_minutes: Optional[int] = Field(None, alias="snoozeDurationMinutes")
    cta_text: Optional[str] = Field(None, alias="ctaText")
    cta_url: Optional[str] = Field(None, alias="ctaUrl")

    @field_validator("cta_url")
    @classmethod
    def _check_cta_url(cls, value: Optional[str]) -> Optional[str]:
        return _validated_cta_url(value)

    class Config:
        populate_by_name = True


class AnnouncementResponse(BaseModel):
    id: str
    title: str
    message: str
    banner_type: str = Field(alias="bannerType")
    is_active: bool = Field(alias="isActive")
    snooze_duration_minutes: int = Field(0, alias="snoozeDurationMinutes")
    cta_text: Optional[str] = Field(None, alias="ctaText")
    cta_url: Optional[str] = Field(None, alias="ctaUrl")
    created_by: Optional[str] = Field(None, alias="createdBy")
    updated_by: Optional[str] = Field(None, alias="updatedBy")
    created_at: str = Field(alias="createdAt")
    updated_at: str = Field(alias="updatedAt")

    class Config:
        populate_by_name = True


class AnnouncementConfigUpdateRequest(BaseModel):
    poll_interval_seconds: Optional[int] = Field(None, alias="pollIntervalSeconds")
    default_snooze_minutes: Optional[int] = Field(None, alias="defaultSnoozeMinutes")

    class Config:
        populate_by_name = True


class AnnouncementConfigResponse(BaseModel):
    poll_interval_seconds: int = Field(15, alias="pollIntervalSeconds")
    default_snooze_minutes: int = Field(30, alias="defaultSnoozeMinutes")
    updated_by: Optional[str] = Field(None, alias="updatedBy")
    updated_at: Optional[str] = Field(None, alias="updatedAt")

    class Config:
        populate_by_name = True


class AssetListResponse(BaseModel):
    """List of raw asset identifiers (graph names, database names, topics…) on a provider."""
    assets: List[str] = []


# ─── Enterprise Catalog models ─────────────────────────────────────────────────

class CatalogItemCreateRequest(BaseModel):
    provider_id: str = Field(alias="providerId")
    source_identifier: Optional[str] = Field(None, alias="sourceIdentifier")
    name: str
    description: Optional[str] = None
    permitted_workspaces: List[str] = Field(default_factory=lambda: ["*"], alias="permittedWorkspaces")

    class Config:
        populate_by_name = True


class CatalogItemUpdateRequest(BaseModel):
    name: Optional[str] = None
    description: Optional[str] = None
    status: Optional[str] = None
    permitted_workspaces: Optional[List[str]] = Field(None, alias="permittedWorkspaces")

    class Config:
        populate_by_name = True


class CatalogItemResponse(BaseModel):
    id: str
    provider_id: str = Field(alias="providerId")
    source_identifier: Optional[str] = Field(None, alias="sourceIdentifier")
    name: str
    description: Optional[str] = None
    permitted_workspaces: List[str] = Field(default_factory=lambda: ["*"], alias="permittedWorkspaces")
    status: str = "active"
    created_at: str = Field(alias="createdAt")
    updated_at: str = Field(alias="updatedAt")

    class Config:
        populate_by_name = True
