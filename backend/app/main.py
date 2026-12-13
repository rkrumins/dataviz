import asyncio
import gc
import logging
import os
import re
import socket
from contextlib import asynccontextmanager
from typing import Optional

from fastapi import FastAPI
from starlette.requests import Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from starlette.middleware.gzip import DEFAULT_EXCLUDED_CONTENT_TYPES
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import JSONResponse

from .api.v1.api import api_router
from .db.engine import init_db, close_db, get_async_session, get_jobs_session, BootstrapError
from .db.seed_templates import seed_templates
from .db.repositories import user_repo
from .db.repositories.refresh_token_repo import make_refresh_store
from .middleware.request_id import RequestIdMiddleware
from .middleware.logging import StructuredLoggingMiddleware, configure_json_logging
from .middleware.security_headers import SecurityHeadersMiddleware
from slowapi import _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded
from .providers.manager import provider_manager
from backend.auth_service.csrf import CSRFMiddleware
from backend.auth_service.cookies import (
    ACCESS_COOKIE_NAME as _ACCESS_COOKIE_NAME,
    CSRF_COOKIE_NAME as _CSRF_COOKIE_NAME,
    REFRESH_COOKIE_NAME as _REFRESH_COOKIE_NAME,
    clear_session_cookies as _clear_session_cookies,
    ForeignSession as _ForeignSession,
)
# The module, plus the constants that are safe to bind at import.
#
# The key ring (``JWT_SECRET_KEY``, ``JWT_SECRET_KEY_ID``,
# ``JWT_VERIFICATION_KEYS``) is deliberately NOT imported by name: it
# resolves on first access, and binding it here would make importing this
# module require a signing secret again. Reached through
# ``_auth_config`` at the two points that genuinely need it — the startup
# assertion and the fingerprint log.
from backend.auth_service.core import config as _auth_config
from backend.auth_service.core.config import (
    ALLOWED_HOSTS,
    AUTH_ENVIRONMENT_ID as _AUTH_ENVIRONMENT_ID,
    COOKIE_DOMAIN as _COOKIE_DOMAIN,
    COOKIE_SAMESITE as _COOKIE_SAMESITE,
    COOKIE_SECURE as _COOKIE_SECURE,
    JWT_ISSUER as _JWT_ISSUER,
)
from backend.auth_service.providers import LocalIdentityProvider, register_provider
from backend.auth_service.service import LocalIdentityService

logger = logging.getLogger(__name__)

try:
    from redis.exceptions import ConnectionError as _RedisConnectionError
    from redis.exceptions import ResponseError as _RedisResponseError
    from redis.exceptions import TimeoutError as _RedisTimeoutError
except Exception:  # pragma: no cover - redis is part of runtime deps
    _RedisConnectionError = ConnectionError
    _RedisTimeoutError = TimeoutError
    _RedisResponseError = None


# ------------------------------------------------------------------ #
# Lifespan                                                             #
# ------------------------------------------------------------------ #

async def _degraded_recovery_loop(_app: FastAPI, interval: float = 15.0) -> None:
    """Background task: probe the management DB every `interval` seconds.
    On first successful probe, clear the degraded flag. We do NOT re-run
    seeds / auth / aggregation init — the operator should restart the
    service for full functionality. The flag clears so that DB-backed
    endpoints stop 503-ing and the health endpoint reports healthy.
    """
    from .db.engine import get_engine
    from sqlalchemy import text as _sa_text

    logger.info(
        "Degraded-mode recovery loop started (interval=%.0fs, reason=%s)",
        interval, getattr(_app.state, "degraded_reason", "unknown"),
    )
    while True:
        try:
            await asyncio.sleep(interval)
            engine = get_engine()
            async with engine.connect() as conn:
                await conn.execute(_sa_text("SELECT 1"))
            _app.state.degraded = False
            prev_reason = getattr(_app.state, "degraded_reason", None)
            _app.state.degraded_reason = None
            logger.info(
                "Recovery complete — transitioned from degraded to healthy "
                "(was: %s). Restart the service to rerun bootstrap (seeds, "
                "admin, aggregation) for full functionality.",
                prev_reason,
            )
            return
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.debug("Degraded recovery probe failed: %s", exc)


async def _db_health_loop(_app: FastAPI, interval: float = 15.0) -> None:
    """P2.1 — permanent management-DB health probe.

    The pre-existing ``_degraded_recovery_loop`` only fires on the
    bootstrap-failure path; if Postgres goes down POST-bootstrap,
    nothing flipped ``app.state.degraded`` and the FE banner had no
    structured signal. This loop runs from lifespan-start to shutdown,
    ``SELECT 1`` against the READONLY pool every ``interval`` seconds.

    State transitions:
      healthy → flip ``app.state.degraded=False``, ``degraded_reason=None``
      unhealthy → flip ``app.state.degraded=True``, ``degraded_reason=
                  'db_unreachable'``, log at WARN

    Idempotent: only logs on transitions, not on every poll.
    """
    from .db.engine import get_engine, PoolRole
    from sqlalchemy import text as _sa_text

    logger.info("DB health loop started (interval=%.0fs)", interval)
    last_state: Optional[bool] = None
    while True:
        try:
            await asyncio.sleep(interval)
            try:
                engine = get_engine(PoolRole.READONLY)
                async with asyncio.timeout(2.0):
                    async with engine.connect() as conn:
                        await conn.execute(_sa_text("SELECT 1"))
                healthy = True
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                healthy = False
                if last_state is not False:
                    logger.warning(
                        "DB health probe failed — flipping app.state.degraded=True (%s)",
                        exc,
                    )

            if healthy and last_state is not True:
                if getattr(_app.state, "degraded", False):
                    logger.info(
                        "DB recovered — clearing app.state.degraded "
                        "(was: %s)",
                        getattr(_app.state, "degraded_reason", "unknown"),
                    )
                _app.state.degraded = False
                _app.state.degraded_reason = None
            elif not healthy:
                _app.state.degraded = True
                _app.state.degraded_reason = "db_unreachable"

            last_state = healthy
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.debug("DB health loop iteration failed unexpectedly: %s", exc)


#: Ceiling on the access-token TTL. Overridable, because a deployment
#: that has weighed the revocation-latency tradeoff may want a different
#: number — but not silently, and not by drifting a compose default.
_MAX_ACCESS_TTL_MINUTES = int(os.getenv("MAX_ACCESS_TTL_MINUTES", "15"))


def _is_production() -> bool:
    return os.getenv("ENV", "dev").strip().lower() in ("prod", "production")


def _assert_session_config_coherent() -> None:
    """Fail fast when the access TTL outlives its revocation tombstone.

    Forced revocation works by tombstoning a session's ``sid`` in Redis
    until the access token carrying it expires. If the tombstone expires
    first, revoking someone's access silently stops taking effect for
    the remainder of every token — the account looks revoked in the
    admin UI and keeps working in the browser.

    That is exactly what shipped: a 360s tombstone against a 60-minute
    access TTL. The TTL is derived now, so this only fires when
    ``RBAC_REVOCATION_TTL_SECONDS`` is set explicitly and set too low.
    Refusing to boot is right — the failure is otherwise invisible.
    """
    from backend.app.services.revocation_service import REVOCATION_TTL_SECONDS
    from backend.auth_service.core.config import (
        CLOCK_SKEW_LEEWAY_SECONDS,
        JWT_EXPIRY_MINUTES,
        JWT_REFRESH_EXPIRY_DAYS,
        REFRESH_ROTATION_GRACE_SECONDS,
        SESSION_ABSOLUTE_MAX_SECONDS,
        SESSION_IDLE_MAX_SECONDS,
        SSO_SESSION_MAX_AGE_HOURS,
        SSO_SESSION_MAX_AGE_SECONDS,
    )

    access_ttl = JWT_EXPIRY_MINUTES * 60
    # An access token is honoured until ``exp + leeway``, not ``exp``, so
    # that — not the raw TTL — is what the tombstone has to outlive.
    acceptance_window = access_ttl + CLOCK_SKEW_LEEWAY_SECONDS
    if REVOCATION_TTL_SECONDS < acceptance_window:
        raise RuntimeError(
            f"RBAC_REVOCATION_TTL_SECONDS ({REVOCATION_TTL_SECONDS}s) is "
            f"shorter than the window in which an access token is still "
            f"accepted (JWT_EXPIRY_MINUTES={JWT_EXPIRY_MINUTES} = "
            f"{access_ttl}s + {CLOCK_SKEW_LEEWAY_SECONDS}s clock-skew "
            f"leeway = {acceptance_window}s). Session revocation would "
            f"stop taking effect "
            f"{acceptance_window - REVOCATION_TTL_SECONDS}s before each "
            "token stops being honoured. Raise the revocation TTL or "
            "lower the access TTL."
        )
    # A session ceiling shorter than the tokens it bounds is a
    # configuration that cannot do what it says. Caught at boot for the
    # same reason the revocation TTL is: the symptom otherwise is a
    # sign-out nobody can attribute to a setting.
    if 0 < SESSION_IDLE_MAX_SECONDS < access_ttl:
        raise RuntimeError(
            f"SESSION_IDLE_MAX_HOURS gives {SESSION_IDLE_MAX_SECONDS}s, "
            f"shorter than one access-token lifetime "
            f"(JWT_EXPIRY_MINUTES={JWT_EXPIRY_MINUTES} = {access_ttl}s). "
            "Every session would be refused at its first rotation. "
            "Raise the idle ceiling or lower the access TTL."
        )
    # The SSO re-authentication ceiling has no "off" — unlike the two
    # above, 0 is not a way to disable it. A ceiling no longer than one
    # access-token lifetime refuses every SSO session at its first
    # renewal, and every sign-in is judged stale before it starts.
    if SSO_SESSION_MAX_AGE_SECONDS <= access_ttl:
        raise RuntimeError(
            f"SSO_SESSION_MAX_AGE_HOURS={SSO_SESSION_MAX_AGE_HOURS} gives "
            f"{SSO_SESSION_MAX_AGE_SECONDS}s, not longer than one "
            f"access-token lifetime (JWT_EXPIRY_MINUTES={JWT_EXPIRY_MINUTES} "
            f"= {access_ttl}s). Every SSO session would be refused at its "
            "first renewal. Raise the ceiling (the default is 24) or lower "
            "the access TTL."
        )
    # The absolute ceiling is measured from the oldest refresh record the
    # session still has, and records are purged once they expire — one
    # refresh lifetime after they were minted. A ceiling longer than that
    # lifetime is measured from a start that keeps moving, so it never
    # fires: a stolen cookie on an active session stays good indefinitely.
    refresh_ttl = JWT_REFRESH_EXPIRY_DAYS * 24 * 3600
    if SESSION_ABSOLUTE_MAX_SECONDS > refresh_ttl:
        msg = (
            f"SESSION_ABSOLUTE_MAX_HOURS gives {SESSION_ABSOLUTE_MAX_SECONDS}s, "
            f"longer than the refresh-token lifetime "
            f"(JWT_REFRESH_EXPIRY_DAYS={JWT_REFRESH_EXPIRY_DAYS} = "
            f"{refresh_ttl}s). The session's start is purged before the "
            "ceiling is reached, so it never ends a session. Lower the "
            "ceiling or raise the refresh lifetime."
        )
        if _is_production():
            raise RuntimeError(msg)
        logger.warning("%s", msg)
    if (
        0 < SESSION_ABSOLUTE_MAX_SECONDS
        and SESSION_IDLE_MAX_SECONDS > SESSION_ABSOLUTE_MAX_SECONDS
    ):
        logger.warning(
            "SESSION_IDLE_MAX_HOURS (%ss) exceeds SESSION_ABSOLUTE_MAX_HOURS "
            "(%ss), so the idle ceiling can never be reached — the absolute "
            "one always fires first.",
            SESSION_IDLE_MAX_SECONDS, SESSION_ABSOLUTE_MAX_SECONDS,
        )

    if JWT_EXPIRY_MINUTES > _MAX_ACCESS_TTL_MINUTES:
        # Permissions ride in the access token, so this number IS the
        # revocation latency: a role change, a suspension or a forced
        # sign-out does not reach a live session until its next rotation,
        # and every tombstone has to be held in Redis for the whole
        # window. It is also the exposure window for the fail-open
        # revocation tier (see _FAIL_CLOSED_PERMISSIONS).
        #
        # Warning was not enough. Three of the four shipped configs said
        # 60 while the release notes said 15, and nobody read the log
        # line. In prod the value is a security control, so refuse.
        msg = (
            f"JWT_EXPIRY_MINUTES={JWT_EXPIRY_MINUTES} exceeds the "
            f"{_MAX_ACCESS_TTL_MINUTES}-minute ceiling. With claims in the "
            "token this is the revocation latency: a role change or a "
            "forced sign-out does not reach a live session until its next "
            "rotation."
        )
        if _is_production():
            raise RuntimeError(
                msg + " Lower it, or raise the ceiling deliberately via "
                "MAX_ACCESS_TTL_MINUTES."
            )
        logger.warning("%s", msg)
    logger.info(
        "Session config: access_ttl=%ds refresh_ttl=%dd revocation_ttl=%ds "
        "rotation_grace=%ds clock_skew_leeway=%ds sso_ceiling=%dh "
        "idle_ceiling=%ds absolute_ceiling=%ds",
        access_ttl, JWT_REFRESH_EXPIRY_DAYS, REVOCATION_TTL_SECONDS,
        REFRESH_ROTATION_GRACE_SECONDS, CLOCK_SKEW_LEEWAY_SECONDS,
        SSO_SESSION_MAX_AGE_HOURS,
        SESSION_IDLE_MAX_SECONDS, SESSION_ABSOLUTE_MAX_SECONDS,
    )
def _log_auth_fingerprint() -> None:
    """Log how this instance identifies and verifies sessions.

    Never logs key material — only the ``kid`` fingerprints already
    published in every JWT header. Two instances that disagree here
    cannot share a session, which is exactly the question to answer
    first when users are bouncing to /login after a redeploy or when
    moving between environments.
    """
    logger.info(
        "Auth fingerprint: environment_id=%s issuer=%s cookies=%s "
        "active_kid=%s accepted_kids=%s cookie_secure=%s cookie_domain=%s "
        "cookie_samesite=%s",
        _AUTH_ENVIRONMENT_ID or "(unset)",
        _JWT_ISSUER,
        f"{_ACCESS_COOKIE_NAME}/{_REFRESH_COOKIE_NAME}/{_CSRF_COOKIE_NAME}",
        _auth_config.JWT_SECRET_KEY_ID,
        ",".join(kid for kid, _key in _auth_config.JWT_VERIFICATION_KEYS),
        _COOKIE_SECURE,
        _COOKIE_DOMAIN or "(host-only)",
        _COOKIE_SAMESITE,
    )
    if not _AUTH_ENVIRONMENT_ID:
        logger.warning(
            "AUTH_ENVIRONMENT_ID is unset, so session cookies use the "
            "unscoped names (%s). Two deployments reachable from the same "
            "browser will overwrite each other's session — cookie jars are "
            "keyed by domain, not by cluster. Set it per environment "
            "(e.g. dev / uat) if more than one is in use.",
            _ACCESS_COOKIE_NAME,
        )
    if _COOKIE_SECURE:
        logger.warning(
            "AUTH_COOKIE_SECURE=true: browsers DISCARD these cookies over "
            "plain HTTP without reporting an error, so login succeeds with "
            "200 and the next request is anonymous. Serve this host over "
            "HTTPS, or set AUTH_COOKIE_SECURE=false for an HTTP-only "
            "environment. GET /api/v1/auth/diagnostics reports whether a "
            "given request actually arrived over TLS."
        )



def profile_builder_with_replay_cache(base_builder, replay_cache, is_prod: bool):
    """Wrap the custom_profile builder so it binds the shared replay cache.

    Same shape and same reasoning as the SAML wrapper below. A signed
    portal payload proves the portal minted it and says nothing about who
    is presenting it, so without single-use enforcement a copied payload
    is a working credential for its whole lifetime — and it produces a
    legitimately minted session of the attacker's own, with nothing to
    revoke and no signal that it happened.

    Refused per provider rather than at boot, so a deployment that runs
    no custom_profile provider is unaffected. Unsigned rows are exempt:
    they have no ``jti`` to burn, they are already an explicit
    operator-acknowledged escape hatch, and refusing them here would be
    refusing them on a technicality rather than on their own merits.
    """

    def _build(snap):
        signed = str(
            (snap.settings or {}).get("payload_format") or "jwt"
        ) == "jwt"
        if replay_cache is None and is_prod and signed:
            raise RuntimeError(
                f"custom_profile provider {snap.slug!r} cannot be served: "
                "the revocation store is unavailable, so a payload cannot "
                "be enforced single-use and a copied one would be "
                "replayable for its whole lifetime. Fix Redis/Memorystore "
                "connectivity."
            )
        return base_builder(snap, replay_cache=replay_cache)

    return _build


def backchannel_builder_with_replay_cache(
    base_builder, replay_cache, is_prod: bool,
):
    """Wrap the back-channel builder so it binds the shared replay cache.

    Only browser-exchange rows need it: their assertion is delivered by
    the browser and enforced single-use, and without a shared store that
    enforcement is a process-local dict the registry throws away every
    60 seconds. Server-mode rows never touch the cache — their tokens
    are redeemed against the gateway, which is its own replay defence —
    so they are served regardless, same as unsigned custom_profile rows.
    """

    def _build(snap, **kw):
        browser = str(
            (snap.settings or {}).get("exchange_mode") or "server"
        ).strip().lower() == "browser"
        if replay_cache is None and is_prod and browser:
            raise RuntimeError(
                f"backchannel provider {snap.slug!r} cannot be served: "
                "the revocation store is unavailable, so a browser-"
                "delivered assertion cannot be enforced single-use and a "
                "copied one would be replayable for its whole lifetime. "
                "Fix Redis/Memorystore connectivity."
            )
        return base_builder(snap, replay_cache=replay_cache, **kw)

    return _build


def saml_builder_with_replay_cache(base_builder, replay_cache, is_prod: bool):
    """Wrap the SAML provider builder so it binds the shared replay cache.

    Refuses at BUILD time rather than at startup, and that placement is
    the point. Without a shared store every worker forgets every
    assertion independently, so a captured ``SAMLResponse`` is replayable
    for its whole validity window — an absent control, not a degraded
    one, and the same fail-closed stance
    ``require_encryption_or_plaintext_ok`` takes for credential
    encryption. But refusing at boot would stop a deployment that merely
    HAS python3-saml installed and configures no SAML provider at all.
    Raising in the builder means only an actual SAML provider fails —
    its routes 503 — while everything else keeps serving.
    """

    def _build(snap):
        if replay_cache is None and is_prod:
            raise RuntimeError(
                f"SAML provider {snap.slug!r} cannot be served: the "
                "revocation store is unavailable, so assertion-replay "
                "protection cannot be enforced across workers. Fix "
                "Redis/Memorystore connectivity."
            )
        return base_builder(snap, replay_cache=replay_cache)

    return _build


def _avatar_tls_override(settings: dict) -> bool | None:
    """The per-connection half of the avatar fetch's TLS choice.

    ``None`` defers to the deployment default (the CA bundle, else the
    system trust store); ``False`` is the row's explicit ``tls_verify``
    opt-out — the same wiring its own gateway legs use in
    ``backchannel.py``. Module-level so it is testable; the closure that
    calls it cannot be.
    """
    from backend.auth_service.providers.backchannel import _as_bool

    return None if _as_bool(settings.get("tls_verify", True)) else False


@asynccontextmanager
async def lifespan(_app: FastAPI):
    """Startup / shutdown lifecycle.

    If bootstrap (DB migration, seeds, auth init) fails, the app starts in
    degraded mode: `app.state.degraded = True` and a background task
    probes the DB periodically. DB-backed endpoints will surface 503s via
    the existing OperationalError handler; the health endpoint reports
    degraded explicitly. The operator can fix the DB (e.g. `./dev.sh
    repair`) and either restart or wait for the recovery loop to clear
    the flag.
    """
    configure_json_logging()
    _log_auth_fingerprint()

    # Metrics backend FIRST, so anything that counts during startup counts.
    # Installing it is free and unconditional; the /metrics route that reads
    # it is opt-in (METRICS_ENABLED). Until this call existed the façade was
    # no-op in every process, which is why none of the governor, admission or
    # pacing signals could be seen anywhere but one job's own record.
    try:
        from backend.app.jobs.metrics_prometheus import install as _install_metrics

        _install_metrics()
    except Exception as exc:              # noqa: BLE001 — never fail startup
        logger.warning("metrics backend not installed: %s", exc)

    # A versioned-graph setting's environment default that the setting can't take: said once here,
    # as the setting then runs on its code default.
    try:
        from .services.versioning.config import warn_invalid_settings_env

        warn_invalid_settings_env()
    except Exception as exc:              # noqa: BLE001 — never fail startup
        logger.warning("versioned-graph settings: the environment was not checked: %s", exc)

    # Interactive reads first: when the breaker proxy sees FalkorDB starve a
    # read (queue full, server-side or client deadline), stamp the shared
    # read-pressure key so aggregation writers in other pods yield their
    # write duty cycle. Best-effort, and never on a request's critical path.
    try:
        from backend.app.services.aggregation.read_pressure import ReadPressureSignal
        from backend.app.services.aggregation.redis_client import get_redis
        from backend.common.adapters.circuit import register_capacity_listener

        register_capacity_listener(ReadPressureSignal(get_redis).on_capacity)
    except Exception as exc:  # noqa: BLE001 — a missing signal is not a failed start
        logger.warning("read-pressure signal not registered: %s", exc)

    _app.state.degraded = False
    _app.state.degraded_reason = None
    _app.state._recovery_task = None
    # P1.10 — readiness gate. Until lifespan completes core initialisation
    # (init_db, auth wiring, etc.), TimeoutMiddleware refuses non-liveness
    # requests with 503 + Retry-After. Without this gate, a request that
    # arrives during the lifespan window (very short, but real under
    # cold-start traffic) can hit half-initialised global state and either
    # hang or 500 with cryptic stack traces. Liveness probe (/health/live)
    # always answers regardless of this flag.
    _app.state.live = False

    # 1. Initialise management DB tables (idempotent — safe to run every restart)
    try:
        await init_db()
    except BootstrapError as exc:
        _app.state.degraded = True
        _app.state.degraded_reason = exc.reason
        logger.error(
            "Bootstrap failed — starting in degraded mode (reason=%s):\n%s",
            exc.reason, exc,
        )
        _app.state._recovery_task = asyncio.create_task(
            _degraded_recovery_loop(_app)
        )
        yield
        # Shutdown path for degraded start
        if _app.state._recovery_task and not _app.state._recovery_task.done():
            _app.state._recovery_task.cancel()
            try:
                await _app.state._recovery_task
            except asyncio.CancelledError:
                pass
        await close_db()
        logger.info("Synodic Visualization Service stopped (was degraded)")
        return
    except Exception as exc:
        _app.state.degraded = True
        _app.state.degraded_reason = "database_unavailable"
        logger.error(
            "Bootstrap failed with unexpected error — starting in degraded mode: %s",
            exc,
        )
        _app.state._recovery_task = asyncio.create_task(
            _degraded_recovery_loop(_app)
        )
        yield
        if _app.state._recovery_task and not _app.state._recovery_task.done():
            _app.state._recovery_task.cancel()
            try:
                await _app.state._recovery_task
            except asyncio.CancelledError:
                pass
        await close_db()
        logger.info("Synodic Visualization Service stopped (was degraded)")
        return

    # 2. Seed the built-in layout templates (upsert by system_key). Guarded like
    #    the feature seeds below: a failure here must not stop the service.
    try:
        async with get_async_session() as session:
            await seed_templates(session)
    except Exception as exc:
        logger.warning("Built-in template seed warning: %s", exc)

    # 2a. Seed feature system — each seed gets its own session so a failure
    #      in one (e.g. multi-worker IntegrityError) doesn't roll back the others.
    from .db.seed_feature_registry import seed_feature_registry, seed_feature_flags, seed_feature_registry_meta  # noqa: E402
    try:
        async with get_async_session() as session:
            await seed_feature_registry(session)
    except Exception as exc:
        logger.warning("Feature registry seed warning: %s", exc)
    try:
        async with get_async_session() as session:
            await seed_feature_flags(session)
    except Exception as exc:
        logger.warning("Feature flags seed warning: %s", exc)
    try:
        async with get_async_session() as session:
            await seed_feature_registry_meta(session)
    except Exception as exc:
        logger.warning("Feature registry meta seed warning: %s", exc)

    # 2b. Seed system default ontology (idempotent — merge-not-overwrite strategy)
    try:
        from .ontology.adapters.sqlalchemy_repo import SQLAlchemyOntologyRepository
        from .ontology.service import LocalOntologyService
        async with get_async_session() as session:
            repo = SQLAlchemyOntologyRepository(session)
            svc = LocalOntologyService(repo)
            await svc.seed_system_defaults()
            await session.commit()
    except Exception as exc:
        logger.warning("System default ontology seed warning: %s", exc)

    # 2c. Bootstrap system admin (idempotent — skips if any user exists)
    # Always ensures at least one admin account is present, from
    # ADMIN_EMAIL / ADMIN_PASSWORD. Whatever its starting password is,
    # somebody else chose it, so the account must replace it at its first
    # sign-in; an existing system account still on its starting password,
    # or on one this repository publishes, is held the same way.
    #
    # N-worker safety: the (count==0 → create) check is not atomic. With
    # multiple workers/replicas booting against a fresh DB, several can pass
    # the count check before any commits. The unique constraint on
    # users.email funnels them to a single winner; the rest hit
    # IntegrityError, which we treat as "another worker won the race".
    try:
        from sqlalchemy.exc import IntegrityError
        from .auth.bootstrap import (
            hold_unchanged_system_accounts,
            seed_system_admin,
        )
        async with get_async_session() as session:
            try:
                created = await seed_system_admin(session)
                if created:
                    logger.info(
                        "System admin created: %s (it must choose a new "
                        "password at first sign-in)", created,
                    )
            except IntegrityError:
                await session.rollback()
                logger.info(
                    "Admin bootstrap: another worker won the race (expected at N>1)"
                )
        async with get_async_session() as session:
            for user_id in await hold_unchanged_system_accounts(session):
                logger.warning(
                    "System account %s still signs in with its starting "
                    "password or a published one; it must choose a new "
                    "password at its next sign-in.", user_id,
                )
    except Exception as exc:
        logger.warning("Admin bootstrap warning: %s", exc)

    # 3. Environment bootstrap is no longer auto-invoked on startup.
    #    Fresh installs go through the admin wizard; Docker quickstart /
    #    CI fixtures invoke `python -m backend.scripts.seed_default_environment`
    #    explicitly. Startup must never mutate user data.
    logger.info(
        "Startup is side-effect-free. Run "
        "`python -m backend.scripts.seed_default_environment` for dev seed; "
        "admin wizard handles production onboarding."
    )

    # 4. Wire up the auth service. The IdentityService is the single
    #    boundary every consumer crosses; today it's an in-process
    #    LocalIdentityService, tomorrow (post-extraction) a remote HTTP
    #    client implementing the same protocol.
    register_provider("local", LocalIdentityProvider())

    # Phase 3: DB-backed provider registry. The auth service no longer
    # holds singleton OIDC/SAML/Custom instances — it materialises one
    # per ``idp_providers`` row on demand. Env-only Phase 2 deployments
    # get a "default-{kind}" row seeded automatically on first boot so
    # the old config keeps working until the operator edits it via the
    # admin UI.
    from backend.auth_service.providers import (
        PROVIDER_BUILDERS,
        ProviderConfigSnapshot,
        ProviderRegistry,
        configure_registry,
        SAML_AVAILABLE,
    )
    from backend.app.db.repositories import idp_provider_repo

    class _DbProviderConfigLoader:
        """Implements ``ProviderConfigLoader`` against the DB.

        Lives here in main.py so the auth_service stays free of
        ``backend.app.*`` imports (enforced by the isolation test).
        """

        async def get_by_id(self, provider_id: str):
            async with get_async_session() as session:
                row = await idp_provider_repo.get_provider(session, provider_id)
                return self._to_snapshot(row) if row is not None else None

        async def get_by_slug(self, slug: str):
            async with get_async_session() as session:
                row = await idp_provider_repo.get_provider_by_slug(session, slug)
                return self._to_snapshot(row) if row is not None else None

        async def list_enabled(self):
            # "Enabled" from the registry's perspective means publicly
            # visible — enabled AND published. A draft is rehearsable but
            # must never reach the login catalog.
            async with get_async_session() as session:
                rows = await idp_provider_repo.list_public_providers(session)
                return [self._to_snapshot(r) for r in rows]

        @staticmethod
        def _to_snapshot(row) -> ProviderConfigSnapshot:
            return ProviderConfigSnapshot(
                id=row.id,
                slug=row.slug,
                display_name=row.display_name,
                kind=row.kind,
                enabled=bool(row.enabled),
                priority=int(row.priority or 100),
                settings=idp_provider_repo.decrypt_settings(row.settings),
                claim_mapping=idp_provider_repo.parse_claim_mapping(row),
                linking_policy=row.linking_policy,
                button_label=row.button_label,
                button_icon=row.button_icon,
                # Carried so the registry can refuse an unpublished row.
                # The repo defaults new rows to 'live' for the env
                # boot-seeder; the admin create path sets 'draft'.
                lifecycle=getattr(row, "lifecycle", None) or "live",
            )

    async def _resolve_email_domain(domain: str):
        """Which enabled provider claims *domain*. Injected into the
        identity service so ``auth_service`` never imports the repo."""
        async with get_async_session() as session:
            row = await idp_provider_repo.find_by_email_domain(session, domain)
            return (
                _DbProviderConfigLoader._to_snapshot(row)
                if row is not None else None
            )

    from backend.app.db.repositories import backchannel_host_repo

    async def _allowed_backchannel_hosts() -> frozenset[str]:
        """Which internal ``host:port`` destinations SSO may reach.

        Read per call, not per provider build: the registry caches
        provider instances for 60s, and an operator removing a host
        expects that to take effect on the next login rather than a
        minute later. One small indexed query on a path that is already
        about to make two outbound HTTP calls.

        Fails CLOSED. If the DB read fails we return the empty set,
        which refuses every private destination — the same state as a
        deployment that has allowlisted nothing. The alternative,
        raising, would take out the whole login route; the alternative
        of retaining a previous answer would mean a removed host kept
        working precisely when we could not confirm it had been removed.
        """
        try:
            async with get_async_session() as session:
                return await backchannel_host_repo.allowed_host_keys(session)
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "Back-channel host allowlist unreadable (%s); refusing "
                "every internal destination until it can be read.", exc,
            )
            return frozenset()

    _builders = dict(PROVIDER_BUILDERS)
    if "backchannel" in _builders:
        from backend.app.services.revocation_service import (
            get_backchannel_replay_cache,
        )
        _base_backchannel = _builders["backchannel"]

        def _backchannel_builder(snap, _base=_base_backchannel, **kw):
            return _base(
                snap, allowed_hosts=_allowed_backchannel_hosts, **kw,
            )

        _bc_replay = get_backchannel_replay_cache()
        _bc_prod = _is_production()
        if _bc_replay is None and not _bc_prod:
            logger.warning(
                "Back-channel assertion replay cache is process-local (no "
                "shared revocation store). A browser-delivered assertion "
                "could be replayed by any worker that has not seen it. "
                "Never deploy this.",
            )
        _builders["backchannel"] = backchannel_builder_with_replay_cache(
            _backchannel_builder, _bc_replay, _bc_prod,
        )
    # SAML assertion replay defence. ``SamlProvider`` has always called a
    # replay cache; until now nothing ever handed it one, so it fell back
    # to a process-local dict that the registry then threw away every 60
    # seconds along with the provider. Bind the shared store here, where
    # the revocation backend is already resolved.
    if SAML_AVAILABLE and "saml2" in _builders:
        from backend.app.services.revocation_service import (
            get_saml_replay_cache,
        )
        _saml_replay = get_saml_replay_cache()
        _prod = _is_production()

        if _saml_replay is None and not _prod:
            logger.warning(
                "SAML replay cache is process-local (no shared revocation "
                "store). A replayed assertion will be accepted by any "
                "worker that has not seen it. Never deploy this.",
            )

        _builders["saml2"] = saml_builder_with_replay_cache(
            _builders["saml2"], _saml_replay, _prod,
        )

    # Same treatment for portal-asserted identities. A signed payload was
    # verified and then trusted for its whole lifetime — no jti, no
    # nonce, no cache anywhere — so a copied one signed the copier in as
    # the victim.
    if "custom_profile" in _builders:
        from backend.app.services.revocation_service import (
            get_profile_replay_cache,
        )
        _profile_replay = get_profile_replay_cache()
        _prod_profile = _is_production()

        if _profile_replay is None and not _prod_profile:
            logger.warning(
                "custom_profile replay cache is unavailable (no shared "
                "revocation store), so a signed portal payload cannot be "
                "enforced single-use. Never deploy this.",
            )

        _builders["custom_profile"] = profile_builder_with_replay_cache(
            _builders["custom_profile"], _profile_replay, _prod_profile,
        )

    _registry = ProviderRegistry(
        loader=_DbProviderConfigLoader(),
        builders=_builders,
    )
    configure_registry(_registry)
    logger.info(
        "Provider registry configured (builders=%s)",
        sorted(_builders.keys()),
    )

    # Boot-seed: write a default OIDC / SAML / custom row from env
    # vars (if set) so existing deployments keep working without an
    # admin action on first start. Idempotent — re-runs detect the
    # existing row and skip.
    async def _seed_provider_from_env() -> None:
        from backend.auth_service.providers import (
            load_env_oidc_settings,
            load_env_saml_settings,
        )

        async with get_async_session() as session:
            # OIDC
            env_oidc = load_env_oidc_settings()
            if env_oidc is not None:
                existing = await idp_provider_repo.get_provider_by_slug(
                    session, "default-oidc",
                )
                if existing is None:
                    await idp_provider_repo.create_provider(
                        session,
                        slug="default-oidc",
                        display_name="Default OIDC (from env)",
                        kind="oidc",
                        settings={
                            "issuer": env_oidc.issuer,
                            "client_id": env_oidc.client_id,
                            "client_secret": env_oidc.client_secret,
                            "redirect_uri": env_oidc.redirect_uri,
                            "scopes": env_oidc.scopes,
                            "default_next": env_oidc.default_next,
                        },
                        claim_mapping={},
                        linking_policy="strict",
                        button_label="Sign in with OIDC",
                    )
                    await session.commit()
                    logger.info("Seeded default-oidc provider from env.")
            # SAML
            if SAML_AVAILABLE and load_env_saml_settings is not None:
                env_saml = load_env_saml_settings()
                if env_saml is not None:
                    existing = await idp_provider_repo.get_provider_by_slug(
                        session, "default-saml2",
                    )
                    if existing is None:
                        await idp_provider_repo.create_provider(
                            session,
                            slug="default-saml2",
                            display_name="Default SAML (from env)",
                            kind="saml2",
                            settings={
                                "sp_entity_id": env_saml.sp_entity_id,
                                "sp_acs_url": env_saml.sp_acs_url,
                                "sp_slo_url": env_saml.sp_slo_url,
                                "idp_entity_id": env_saml.idp_entity_id,
                                "idp_sso_url": env_saml.idp_sso_url,
                                "idp_slo_url": env_saml.idp_slo_url,
                                "idp_x509_cert": env_saml.idp_x509_cert,
                                "sp_x509_cert": env_saml.sp_x509_cert,
                                "sp_private_key": env_saml.sp_private_key,
                                "name_id_format": env_saml.name_id_format,
                                "default_next": env_saml.default_next,
                            },
                            claim_mapping={},
                            linking_policy="strict",
                            button_label="Sign in with SAML",
                        )
                        await session.commit()
                        logger.info("Seeded default-saml2 provider from env.")
            # Custom (dev only)
            from backend.auth_service.core.config import (
                AUTH_CUSTOM_PROVIDER_ENABLED, ENV,
            )
            if AUTH_CUSTOM_PROVIDER_ENABLED:
                existing = await idp_provider_repo.get_provider_by_slug(
                    session, "default-custom",
                )
                if existing is None:
                    await idp_provider_repo.create_provider(
                        session,
                        slug="default-custom",
                        display_name=f"Dev Login (mock) [{ENV}]",
                        kind="custom",
                        settings={},
                        claim_mapping={},
                        linking_policy="strict",
                        button_label="Dev Login",
                    )
                    await session.commit()
                    logger.info("Seeded default-custom provider (dev).")

    try:
        await _seed_provider_from_env()
    except Exception as exc:  # noqa: BLE001 — seeding must not block boot
        logger.warning("Provider seeding failed (continuing): %s", exc)

    async def _emit_user_event(session, event_type: str, payload: dict) -> None:
        await user_repo.create_outbox_event(session, event_type=event_type, payload=payload)

    # RBAC Phase 1: resolve permission claims at login/refresh and embed
    # them in the access JWT. The auth service forwards the dict
    # opaquely; the FastAPI ``requires(...)`` dependency reads it back.
    from backend.app.services import permission_service
    from backend.app.services.revocation_service import get_revocation_service

    async def _resolve_claims(session, user_id: str) -> dict:
        claims = await permission_service.resolve(session, user_id)
        # Record the freshly-minted sid in the user→sids reverse index
        # so revoke_all_user_sessions can kill every live session on
        # suspend / deprovision / role change. Best-effort: a Redis
        # outage must not block login (requires() applies its own
        # fail policy on the read side).
        #
        # The same write carries the resolved workspace grants, and it is
        # the ONLY place they are written: they grow ~200 bytes of cookie
        # per workspace binding, and a cookie over 4096 bytes is discarded
        # by the browser without an error, so the token cannot carry them
        # and no longer offers the option. A failure here therefore costs
        # the user their workspace permissions until the read path
        # re-resolves from Postgres — which is why it is logged rather
        # than passed over.
        try:
            await get_revocation_service().record_session(
                user_id, claims.sid, claims=claims.to_session_dict(),
            )
        except Exception as exc:  # noqa: BLE001 — recording is best-effort
            logger.warning(
                "Session-index record failed (user=%s): %s", user_id, exc
            )
        # ``to_jwt_dict`` cannot carry the per-workspace grants — there is
        # no option for it to. They go to the store above, and the token
        # keeps only ``sid`` and the bounded global half, so the access
        # cookie is O(1) in tenant size rather than growing ~200 bytes per
        # workspace binding toward a limit the browser enforces silently.
        return claims.to_jwt_dict()

    # Phase 3: inject the group->target reconciler (now handles both
    # role_binding and group_membership target types). New signature
    # accepts provider_id so per-IdP mapping scoping works.
    async def _reconcile_sso_targets(
        session, *, user_id: str, idp_groups: list[str],
        provider_id=None,
    ) -> dict:
        return await permission_service.reconcile_sso_targets(
            session, user_id=user_id, idp_groups=idp_groups,
            provider_id=provider_id,
        )

    async def _preview_sso_targets(
        session, *, idp_groups: list[str], provider_id=None,
    ) -> dict:
        """Which mappings a dry-run's groups would match. Read-only
        sibling of ``_reconcile_sso_targets`` — the same lookup, without
        granting anything."""
        from backend.app.db.repositories import idp_group_mapping_repo
        mappings = await idp_group_mapping_repo.list_active_for_groups(
            session, provider_id=provider_id, idp_groups=idp_groups,
        )
        return {
            "matched": [
                {"idp_group": m.idp_group, "target_type": m.target_type,
                 "role_name": m.role_name, "group_id": m.target_group_id,
                 "scope_type": m.scope_type, "scope_id": m.scope_id}
                for m in mappings
            ],
            "unmatched_groups": sorted(
                set(idp_groups) - {m.idp_group for m in mappings}
            ),
        }

    # Phase 2.E: inject the session-killer (RevocationService). Called
    # by the auth service when an enterprise IdP withdraws a session on a
    # liveness check — the corporate side ended it, so every live access
    # token the user holds, in every browser, bounces to the IdP. A
    # session reaching its OWN time limit (the daily re-auth ceiling, a
    # corporate token's expiry) ends only that session.
    async def _kill_user_sessions(user_id: str) -> None:
        await get_revocation_service().revoke_all_user_sessions(user_id)

    # Sign-out's narrow counterpart: tombstone ONE session. Logout must
    # end the access token the caller is holding — ``get_current_user``
    # gates on the ``sid``, not on the refresh family — without touching
    # the same user's sessions in other browsers.
    async def _revoke_one_session(sid: str) -> None:
        await get_revocation_service().revoke_session(sid)

    # And the question both of those answer: is this sid tombstoned? Read
    # by /auth/me and /auth/csrf, so the page is never told it is signed
    # in by a session every other request refuses.
    async def _is_session_revoked(sid: str) -> bool:
        return await get_revocation_service().is_revoked(sid)

    # Phase 4: inject the platform SSO posture provider. The
    # ``auth_service`` stays free of ``backend.app.*`` imports —
    # the loader closure does the DB hit; the service only sees a
    # cached snapshot.
    from backend.app.db.repositories import (
        app_auth_config_repo as _app_auth_config_repo,
        user_identity_repo as _user_identity_repo,
    )
    from backend.auth_service.app_auth_config import (
        AuthConfigSnapshot,
        CachedAuthConfigProvider,
    )

    async def _load_auth_config() -> AuthConfigSnapshot:
        async with get_async_session() as session:
            snap = await _app_auth_config_repo.get_snapshot(session)
        outage = await _read_sso_outage(snap.sso_enabled)
        return AuthConfigSnapshot(
            sso_enabled=snap.sso_enabled,
            allow_local_login=snap.allow_local_login,
            allow_jit_provisioning=snap.allow_jit_provisioning,
            # Every field the admin can toggle has to cross this seam by
            # name. This one was forgotten, and the dataclass default
            # (False) silently won at runtime — the admin page showed
            # email-first ON while the login page never led with email.
            email_first_login=snap.email_first_login,
            password_fallback_until=snap.password_fallback_until,
            sso_outage_slugs=outage[0],
            sso_outage_since=outage[1],
            version=snap.version,
            updated_at=snap.updated_at,
        )

    async def _read_sso_outage(sso_enabled: bool):
        """Confirmed-down connections, read after the posture in a session
        of its own; a failed read means "no outage" and never fails the
        posture read, whose failsafe opens passwords."""
        if not sso_enabled:
            return (), None
        from backend.app.services.idp_reachability import read_confirmed_outage
        return await read_confirmed_outage(get_async_session)

    _auth_config_provider = CachedAuthConfigProvider(_load_auth_config)

    # Asked while passwords are off and an SSO outage is confirmed — Super
    # Admins may then sign in with a password to support everyone else —
    # and when a connection below verified would link itself to an existing
    # account, which is never a Super Admin's. Read-only, on the caller's
    # session — it runs before anyone has proved who they are, so it must
    # have no side effects.
    async def _is_super_admin(session, user_id: str) -> bool:
        from backend.app.db.repositories import binding_repo
        return user_id in await binding_repo.super_admin_user_ids(session)

    async def _fetch_avatar_image(
        url: str, *, provider_id: str | None = None,
    ) -> tuple[bytes, str]:
        """Download a provider-asserted profile picture, guarded.

        The destination must be listed: an external image host needs an
        entry on the avatar image hosts list (Settings tab), a private
        one an entry on the internal-gateways list — either list admits
        it, and with both silent on a host the fetch is refused by name.
        The outbound module supplies the bounded, re-checked redirect
        follow, the streaming size cap and the raster-type check.

        ``provider_id`` names the connection whose sign-in asked for the
        image, so its own TLS posture applies: a row whose
        ``tls_verify`` opt-out is on has its avatar fetched the same way
        its gateway legs are called. Everything else — no id, an
        unresolvable row, the flag absent — verifies as the deployment
        does (the CA bundle, else the system store).
        """
        from backend.auth_service.providers.outbound import fetch_image

        verify: bool | None = None
        if provider_id:
            try:
                snap = await _registry.get_snapshot(
                    provider_id, allow_draft=True,
                )
                verify = _avatar_tls_override(snap.settings)
            except Exception as exc:  # noqa: BLE001
                # Fails to VERIFYING: an unresolvable row must not turn
                # verification off.
                logger.debug(
                    "Avatar fetch could not resolve provider %s (%s); "
                    "verifying TLS as the deployment does.",
                    provider_id, exc,
                )

        gateway_keys = await _allowed_backchannel_hosts()
        try:
            async with get_async_session() as session:
                avatar_keys = await backchannel_host_repo.allowed_host_keys(
                    session, purpose="avatar",
                )
        except Exception as exc:  # noqa: BLE001
            # Fails closed, like the gateway list: an unreadable list
            # refuses external hosts rather than opening the door.
            logger.warning(
                "Avatar host allowlist unreadable (%s); refusing external "
                "avatar hosts until it can be read.", exc,
            )
            avatar_keys = frozenset()
        permitted = gateway_keys | avatar_keys
        return await fetch_image(
            url, timeout=5.0,
            allow_hosts=permitted,
            require_hosts=permitted,
            verify=verify,
        )

    # API keys: the per-request lookup, what a key may do (the owner's
    # authority narrowed to the key, cached briefly and dropped whenever the
    # owner's sessions are ended), and the record of keys refused.
    from backend.app.db.repositories import api_key_repo as _api_key_repo
    from backend.app.services import api_key_service as _api_key_service

    _app.state.identity_service = LocalIdentityService(
        session_factory=get_async_session,
        user_repo=user_repo,
        user_identity_repo=_user_identity_repo,
        refresh_store_factory=make_refresh_store,
        outbox_emit=_emit_user_event,
        email_domain_resolver=_resolve_email_domain,
        assertion_recorder=idp_provider_repo.record_last_assertion,
        claims_resolver=_resolve_claims,
        sso_role_reconciler=_reconcile_sso_targets,
        sso_role_preview=_preview_sso_targets,
        session_killer=_kill_user_sessions,
        session_revoker=_revoke_one_session,
        revocation_checker=_is_session_revoked,
        super_admin_checker=_is_super_admin,
        auth_config_provider=_auth_config_provider,
        avatar_fetcher=_fetch_avatar_image,
        api_key_repo=_api_key_repo,
        api_key_claims_resolver=_api_key_service.claims_for_key,
        api_key_rejection_hook=_api_key_service.record_rejection,
    )
    # Refuse to serve without a signing secret. This used to happen as a
    # side effect of importing the auth config, which made the secret a
    # precondition for importing anything that transitively touched it —
    # including the aggregation control plane, which holds no keys and
    # signs nothing. The check belongs to the processes that mint and
    # verify tokens, so it is made here, by name, rather than inherited
    # by every module in the import graph.
    _auth_config.assert_signing_secret()
    _assert_session_config_coherent()
    # Imported here, like the checks above it: this module must stay
    # importable by processes that hold no keys and enforce nothing.
    from backend.app.auth.dependencies import (
        assert_rbac_enforcement_intact,
    )
    assert_rbac_enforcement_intact()
    logger.info("Auth service initialised (provider=local, rbac_claims=on)")

    # 5. Wire up the aggregation service (role-gated)
    from .runtime.role import current_role, runs_scheduler, runs_recovery
    role = current_role()

    # Proxy mode: when AGGREGATION_PROXY_ENABLED=true, the viz-service
    # does NOT instantiate any aggregation objects locally. All 13
    # aggregation endpoints are proxied to the Control Plane (port 8091).
    # No dispatcher, no worker, no scheduler, no recovery.
    aggregation_proxy_enabled = os.getenv(
        "AGGREGATION_PROXY_ENABLED", "false"
    ).lower() == "true"

    # WS1.2: the aggregation state-sync consumer (events stream ->
    # public.workspace_data_sources + aggregated-cache invalidation) is
    # OWNED BY THE CONTROL PLANE, never the web tier. It previously ran as
    # a Redis Pub/Sub subscriber inside EVERY web replica, so N replicas
    # each re-applied the same row write and contended on it (and a stale
    # gate once left a graph showing status=none while it actually held
    # 1,840 rollups). A stream + consumer group now delivers each event to
    # exactly ONE consumer in the control plane
    # (services/aggregation/controlplane.py + event_listener.py). The web
    # tier is stateless and deliberately does not start this loop — the
    # code path is removed, not merely gated, so it cannot come back by
    # config accident.

    if aggregation_proxy_enabled:
        logger.info(
            "Aggregation: proxy mode enabled — all endpoints forwarded to %s",
            os.getenv("AGGREGATION_SERVICE_URL", "http://localhost:8091"),
        )
    else:
        try:
            from .services.aggregation import (
                AggregationService, AggregationWorker,
                InProcessDispatcher, AggregationScheduler,
            )
            from .services.aggregation.dispatcher import PostgresDispatcher
            from .runtime.role import runs_worker

            # Choose dispatcher based on role + dispatch mode.
            # - redis:     RedisStreamDispatcher  (production — workers consume via XREADGROUP)
            # - postgres:  PostgresDispatcher     (legacy — workers consume via LISTEN/NOTIFY)
            # - dual:      DualDispatcher         (migration — writes to both Redis + Postgres)
            # - inprocess: InProcessDispatcher    (dev — all-in-one single process)
            # - auto:      auto-detect from SYNODIC_ROLE + REDIS_URL presence
            dispatch_mode = os.getenv("AGGREGATION_DISPATCH_MODE", "auto")

            if dispatch_mode == "redis":
                from .services.aggregation.redis_client import get_redis
                from .services.aggregation.dispatcher import RedisStreamDispatcher
                agg_dispatcher = RedisStreamDispatcher(get_redis())
                logger.info("Aggregation dispatch: RedisStreamDispatcher (workers consume via Redis Streams)")
            elif dispatch_mode == "dual":
                from .services.aggregation.redis_client import get_redis
                from .services.aggregation.dispatcher import RedisStreamDispatcher, DualDispatcher
                agg_dispatcher = DualDispatcher(
                    postgres_dispatcher=PostgresDispatcher(get_jobs_session),
                    redis_dispatcher=RedisStreamDispatcher(get_redis()),
                )
                logger.info("Aggregation dispatch: DualDispatcher (Redis + Postgres for zero-downtime migration)")
            elif dispatch_mode == "postgres":
                agg_dispatcher = PostgresDispatcher(get_jobs_session)
                logger.info("Aggregation dispatch: PostgresDispatcher (legacy standalone worker)")
            elif dispatch_mode == "auto":
                # Auto-detect. Aggregation EXECUTION belongs to the
                # dedicated worker service — whenever a job bus exists
                # (REDIS_URL), dispatch to the stream regardless of this
                # process's role. The previous role-based branch put
                # dev-role processes on InProcessDispatcher even when a
                # worker fleet was consuming the stream, so UI-triggered
                # jobs silently executed inside the viz-service.
                if os.getenv("REDIS_URL"):
                    from .services.aggregation.redis_client import get_redis
                    from .services.aggregation.dispatcher import RedisStreamDispatcher
                    agg_dispatcher = RedisStreamDispatcher(get_redis())
                    logger.info("Aggregation dispatch: RedisStreamDispatcher (auto-detected from REDIS_URL)")
                elif not runs_worker():
                    agg_dispatcher = PostgresDispatcher(get_jobs_session)
                    logger.info("Aggregation dispatch: PostgresDispatcher (auto — no REDIS_URL)")
                else:
                    agg_worker = AggregationWorker(
                        get_jobs_session, provider_manager,
                        worker_id=f"inprocess-{socket.gethostname()}",
                    )
                    agg_dispatcher = InProcessDispatcher(agg_worker)
                    logger.info("Aggregation dispatch: InProcessDispatcher (auto — worker role)")
            elif os.getenv("REDIS_URL"):
                # inprocess (or unknown) REQUESTED, but a job bus exists.
                # Aggregation execution belongs to the worker service —
                # in-process execution inside the viz-service is what
                # caused invisible shadow runs contending on the graph
                # lease, and a stale env (container restarted without
                # being recreated) kept re-selecting it. With REDIS_URL
                # present, the stream ALWAYS wins.
                from .services.aggregation.redis_client import get_redis
                from .services.aggregation.dispatcher import RedisStreamDispatcher
                agg_dispatcher = RedisStreamDispatcher(get_redis())
                logger.warning(
                    "Aggregation dispatch: AGGREGATION_DISPATCH_MODE=%s "
                    "requested but REDIS_URL is set — dispatching to the "
                    "Redis stream instead (in-process execution in this "
                    "process is disabled whenever a job bus exists; run "
                    "the dedicated worker: python -m "
                    "backend.app.services.aggregation).", dispatch_mode,
                )
            else:
                # inprocess with NO job bus — true single-process dev.
                # worker_id attribution makes the execution location visible
                # in the job detail UI instead of a blank Worker cell.
                agg_worker = AggregationWorker(
                    get_jobs_session, provider_manager,
                    worker_id=f"inprocess-{socket.gethostname()}",
                )
                agg_dispatcher = InProcessDispatcher(agg_worker)
                logger.warning(
                    "Aggregation dispatch: InProcessDispatcher — jobs will "
                    "execute INSIDE this process (no REDIS_URL, so no "
                    "worker fleet can exist)."
                )

            # Get ontology service reference for monolith-mode resolution.
            #
            # The aggregation worker's ontology resolution path needs a
            # long-lived OntologyService (no per-request session to
            # bind to). Until the SQLAlchemyOntologyRepository was
            # taught to accept a session_factory, this passed
            # ``SQLAlchemyOntologyRepository(None)`` with a comment
            # promising "session injected per-call" — but that mechanism
            # didn't exist, so every aggregation lookup raised
            # ``AttributeError: 'NoneType' object has no attribute
            # 'execute'`` and silently fell back to a DB-only path.
            #
            # Now: the repo's ``_scope()`` opens a fresh JOBS-pool session
            # via the factory for each call. Aggregation resolution
            # works without falling back, and a stale-session bug in one
            # query can't poison the next.
            ontology_svc = None
            try:
                from .ontology.adapters.sqlalchemy_repo import SQLAlchemyOntologyRepository
                from .ontology.service import LocalOntologyService
                ontology_svc = LocalOntologyService(
                    SQLAlchemyOntologyRepository(
                        session_factory=get_jobs_session,
                    )
                )
            except Exception:
                logger.warning("Ontology service not available for aggregation — will use DB fallback")

            agg_service = AggregationService(
                dispatcher=agg_dispatcher,
                registry=provider_manager,
                session_factory=get_jobs_session,
                ontology_service=ontology_svc,
            )

            # Register as app state for endpoint access
            _app.state.aggregation_service = agg_service
            # Process-wide handle for non-HTTP callers (read-path backfill
            # triggers a REAL job instead of shadow in-process work).
            from .services.aggregation.service import set_active_service
            set_active_service(agg_service)

            # Recovery and scheduler only run on control-plane / dev roles.
            # Web tier never starts background tasks — it is fully stateless.
            if runs_recovery():
                recovered = await agg_service.recover_interrupted_jobs()
                if recovered:
                    logger.info("Recovered %d interrupted aggregation jobs", recovered)

            from .services.aggregation.redis_client import get_redis as _get_redis_for_recon
            try:
                _recon_redis = _get_redis_for_recon()
            except Exception:
                _recon_redis = None

            if runs_scheduler():
                # With the job-bus Redis in hand the scheduler's coarse
                # mark-failed watchdog stands down — the lock-aware
                # reconciler below owns liveness.
                agg_scheduler = AggregationScheduler(
                    get_jobs_session, provider_manager,
                    redis_client=_recon_redis,
                )
                asyncio.create_task(agg_scheduler.start())
                logger.info("Aggregation scheduler started")

                # Reconciliation sweep — detects a wiped/shrunk :AGGREGATED
                # overlay, a never-built source, or raw-count drift from the
                # stats service's cached counts, and queues a rebuild. Takes
                # no provider registry by construction: it never touches the
                # graph. Same runs_scheduler() gate as the scheduler above.
                from .services.aggregation.reconcile_sweeper import (
                    run_reconcile_sweeper,
                )
                _app.state._recon_sweeper_shutdown = asyncio.Event()
                _app.state._recon_sweeper_task = asyncio.create_task(
                    run_reconcile_sweeper(
                        get_jobs_session,
                        _app.state._recon_sweeper_shutdown,
                    ),
                    name="aggregation-reconcile-sweeper",
                )
                logger.info("Reconciliation sweeper started")

                # Probe scheduler — enqueues the constant-time counts reads
                # the sweep above depends on. Without it the sweep is only as
                # timely as the stats service's 900s poll, because refreshing
                # those counts otherwise means two full graph scans. Decides
                # which sources and when; the stats service executes.
                from .services.aggregation.probe_scheduler import (
                    run_probe_scheduler,
                )
                _app.state._probe_sched_shutdown = asyncio.Event()
                _app.state._probe_sched_task = asyncio.create_task(
                    run_probe_scheduler(
                        get_jobs_session,
                        _app.state._probe_sched_shutdown,
                    ),
                    name="aggregation-probe-scheduler",
                )
                logger.info("Probe scheduler started")

            # Stuck-job reconciler — runs wherever the aggregation worker
            # lives. Lock-aware: the per-job exec lock is the liveness
            # signal, so a job whose executor died (lock expired) is
            # AUTO-RESUMED by re-dispatch (single-active is guaranteed by
            # the lock), capped to avoid poison loops; a cancelled job is
            # marked cancelled. Falls back to staleness→failed if Redis is
            # unavailable.
            from .services.aggregation.reconciler import run_reconciler
            _app.state._reconciler_shutdown = asyncio.Event()
            _app.state._reconciler_task = asyncio.create_task(
                run_reconciler(
                    get_jobs_session, _app.state._reconciler_shutdown, _recon_redis,
                ),
                name="aggregation-stuck-job-reconciler",
            )
            logger.info("Stuck-job reconciler started")

            # Cross-process cancel bridge. The web tier subscribes so
            # InProcessDispatcher-hosted jobs get cancelled instantly;
            # cancel broadcasts to OTHER processes (insights workers,
            # standalone aggregation workers) reach those processes via
            # their own CancelListeners.
            from .services.aggregation.cancel import CancelListener
            from .services.aggregation.redis_client import get_redis as _get_redis_for_cancel
            try:
                # P2.7 — pass the factory, NOT an eagerly-constructed
                # client. If Redis is down at startup, the factory call
                # inside _run_loop raises, the loop's existing reconnect
                # logic handles it, and the listener auto-recovers when
                # Redis comes back. Without this, a startup-time Redis
                # outage permanently disables the cancel bridge until
                # the next service restart.
                _app.state._cancel_listener = CancelListener(
                    redis_factory=_get_redis_for_cancel,
                )
                await _app.state._cancel_listener.start()
            except Exception as exc:
                logger.warning(
                    "Cancel listener failed to start (cancels will fall back "
                    "to local + direct DB write only): %s", exc,
                )
                _app.state._cancel_listener = None

            logger.info("Aggregation service started (role=%s)", role.value)
        except Exception as exc:
            logger.warning("Aggregation service startup warning: %s", exc)

    # Cross-process provider invalidation: an admin edit lands in ONE replica, but
    # every other web pod (and both workers) caches provider config + graph clients.
    # Nothing self-heals that — after a repoint the OLD host usually still answers,
    # so warmup never sees a failure — so they'd keep writing to the old instance
    # until restart. Best-effort: a bus outage must never fail an admin edit.
    try:
        from .providers.invalidation_bus import ProviderInvalidationListener

        _app.state._provider_invalidation_listener = ProviderInvalidationListener(
            provider_manager=provider_manager,
        )
        await _app.state._provider_invalidation_listener.start()
    except Exception as exc:
        logger.warning(
            "Provider invalidation listener failed to start — a provider edit in "
            "another replica will not be picked up here until restart: %s", exc,
        )
        _app.state._provider_invalidation_listener = None

    # Background provider warmup loop — the single source of provider
    # health observability. The loop probes each registered provider via
    # preflight() in round-robin and updates ``app.state.provider_warmup_cache``
    # so that EVERY status / health endpoint can read state from memory
    # instead of triggering live outbound work on the request path. With
    # this loop in place, hosting 1 or 100 providers — any number of
    # them unreachable — never affects the request path.
    _app.state._warmup_shutdown = asyncio.Event()
    try:
        from .providers.warmup import start_provider_warmup

        # One shared starter (also used by the aggregation worker, which owns its
        # OWN ProviderManager): probe → record_probe_success/failure, which
        # force-closes breakers and evicts stale pools when a provider recovers.
        _tasks = await start_provider_warmup(
            provider_manager, shutdown_event=_app.state._warmup_shutdown,
        )
        _app.state._warmup_initial_pass_task = _tasks[0]
        _app.state._warmup_task = _tasks[-1]
        logger.info("Provider warmup supervisor + initial fast-pass scheduled")
    except Exception as exc:
        logger.warning(
            "Provider warmup loop failed to start: %s — status endpoints "
            "will fall back to in-memory breaker state only", exc,
        )
        _app.state._warmup_task = None

    # P2.1 — start the permanent DB health loop. Unlike the bootstrap-
    # failure-only ``_degraded_recovery_loop``, this runs continuously
    # so a steady-state Postgres outage flips ``app.state.degraded`` and
    # the FE banner gets a structured signal.
    _app.state._db_health_task = asyncio.create_task(
        _db_health_loop(_app), name="db-health-loop",
    )

    # P3.1 — event-loop lag canary. Detects sync code blocking the loop
    # (the failure mode that produced the original 5-min freeze). Stats
    # are read by /health/deps and exposed via metrics. Running this
    # task is the single most-valuable diagnostic for "app frozen"
    # incidents.
    from .observability.event_loop_monitor import (
        EventLoopLagStats,
        run_event_loop_monitor,
        start_wedge_watchdog,
    )
    _app.state.event_loop_lag_stats = EventLoopLagStats()
    _app.state._event_loop_shutdown = asyncio.Event()
    _app.state._event_loop_task = asyncio.create_task(
        run_event_loop_monitor(
            stats=_app.state.event_loop_lag_stats,
            shutdown=_app.state._event_loop_shutdown,
        ),
        name="event-loop-monitor",
    )
    # WS1.4: a separate OS thread that dumps ALL thread stacks (faulthandler)
    # when the loop stops ticking — capturing the exact frame wedging the loop,
    # which the in-loop monitor cannot. Daemon; exits when shutdown is set.
    _app.state._wedge_watchdog = start_wedge_watchdog(
        _app.state._event_loop_shutdown.is_set,
    )

    # Versioning worker lanes (in-process; dev only). Everywhere else the
    # standalone `python -m backend.app.services.versioning` runs them: a web
    # process never runs jobs. Gated by GRAPHVER_PROJECTION_INPROCESS AND
    # SYNODIC_ROLE=dev; never blocks boot.
    _app.state._versioning_worker = None
    _app.state._versioning_worker_task = None
    try:
        from .services.versioning import config as _vcfg
        from .runtime.role import SynodicRole, current_role
        if _vcfg.PROJECTION_INPROCESS and current_role() != SynodicRole.DEV:
            # A web pod running jobs shares its CPU, memory and event loop with every
            # interactive request, and loses the job to its next restart.
            logger.error(
                "GRAPHVER_PROJECTION_INPROCESS=1 is ignored: versioning worker lanes run "
                "in the web process only when SYNODIC_ROLE=dev (this is %s). Deploy the "
                "versioning worker, or nothing projects and no job runs.",
                current_role().value,
            )
        elif _vcfg.PROJECTION_INPROCESS:
            from .services.versioning.job_lease import LeaseKeeper, running_keeper
            from .services.versioning.projection import FalkorProjector
            from .providers.falkor_graph_registry import make_registry_graph_factory
            from .services.versioning.worker import build_worker
            from .services.projection_target import (
                make_rollup_rebuild_hook,
                after_projection,
                repair_projection_target,
                resolve_aggregation_edge_types,
            )
            from .providers.eviction_budget import make_registry_budget_resolver
            from .api.v1.endpoints.versioning import get_import_export_service
            _vw = build_worker(
                # Self-heal the projection target on every worker-driven projection, the same way the
                # interactive project_now path does — else a worker-only graph projects into an orphan
                # gv_<id> the canvas never reads and merged main never surfaces.
                # edge_types_resolver + on_rollups_stale keep :AGGREGATED rollups consistent
                # automatically: incremental per projected window; a scoped rebuild is queued when a
                # full seed wiped them or a containment move exceeded the bounded-recount cap.
                # Provider-aware graph routing: each graph projects into its pinned
                # provider instance (registry host/port/creds) so raw edges land on
                # the same FalkorDB the per-provider read path + aggregation worker
                # use; env instance is the default/fallback.
                FalkorProjector(
                    make_registry_graph_factory(), target_resolver=repair_projection_target,
                    edge_types_resolver=resolve_aggregation_edge_types,
                    on_rollups_stale=make_rollup_rebuild_hook(
                        lambda: getattr(_app.state, "aggregation_service", None)),
                    on_projected=after_projection,
                ),
                make_registry_graph_factory(),
                lanes=_vcfg.worker_lanes(),
                # Import, export and publish jobs the API queues run here too, in dev.
                import_export=get_import_export_service,
                # Per-provider eviction budgets come from the provider registry
                # (env GRAPHVER_FALKOR_* as fallback); the loop no-ops until a
                # provider's falkorMaxResident is set.
                evict_budget=make_registry_budget_resolver(),
            )
            # Job leases renewed off the event loop. A dev server is never exited on a
            # wedged loop (exit_on_wedge=False): its leases just stop being renewed.
            if running_keeper() is None:
                LeaseKeeper(exit_on_wedge=False).start()
            _app.state._versioning_worker = _vw
            _app.state._versioning_worker_task = asyncio.create_task(
                _vw.run(), name="versioning-projection-worker",
            )
            logger.info("In-process versioning worker lanes started")
        else:
            # R-M4: make the delegated-projection topology observable — with
            # INPROCESS=0 the reconciling poll-loop backstop runs ONLY in the
            # standalone versioning-worker. If that deployment is absent or
            # crash-looping, deferred/lagging projections never catch up.
            logger.info(
                "In-process versioning projection is OFF "
                "(GRAPHVER_PROJECTION_INPROCESS=0) — projection delegated to the "
                "standalone versioning-worker; ensure that deployment is running."
            )
    except Exception as exc:
        logger.warning("Versioning projection worker not started: %s", exc)

    # Phase 0 — outbox relay → append-only auth_audit_log. In a split
    # deployment the aggregation control plane runs it, with the retention
    # sweeps and the analytics warmer below (see
    # ``services/aggregation/controlplane.py``); this process starts them
    # only as a dev monolith, so web replicas don't each run them. Every
    # pass claims an advisory lock either way.
    _app.state._outbox_relay_shutdown = asyncio.Event()
    _app.state._outbox_relay_task = None
    if runs_scheduler():
        from .services.outbox_relay import run_relay as _run_outbox_relay
        _app.state._outbox_relay_task = asyncio.create_task(
            _run_outbox_relay(
                get_jobs_session,
                _app.state._outbox_relay_shutdown,
            ),
            name="outbox-relay",
        )

    # Refresh-token revocation sweep. Same owner as the relay: the table
    # is shared, so three web replicas sweeping it would only contend for
    # the same rows.
    _app.state._refresh_gc_shutdown = asyncio.Event()
    _app.state._refresh_gc_task = None
    if runs_scheduler():
        from .services.refresh_token_gc import run_sweeper as _run_refresh_gc
        _app.state._refresh_gc_task = asyncio.create_task(
            _run_refresh_gc(
                get_jobs_session,
                _app.state._refresh_gc_shutdown,
            ),
            name="refresh-token-gc",
        )

    # Member-set sweep: sets nobody moves on or reads are expired and deleted in batches.
    # Same owner role; a lock per pass.
    _app.state._member_set_gc_shutdown = asyncio.Event()
    _app.state._member_set_gc_task = None
    if runs_scheduler():
        from .services.member_sets.sweeper import run_sweeper as _run_member_set_gc
        _app.state._member_set_gc_task = asyncio.create_task(
            _run_member_set_gc(
                get_jobs_session,
                _app.state._member_set_gc_shutdown,
            ),
            name="member-set-gc",
        )

    # API key expiry reminders: a week ahead, once per key. Same owner role,
    # and a lock per pass, so replicas never send the same reminder twice.
    _app.state._api_key_housekeeping_shutdown = asyncio.Event()
    _app.state._api_key_housekeeping_task = None
    if runs_scheduler():
        from .services.api_key_housekeeping import run_sweeper as _run_api_key_housekeeping
        _app.state._api_key_housekeeping_task = asyncio.create_task(
            _run_api_key_housekeeping(
                get_jobs_session,
                _app.state._api_key_housekeeping_shutdown,
            ),
            name="api-key-housekeeping",
        )

    # Access reminders: time-limited access about to end, requests nobody has
    # answered, access reviews past due. Same owner role, a lock per pass.
    _app.state._access_housekeeping_shutdown = asyncio.Event()
    _app.state._access_housekeeping_task = None
    if runs_scheduler():
        from .services.access_housekeeping import run_sweeper as _run_access_housekeeping
        _app.state._access_housekeeping_task = asyncio.create_task(
            _run_access_housekeeping(
                get_jobs_session,
                _app.state._access_housekeeping_shutdown,
            ),
            name="access-housekeeping",
        )

    # Conversations: watcher notices of new questions, reminders when nobody answers,
    # retention and archiving. Same owner role, a lock per transaction.
    _app.state._discussions_housekeeping_shutdown = asyncio.Event()
    _app.state._discussions_housekeeping_task = None
    if runs_scheduler():
        from .services.discussions.housekeeping import run_sweeper as _run_discussions_housekeeping
        _app.state._discussions_housekeeping_task = asyncio.create_task(
            _run_discussions_housekeeping(
                get_jobs_session,
                _app.state._discussions_housekeeping_shutdown,
            ),
            name="discussions-housekeeping",
        )

    # Product-event retention sweep. ``product_events`` now takes a row per
    # view open, lineage trace and graph search, so it grows with usage and
    # needs a horizon. Same owner role, same reason.
    _app.state._product_event_gc_shutdown = asyncio.Event()
    _app.state._product_event_gc_task = None
    if runs_scheduler():
        from .services.product_event_gc import run_sweeper as _run_product_event_gc
        _app.state._product_event_gc_task = asyncio.create_task(
            _run_product_event_gc(
                get_jobs_session,
                _app.state._product_event_gc_shutdown,
            ),
            name="product-event-gc",
        )

    # Activity retention sweep: the ledger and the relayed outbox kept to
    # ACTIVITY_RETENTION_DAYS. Same owner role, same reason.
    _app.state._activity_retention_shutdown = asyncio.Event()
    _app.state._activity_retention_task = None
    if runs_scheduler():
        from .services.activity_retention import run_sweeper as _run_activity_retention
        _app.state._activity_retention_task = asyncio.create_task(
            _run_activity_retention(
                get_jobs_session,
                _app.state._activity_retention_shutdown,
            ),
            name="activity-retention",
        )

    # Analytics warmer — precomputes the standard windows so no reader ever
    # pays for an aggregation. Same owner role: one replica warming the shared
    # Redis copy, not three racing to warm it. Purely an optimisation; the
    # endpoints fall back to read-through if this never runs.
    _app.state._analytics_warmer_shutdown = asyncio.Event()
    _app.state._analytics_warmer_task = None
    if runs_scheduler():
        from .services.analytics_warmer import run_warmer as _run_analytics_warmer
        _app.state._analytics_warmer_task = asyncio.create_task(
            _run_analytics_warmer(
                get_jobs_session,
                _app.state._analytics_warmer_shutdown,
            ),
            name="analytics-warmer",
        )

    # People indexer — backfills People analytics' join and first/last-activity
    # index from history, and attributes usage signals to workspaces, then keeps
    # both current. Same owner role; nothing on a request path waits for it.
    _app.state._people_indexer_shutdown = asyncio.Event()
    _app.state._people_indexer_task = None
    if runs_scheduler():
        from .services.people_activity_indexer import run_indexer as _run_people_indexer
        _app.state._people_indexer_task = asyncio.create_task(
            _run_people_indexer(
                get_jobs_session,
                _app.state._people_indexer_shutdown,
            ),
            name="people-indexer",
        )

    # IdP reachability → idp_provider_reachability, the evidence the
    # automatic password fallback and the SSO session ride-through act on
    # (see ``services/idp_reachability.py``). Same owner role as the relay:
    # one prober for the deployment, an advisory lock per pass, so each
    # outage is detected — and audited — once.
    _app.state._idp_reachability_shutdown = asyncio.Event()
    _app.state._idp_reachability_task = None
    if runs_scheduler():
        from .services.idp_reachability import run_idp_reachability_loop
        _app.state._idp_reachability_task = asyncio.create_task(
            run_idp_reachability_loop(
                get_jobs_session,
                _app.state._idp_reachability_shutdown,
            ),
            name="idp-reachability",
        )

    # IdP health sweep → app.state.idp_health_cache, read by the cache-only
    # GET /admin/idp-providers/status. Runs in every process that serves the
    # API, because the cache lives in this process: gated on the scheduler
    # role, as it was, web replicas — every container deployment — always
    # answered with an empty status. One discovery or metadata fetch per
    # provider every fifteen minutes; back-channel providers are not
    # contacted at all (see ``services/idp_health.py``).
    _app.state.idp_health_cache = {}
    _app.state._idp_health_shutdown = asyncio.Event()
    from .services.idp_health import run_idp_health_loop
    _app.state._idp_health_task = asyncio.create_task(
        run_idp_health_loop(
            get_jobs_session,
            _app.state._idp_health_shutdown,
            _app.state.idp_health_cache,
        ),
        name="idp-health",
    )

    # API key usage: counted in this process's memory on every key request
    # and added to ``api_key_usage`` every half minute. Every process that
    # serves the API counts, so every one flushes — not gated on a role.
    from .services import api_key_usage as _api_key_usage
    _app.state._api_key_usage_shutdown = asyncio.Event()
    _app.state._api_key_usage_task = asyncio.create_task(
        _api_key_usage.run_flusher(_app.state._api_key_usage_shutdown),
        name="api-key-usage",
    )

    # Signals (services/settings/signals.py): counted in this process's memory where they happen
    # — reads, and the projection and transfer lanes when they run in-process — and added to Redis
    # every ten seconds. Every process that counts flushes.
    from .services.settings import signals as _signals
    _signals.start_flusher()

    # Everything startup built lives as long as the process: take it out of
    # the garbage collector's reach. A full collection otherwise walks this
    # whole heap (~300k objects, 140-180ms on the event loop), and a request
    # that allocates freely (a streamed export, a large graph read) set one
    # off about once a second, stalling every other request on the worker.
    # Frozen, the same collections take a few ms. Collect first, so nothing
    # already garbage is kept.
    gc.collect()
    gc.freeze()

    # P1.10 — flip the readiness gate. From this point on, the
    # TimeoutMiddleware accepts non-liveness requests; before this, it
    # returns 503 + Retry-After: 5. Setting this AFTER all sync init
    # finishes (DB, auth, aggregation wiring) but BEFORE we yield, so the
    # gate is never falsely-open during partial initialisation.
    _app.state.live = True

    logger.info("Synodic Visualization Service started (role=%s)", role.value)
    yield

    # Shutdown — stop event listener, release providers, close connections.

    # Stop the background warmup loop FIRST so it doesn't try to probe
    # providers during DB / pool teardown.
    _warmup_shutdown = getattr(_app.state, "_warmup_shutdown", None)
    _warmup_task = getattr(_app.state, "_warmup_task", None)
    if _warmup_shutdown is not None:
        _warmup_shutdown.set()
    if _warmup_task is not None and not _warmup_task.done():
        try:
            await asyncio.wait_for(_warmup_task, timeout=2.0)
        except (asyncio.TimeoutError, asyncio.CancelledError):
            _warmup_task.cancel()
            try:
                await _warmup_task
            except (asyncio.CancelledError, Exception):
                pass

    # P2.1 — stop the DB health loop.
    _db_health_task = getattr(_app.state, "_db_health_task", None)
    if _db_health_task is not None and not _db_health_task.done():
        _db_health_task.cancel()
        try:
            await asyncio.wait_for(_db_health_task, timeout=1.0)
        except (asyncio.TimeoutError, asyncio.CancelledError, Exception):
            pass

    # P3.1 — stop the event-loop lag canary.
    _event_loop_shutdown = getattr(_app.state, "_event_loop_shutdown", None)
    _event_loop_task = getattr(_app.state, "_event_loop_task", None)
    if _event_loop_shutdown is not None:
        _event_loop_shutdown.set()
    if _event_loop_task is not None and not _event_loop_task.done():
        try:
            await asyncio.wait_for(_event_loop_task, timeout=1.0)
        except (asyncio.TimeoutError, asyncio.CancelledError, Exception):
            pass

    # Phase 0 — stop the outbox relay before DB pool teardown.
    _outbox_relay_shutdown = getattr(_app.state, "_outbox_relay_shutdown", None)
    _outbox_relay_task = getattr(_app.state, "_outbox_relay_task", None)
    if _outbox_relay_shutdown is not None:
        _outbox_relay_shutdown.set()
    if _outbox_relay_task is not None and not _outbox_relay_task.done():
        try:
            await asyncio.wait_for(_outbox_relay_task, timeout=2.0)
        except (asyncio.TimeoutError, asyncio.CancelledError):
            _outbox_relay_task.cancel()
            try:
                await _outbox_relay_task
            except (asyncio.CancelledError, Exception):
                pass

    # Stop the refresh-token sweeper before DB pool teardown, same shape.
    _refresh_gc_shutdown = getattr(_app.state, "_refresh_gc_shutdown", None)
    _refresh_gc_task = getattr(_app.state, "_refresh_gc_task", None)
    if _refresh_gc_shutdown is not None:
        _refresh_gc_shutdown.set()
    if _refresh_gc_task is not None and not _refresh_gc_task.done():
        try:
            await asyncio.wait_for(_refresh_gc_task, timeout=2.0)
        except (asyncio.TimeoutError, asyncio.CancelledError):
            _refresh_gc_task.cancel()
            try:
                await _refresh_gc_task
            except (asyncio.CancelledError, Exception):
                pass

    # Stop the member-set sweeper before DB pool teardown, same shape.
    _member_set_gc_shutdown = getattr(_app.state, "_member_set_gc_shutdown", None)
    _member_set_gc_task = getattr(_app.state, "_member_set_gc_task", None)
    if _member_set_gc_shutdown is not None:
        _member_set_gc_shutdown.set()
    if _member_set_gc_task is not None and not _member_set_gc_task.done():
        try:
            await asyncio.wait_for(_member_set_gc_task, timeout=2.0)
        except (asyncio.TimeoutError, asyncio.CancelledError):
            _member_set_gc_task.cancel()
            try:
                await _member_set_gc_task
            except (asyncio.CancelledError, Exception):
                pass

    # Stop the API key reminders before DB pool teardown, same shape.
    _key_hk_shutdown = getattr(_app.state, "_api_key_housekeeping_shutdown", None)
    _key_hk_task = getattr(_app.state, "_api_key_housekeeping_task", None)
    if _key_hk_shutdown is not None:
        _key_hk_shutdown.set()
    if _key_hk_task is not None and not _key_hk_task.done():
        try:
            await asyncio.wait_for(_key_hk_task, timeout=2.0)
        except (asyncio.TimeoutError, asyncio.CancelledError):
            _key_hk_task.cancel()
            try:
                await _key_hk_task
            except (asyncio.CancelledError, Exception):
                pass  # cancelled on purpose, past its grace: shutting down regardless

    # Stop the access reminders before DB pool teardown, same shape.
    _access_hk_shutdown = getattr(_app.state, "_access_housekeeping_shutdown", None)
    _access_hk_task = getattr(_app.state, "_access_housekeeping_task", None)
    if _access_hk_shutdown is not None:
        _access_hk_shutdown.set()
    if _access_hk_task is not None and not _access_hk_task.done():
        try:
            await asyncio.wait_for(_access_hk_task, timeout=2.0)
        except (asyncio.TimeoutError, asyncio.CancelledError):
            _access_hk_task.cancel()
            try:
                await _access_hk_task
            except (asyncio.CancelledError, Exception):
                pass  # cancelled on purpose, past its grace: shutting down regardless

    # Stop the conversations housekeeping before DB pool teardown, same shape.
    _disc_hk_shutdown = getattr(_app.state, "_discussions_housekeeping_shutdown", None)
    _disc_hk_task = getattr(_app.state, "_discussions_housekeeping_task", None)
    if _disc_hk_shutdown is not None:
        _disc_hk_shutdown.set()
    if _disc_hk_task is not None and not _disc_hk_task.done():
        try:
            await asyncio.wait_for(_disc_hk_task, timeout=2.0)
        except (asyncio.TimeoutError, asyncio.CancelledError):
            _disc_hk_task.cancel()
            try:
                await _disc_hk_task
            except (asyncio.CancelledError, Exception):
                pass  # cancelled on purpose, past its grace: shutting down regardless

    # Stop the product-event sweeper before DB pool teardown, same shape.
    _pe_gc_shutdown = getattr(_app.state, "_product_event_gc_shutdown", None)
    _pe_gc_task = getattr(_app.state, "_product_event_gc_task", None)
    if _pe_gc_shutdown is not None:
        _pe_gc_shutdown.set()
    if _pe_gc_task is not None and not _pe_gc_task.done():
        try:
            await asyncio.wait_for(_pe_gc_task, timeout=2.0)
        except (asyncio.TimeoutError, asyncio.CancelledError):
            _pe_gc_task.cancel()
            try:
                await _pe_gc_task
            except (asyncio.CancelledError, Exception):
                pass

    # Stop the activity retention sweep before DB pool teardown, same shape.
    _ar_shutdown = getattr(_app.state, "_activity_retention_shutdown", None)
    _ar_task = getattr(_app.state, "_activity_retention_task", None)
    if _ar_shutdown is not None:
        _ar_shutdown.set()
    if _ar_task is not None and not _ar_task.done():
        try:
            await asyncio.wait_for(_ar_task, timeout=2.0)
        except (asyncio.TimeoutError, asyncio.CancelledError):
            _ar_task.cancel()
            try:
                await _ar_task
            except (asyncio.CancelledError, Exception):
                pass

    # Stop the analytics warmer before DB pool teardown, same shape.
    _warm_shutdown = getattr(_app.state, "_analytics_warmer_shutdown", None)
    _warm_task = getattr(_app.state, "_analytics_warmer_task", None)
    if _warm_shutdown is not None:
        _warm_shutdown.set()
    if _warm_task is not None and not _warm_task.done():
        try:
            await asyncio.wait_for(_warm_task, timeout=2.0)
        except (asyncio.TimeoutError, asyncio.CancelledError):
            _warm_task.cancel()
            try:
                await _warm_task
            except (asyncio.CancelledError, Exception):
                pass

    # Stop the people indexer before DB pool teardown, same shape.
    _pi_shutdown = getattr(_app.state, "_people_indexer_shutdown", None)
    _pi_task = getattr(_app.state, "_people_indexer_task", None)
    if _pi_shutdown is not None:
        _pi_shutdown.set()
    if _pi_task is not None and not _pi_task.done():
        try:
            await asyncio.wait_for(_pi_task, timeout=2.0)
        except (asyncio.TimeoutError, asyncio.CancelledError):
            _pi_task.cancel()
            try:
                await _pi_task
            except (asyncio.CancelledError, Exception):
                pass

    # Stop the IdP reachability prober before DB pool teardown, same shape.
    _reach_shutdown = getattr(_app.state, "_idp_reachability_shutdown", None)
    _reach_task = getattr(_app.state, "_idp_reachability_task", None)
    if _reach_shutdown is not None:
        _reach_shutdown.set()
    if _reach_task is not None and not _reach_task.done():
        try:
            await asyncio.wait_for(_reach_task, timeout=2.0)
        except (asyncio.TimeoutError, asyncio.CancelledError):
            _reach_task.cancel()
            try:
                await _reach_task
            except (asyncio.CancelledError, Exception):
                pass  # cancelled on purpose; shutdown carries on

    # Stop the IdP health sweep before DB pool teardown, same shape as the
    # relay above. The loop waits on the shutdown event rather than
    # sleeping, so this returns immediately instead of after its interval.
    _idp_health_shutdown = getattr(_app.state, "_idp_health_shutdown", None)
    _idp_health_task = getattr(_app.state, "_idp_health_task", None)
    if _idp_health_shutdown is not None:
        _idp_health_shutdown.set()
    if _idp_health_task is not None and not _idp_health_task.done():
        try:
            await asyncio.wait_for(_idp_health_task, timeout=2.0)
        except (asyncio.TimeoutError, asyncio.CancelledError):
            _idp_health_task.cancel()
            try:
                await _idp_health_task
            except (asyncio.CancelledError, Exception):
                pass

    # Stop the API key usage flusher, then write what is still counted:
    # before the pool goes, or the last half minute of usage is lost.
    _usage_shutdown = getattr(_app.state, "_api_key_usage_shutdown", None)
    _usage_task = getattr(_app.state, "_api_key_usage_task", None)
    if _usage_shutdown is not None:
        _usage_shutdown.set()
    if _usage_task is not None and not _usage_task.done():
        try:
            await asyncio.wait_for(_usage_task, timeout=2.0)
        except (asyncio.TimeoutError, asyncio.CancelledError):
            _usage_task.cancel()
            try:
                await _usage_task
            except (asyncio.CancelledError, Exception):
                pass  # cancelled on purpose, past its grace: the final flush follows
    try:
        from .services.api_key_usage import recorder as _usage_recorder
        await asyncio.wait_for(_usage_recorder.flush(), timeout=5.0)
    except Exception as exc:  # noqa: BLE001 — shutting down either way
        logger.warning("Final API key usage flush failed: %s", exc)

    # And the signals counted since their last flush, while the bus Redis is still open.
    from .services.settings import signals as _signals
    await _signals.stop_flusher()

    # Stop the stuck-job reconciler so it doesn't try to commit during
    # DB pool teardown. Setting the shutdown event lets it exit at the
    # next sleep boundary; the cancel + await is the belt-and-braces
    # path for the case where it's mid-sweep.
    _reconciler_shutdown = getattr(_app.state, "_reconciler_shutdown", None)
    _reconciler_task = getattr(_app.state, "_reconciler_task", None)
    if _reconciler_shutdown is not None:
        _reconciler_shutdown.set()
    if _reconciler_task is not None and not _reconciler_task.done():
        try:
            await asyncio.wait_for(_reconciler_task, timeout=2.0)
        except (asyncio.TimeoutError, asyncio.CancelledError):
            _reconciler_task.cancel()
            try:
                await _reconciler_task
            except (asyncio.CancelledError, Exception):
                pass

    # Same for the probe scheduler — it reads through the DB pool.
    _probe_shutdown = getattr(_app.state, "_probe_sched_shutdown", None)
    _probe_task = getattr(_app.state, "_probe_sched_task", None)
    if _probe_shutdown is not None:
        _probe_shutdown.set()
    if _probe_task is not None and not _probe_task.done():
        try:
            await asyncio.wait_for(_probe_task, timeout=2.0)
        except (asyncio.TimeoutError, asyncio.CancelledError):
            _probe_task.cancel()
            try:
                await _probe_task
            except (asyncio.CancelledError, Exception):
                pass

    # Same for the reconciliation sweeper — it commits state-row writes, so
    # it must stop before the DB pool goes away.
    _recon_shutdown = getattr(_app.state, "_recon_sweeper_shutdown", None)
    _recon_task = getattr(_app.state, "_recon_sweeper_task", None)
    if _recon_shutdown is not None:
        _recon_shutdown.set()
    if _recon_task is not None and not _recon_task.done():
        try:
            await asyncio.wait_for(_recon_task, timeout=2.0)
        except (asyncio.TimeoutError, asyncio.CancelledError):
            _recon_task.cancel()
            try:
                await _recon_task
            except (asyncio.CancelledError, Exception):
                pass

    # Stop the in-process versioning projection worker.
    _vw = getattr(_app.state, "_versioning_worker", None)
    _vw_task = getattr(_app.state, "_versioning_worker_task", None)
    if _vw is not None:
        _vw.stop()
    if _vw_task is not None and not _vw_task.done():
        try:
            await asyncio.wait_for(_vw_task, timeout=2.0)
        except (asyncio.TimeoutError, asyncio.CancelledError):
            _vw_task.cancel()
            try:
                await _vw_task
            except (asyncio.CancelledError, Exception):
                pass

    # Stop the cross-process cancel listener.
    _cancel_listener = getattr(_app.state, "_cancel_listener", None)
    if _cancel_listener is not None:
        try:
            await _cancel_listener.stop()
        except Exception:
            pass

    # Stop the cross-process provider invalidation listener.
    _inv_listener = getattr(_app.state, "_provider_invalidation_listener", None)
    if _inv_listener is not None:
        try:
            await _inv_listener.stop()
        except Exception:
            pass

    # Close the aggregation bus Redis client if this process opened one
    # (RedisStreamDispatcher / reconciler / cancel bridge in non-proxy
    # roles). No-op when it was never created — e.g. pure proxy mode,
    # where the web tier holds no aggregation bus client. The state-sync
    # consumer that used to own this client now lives in the control
    # plane (WS1.2).
    try:
        from .services.aggregation.redis_client import close_redis
        await close_redis()
    except Exception:
        pass

    # Release all provider connection pools (with timeout so a hung
    # provider doesn't block graceful shutdown indefinitely).
    try:
        await asyncio.wait_for(provider_manager.evict_all(), timeout=5)
    except asyncio.TimeoutError:
        logger.warning("Provider shutdown timed out after 5s — forcing exit")
    await close_db()
    logger.info("Synodic Visualization Service stopped")


# ------------------------------------------------------------------ #
# App                                                                  #
# ------------------------------------------------------------------ #

#: Whether the interactive API docs and the OpenAPI schema are served.
#:
#: They were unconditional, and ``frontend/nginx.conf`` publishes
#: ``/openapi.json``, ``/viz-docs`` and ``/viz-redoc`` at the edge — so
#: an anonymous caller could pull the complete route inventory, every
#: request and response schema, and every parameter name for ~426
#: endpoints, admin routes included. That is the single most useful
#: thing an attacker can be handed for free.
#:
#: Off in production, on everywhere else, and ``API_DOCS_ENABLED``
#: overrides either way for an operator who wants them behind their own
#: ingress auth. Reachable through a port-forward regardless.
_DOCS_ENABLED = (
    os.getenv("API_DOCS_ENABLED", "").strip().lower() in ("1", "true", "yes")
    or os.getenv("ENV", "dev").strip().lower() not in ("prod", "production")
)

app = FastAPI(
    title="Synodic Visualization Service",
    description=(
        "Graph metadata, lineage, ontology, and reference model API. "
        "Supports multiple graph database connections via ProviderRegistry."
    ),
    version="0.2.0",
    lifespan=lifespan,
    docs_url="/docs" if _DOCS_ENABLED else None,
    redoc_url="/redoc" if _DOCS_ENABLED else None,
    openapi_url="/openapi.json" if _DOCS_ENABLED else None,
)

# Rate-limit 429 handler.
#
# ``app.state.limiter`` is not optional decoration: slowapi's handler does
# ``request.app.state.limiter._inject_headers(...)`` (slowapi/extension.py),
# so without it the handler ITSELF raises AttributeError and the client gets a
# 500 with a stack trace instead of a 429 with Retry-After — on every
# rate-limited endpoint, which is exactly the moment you least want an
# unhandled error. Registering the same instance the routes decorate with
# keeps the raised limit and the response headers consistent.
from backend.auth_service.api.router import limiter as _auth_limiter

app.state.limiter = _auth_limiter
app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)


# A session cookie that this deployment can never verify — signed by a key
# outside our ring, or stamped with another environment's issuer. Answering a
# bare 401 leaves the cookie in the browser, so the frontend refreshes, gets
# 401 again, and the user ping-pongs between the app and /login forever. Evict
# the cookie across every scope it might hold and tell the client to stop
# retrying and start a clean login.
@app.exception_handler(_ForeignSession)
async def _foreign_session_handler(request, exc):
    logger.warning(
        "Foreign session cookie rejected on %s — evicting across all scopes",
        getattr(request, "url", "?"),
    )
    # Status and body come from the exception itself, so an app without
    # this handler still answers the same 401 through FastAPI's built-in
    # one — it just doesn't get the eviction headers.
    response = JSONResponse(
        status_code=exc.status_code, content={"detail": exc.detail}
    )
    _clear_session_cookies(response, request)
    return response

# Global handler for management DB failures — returns structured 503 instead of
# raw 500 with stack trace, so the frontend can show a meaningful message.
from sqlalchemy.exc import (
    OperationalError as _SAOperationalError,
    SQLAlchemyError as _SASQLAlchemyError,
)

@app.exception_handler(_SAOperationalError)
async def _db_operational_error_handler(_request, exc):
    logger.error("Management DB unavailable: %s", exc)
    return JSONResponse(
        status_code=503,
        content={"detail": "Management database is temporarily unavailable. Please try again."},
    )


# Broader management-DB failures the OperationalError handler above does not cover:
# sqlalchemy.exc.TimeoutError (connection-pool checkout exhaustion, pool_timeout),
# DBAPIError/InterfaceError (connection dropped mid-statement on a failover/restart),
# IntegrityError, etc. These subclass SQLAlchemyError but NOT OperationalError, so
# without this they escape to Starlette's default text/plain 500 — a non-JSON body
# JSON-only clients cannot parse. Return a structured 503 like the OperationalError case.
@app.exception_handler(_SASQLAlchemyError)
async def _db_error_handler(_request, exc):
    logger.error("Management DB error: %s", exc)
    return JSONResponse(
        status_code=503,
        content={"detail": "Database is temporarily unavailable. Please try again."},
    )


# Final safety net. Any exception without a more specific handler above (or one of the
# typed handlers below) would otherwise become Starlette's default text/plain
# "Internal Server Error" — a non-JSON body that breaks JSON-only clients (e.g. the
# admin Features page, which shows the raw parse failure as a confusing toast). Return
# a structured JSON 500 so every error the frontend receives is parseable; the traceback
# is still logged here for diagnosis.
@app.exception_handler(Exception)
async def _unhandled_exception_handler(_request, exc):
    logger.exception("Unhandled exception on %s: %s", getattr(_request, "url", "?"), exc)
    return JSONResponse(
        status_code=500,
        content={"detail": "Internal server error. Please try again."},
    )

def _provider_unavailable_payload(request, exc) -> dict:
    provider_id = request.query_params.get("connectionId")
    return {
        "detail": {
            "code": "PROVIDER_UNAVAILABLE",
            "providerId": provider_id,
            "reason": str(exc),
        }
    }


# P2.1 — paths where a generic OSError/ConnectionError/asyncio.TimeoutError
# really IS likely a graph-provider failure. Anything outside this list,
# we treat as a generic infra / DB / Redis issue and surface as
# DB_UNAVAILABLE rather than the misleading PROVIDER_UNAVAILABLE code.
_PROVIDER_BOUND_PATH_PREFIXES: tuple[str, ...] = (
    "/api/v1/graph/",
    "/api/v1/admin/providers/",
    "/api/v1/aggregation/",
    "/api/v1/views/",
    "/api/v1/workspaces/",
    "/api/v1/admin/workspaces/",
    "/api/v1/ws_",                       # legacy /ws_<id>/graph routes
)


def _is_provider_bound_path(path: str) -> bool:
    return any(path.startswith(p) for p in _PROVIDER_BOUND_PATH_PREFIXES)


async def _provider_error_handler(request, exc):
    """Fallback handler for raw connectivity errors that bypass the circuit
    breaker (e.g. during provider instantiation).

    P2.1 — path-discriminate: a generic OSError/ConnectionError on a
    non-provider-bound endpoint (e.g. /api/v1/announcements when Postgres
    is down) used to be classified as ``PROVIDER_UNAVAILABLE`` which
    misled the FE banner to blame the graph provider. Now: if the path
    isn't provider-bound, we surface ``DB_UNAVAILABLE`` (or
    ``INFRA_UNAVAILABLE`` for unknown causes) so the user gets an
    accurate signal.
    """
    path = request.url.path
    if _is_provider_bound_path(path):
        logger.warning("Provider connectivity error on %s: %s", path, exc)
        return JSONResponse(
            status_code=503,
            content=_provider_unavailable_payload(request, exc),
        )
    # Non-provider-bound path — surface as a generic infra error.
    logger.warning(
        "Infra/DB connectivity error on non-provider path %s: %s", path, exc,
    )
    return JSONResponse(
        status_code=503,
        headers={"Retry-After": "5"},
        content={
            "detail": {
                "code": "DB_UNAVAILABLE",
                "reason": str(exc)[:200],
            }
        },
    )


# Primary handler for provider failures: raised by the CircuitBreakerProxy
# around every graph-provider instance. Carries a retry-after hint and a
# sanitized reason (no redis.exceptions details leak to the client). When
# the breaker is open, this handler fires in <1ms with no network I/O.
from backend.common.adapters import (
    ProviderBusy as _ProviderBusy,
    ProviderFailingOver as _ProviderFailingOver,
    ProviderLoading as _ProviderLoading,
    ProviderTimeout as _ProviderTimeout,
    ProviderUnavailable as _ProviderUnavailable,
)


# ProviderBusy is a subclass of ProviderUnavailable but semantically
# distinct: the provider is healthy, just overloaded right now. Map to
# 429 (Too Many Requests) so clients back off instead of escalating to
# circuit-breaker territory like they would on a 503. Registered BEFORE
# the parent handler so FastAPI's MRO match picks this one for busy
# instances. Retry-After hint is verbatim from the raising site.
@app.exception_handler(_ProviderBusy)
async def _provider_busy_handler(request, exc: _ProviderBusy):
    logger.info(
        "Provider busy on %s: provider=%s reason=%s retry_after=%ds",
        request.url.path, exc.provider_name, exc.reason, exc.retry_after_seconds,
    )
    return JSONResponse(
        status_code=429,
        headers={"Retry-After": str(exc.retry_after_seconds)},
        content={
            "detail": {
                "code": "PROVIDER_BUSY",
                "providerName": exc.provider_name,
                # Prose, kept for older clients; ``message`` is the words to show.
                "reason": exc.reason,
                "message": "The graph is busy right now. Try again in a moment.",
                "retryAfterSeconds": exc.retry_after_seconds,
            }
        },
    )


# Every slot of a bulkhead stayed taken while the request waited for one (see
# common/bulkhead.py): too many slow reads of one kind on this replica at once.
# 429 + Retry-After, for the same reason as a busy provider — the client backs
# off and asks again, instead of every request timing out on an empty pool.
from backend.app.common.bulkhead import Busy as _Busy


@app.exception_handler(_Busy)
async def _busy_handler(request, exc: _Busy):
    logger.info("Busy on %s: %s", request.url.path, exc.kind)
    return JSONResponse(
        status_code=429,
        headers={"Retry-After": str(exc.retry_after_seconds)},
        content={
            "detail": {
                "code": "busy",
                "message": str(exc),
                "retryAfterSeconds": exc.retry_after_seconds,
            }
        },
    )


# ProviderLoading is a subclass of ProviderUnavailable but semantically a
# transient "warming up" state (FalkorDB replaying its RDB on restart). Map
# to 503 + Retry-After with a distinct PROVIDER_LOADING code so the frontend
# shows a friendly "graph is starting up" state and auto-retries, instead of
# the generic unavailable/empty state. Registered BEFORE the parent handler
# so FastAPI's MRO match picks this one for loading instances.
@app.exception_handler(_ProviderLoading)
async def _provider_loading_handler(request, exc: _ProviderLoading):
    logger.info(
        "Provider loading on %s: provider=%s reason=%s retry_after=%ds",
        request.url.path, exc.provider_name, exc.reason, exc.retry_after_seconds,
    )
    return JSONResponse(
        status_code=503,
        headers={"Retry-After": str(exc.retry_after_seconds)},
        content={
            "detail": {
                "code": "PROVIDER_LOADING",
                "providerName": exc.provider_name,
                "reason": exc.reason,
                "retryAfterSeconds": exc.retry_after_seconds,
            }
        },
    )


# ProviderFailingOver and ProviderTimeout are SIBLING subclasses of
# ProviderUnavailable and both handlers are load-bearing — they came from two
# different changes and mean different things. Keeping only one silently
# reinstates the outage the other removed, so both stay, and both must precede
# the ProviderUnavailable handler below (FastAPI matches by MRO).
#
# ProviderFailingOver is semantically a PAUSE: the cluster node holding this
# graph is restarting or being replaced, which takes seconds. Distinct code +
# a 3s Retry-After so the frontend keeps the data on screen, says
# "reconnecting" and comes back — instead of the 30s error wall every user of
# that graph used to get while the breaker sat open.
@app.exception_handler(_ProviderFailingOver)
async def _provider_failing_over_handler(request, exc: _ProviderFailingOver):
    logger.info(
        "Provider failing over on %s: provider=%s endpoint=%s retry_after=%ds",
        request.url.path, exc.provider_name, exc.endpoint, exc.retry_after_seconds,
    )
    return JSONResponse(
        status_code=503,
        headers={"Retry-After": str(exc.retry_after_seconds)},
        content={
            "detail": {
                "code": "PROVIDER_FAILING_OVER",
                "providerName": exc.provider_name,
                "endpoint": exc.endpoint,
                "reason": (
                    "the graph store node holding this graph is restarting or "
                    "failing over — retrying automatically"
                ),
                "technical": exc.reason,
                "retryAfterSeconds": exc.retry_after_seconds,
            }
        },
    )


# ProviderTimeout is semantically "one operation was too slow for its
# deadline" — the provider is reachable and the breaker did NOT count it. Map
# to 504 + Retry-After with a distinct PROVIDER_TIMEOUT code so the frontend
# retries the request (the stale-fallback cache or a warm cache often answers
# the retry) instead of declaring the graph provider offline.
@app.exception_handler(_ProviderTimeout)
async def _provider_timeout_handler(request, exc: _ProviderTimeout):
    logger.info(
        "Provider timeout on %s: provider=%s reason=%s retry_after=%ds",
        request.url.path, exc.provider_name, exc.reason, exc.retry_after_seconds,
    )
    return JSONResponse(
        status_code=504,
        headers={"Retry-After": str(exc.retry_after_seconds)},
        content={
            "detail": {
                "code": "PROVIDER_TIMEOUT",
                "providerName": exc.provider_name,
                "reason": exc.reason,
                "retryAfterSeconds": exc.retry_after_seconds,
            }
        },
    )


@app.exception_handler(_ProviderUnavailable)
async def _provider_unavailable_handler(request, exc: _ProviderUnavailable):
    logger.warning(
        "Provider unavailable on %s: provider=%s reason=%s retry_after=%ds",
        request.url.path, exc.provider_name, exc.reason, exc.retry_after_seconds,
    )
    return JSONResponse(
        status_code=503,
        headers={"Retry-After": str(exc.retry_after_seconds)},
        content={
            "detail": {
                "code": "PROVIDER_UNAVAILABLE",
                "providerName": exc.provider_name,
                # The breaker's own words ("Circuit open; will probe
                # downstream again in ~28s") are for an operator, not for
                # whoever opened a canvas: they read as a defect in the app.
                # Kept verbatim under ``technical``, which the UI discloses.
                "reason": (
                    "the graph store for this provider is not answering; "
                    "retrying automatically"
                ),
                "technical": exc.reason,
                "retryAfterSeconds": exc.retry_after_seconds,
            }
        },
    )


# A search stopped on a read it could not recover from (a walk unit that ran
# out of budget cannot be split). It is a breaker logical exception, not an
# outage, so it no longer arrives as PROVIDER_UNAVAILABLE — and the catch-all
# above would log it as an ERROR with a traceback and answer a reason-less
# 500. Still a 500: the client treats that as a rejected query, neither
# counted by its breaker nor retried (a retry replans the same search and
# fails the same way).
from backend.app.services.deep_search import SearchFailed as _SearchFailed  # noqa: E402


@app.exception_handler(_SearchFailed)
async def _search_failed_handler(request, exc: _SearchFailed):
    logger.warning("Search failed on %s: %s", request.url.path, exc)
    return JSONResponse(
        status_code=500,
        content={
            "detail": {
                "code": "SEARCH_FAILED",
                "reason": (
                    "the search could not finish on part of the graph; "
                    "narrow the scope or the conditions and run it again"
                ),
                "technical": str(exc),
            }
        },
    )


# The cache Redis keeping search sessions did not answer. Not the graph store:
# registered as a breaker logical exception (a raw Redis error read as a graph
# outage and refused every graph read on the source), and answered as a pause
# the client waits out — the sessions' progress is kept when the cache is back.
from backend.app.services.deep_search import SessionStoreUnavailable as _SessionStoreUnavailable  # noqa: E402


@app.exception_handler(_SessionStoreUnavailable)
async def _session_store_unavailable_handler(request, exc: _SessionStoreUnavailable):
    logger.warning("Search sessions unavailable on %s: %s", request.url.path, exc)
    return JSONResponse(
        status_code=503,
        headers={"Retry-After": "2"},
        content={
            "detail": {
                "code": "SEARCH_STORE_UNAVAILABLE",
                "reason": "searches can't keep their progress just now — the cache that "
                          "holds it isn't answering",
                "technical": str(exc),
                "retryAfterSeconds": 2,
            }
        },
    )


# A write reached a feature an admin turned off (e.g. the versioned write-through
# path when ``versioningEnabled`` is disabled) — same typed 403 shape as the
# API-layer gate in ``versioning_gate.py`` so the frontend handles one contract.
from backend.app.services.feature_flags import FeatureDisabledError as _FeatureDisabledError  # noqa: E402


@app.exception_handler(_FeatureDisabledError)
async def _feature_disabled_handler(request, exc: _FeatureDisabledError):
    logger.info("Feature-disabled write blocked on %s: %s", request.url.path, exc.feature)
    return JSONResponse(
        status_code=403,
        content={
            "detail": {
                "type": "feature_disabled",
                "feature": exc.feature,
                "message": exc.message,
            }
        },
    )


from backend.app.services.versioning.service import GraphTooLargeToSync as _GraphTooLargeToSync  # noqa: E402


@app.exception_handler(_GraphTooLargeToSync)
async def _graph_too_large_to_sync_handler(request, exc: _GraphTooLargeToSync):
    """Refused, not crashed.

    A re-sync of a graph this size would allocate several gigabytes in this very process (see
    GraphTooLargeToSync) and take every other in-flight request down with it. Answering with a
    number the caller can act on is the only honest outcome available until the streaming
    re-sync lands — an OOM would tell them nothing and cost everyone else their request.
    """
    logger.warning("Refusing sync on %s: %d entities (limit %d, ~%.1f GB)",
                   request.url.path, exc.entities, exc.limit,
                   exc.estimated_bytes / 1_073_741_824)
    return JSONResponse(
        status_code=422,
        content={
            "detail": {
                "type": "graph_too_large_to_sync",
                "entities": exc.entities,
                "limit": exc.limit,
                "estimatedBytes": exc.estimated_bytes,
                "message": str(exc),
            }
        },
    )


# A canvas write reached a data source that isn't versioned yet. Enablement copies the
# whole source graph, so it is an explicit guided job — never an implicit side-effect of
# a write (which used to make the web tier's memory O(graph)).
from backend.app.providers.versioned_write_provider import (  # noqa: E402
    VersioningNotEnabled as _VersioningNotEnabled,
)


@app.exception_handler(_VersioningNotEnabled)
async def _versioning_not_enabled_handler(request, exc: _VersioningNotEnabled):
    return JSONResponse(
        status_code=409,
        content={"detail": {"type": "versioning_not_enabled", "message": str(exc)}},
    )


from backend.app.services.versioning.errors import HTTP_MAPPED as _VERSIONING_HTTP_MAPPED
from backend.app.services.versioning.errors import AccessDenied as _AccessDenied


async def _versioning_error_handler(request, exc):
    """Versioning errors that name their own answer (a closed draft, a busy graph, an
    active job): routes outside the versioning router reach the client with the same
    status and detail as routes inside it."""
    return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail},
                        headers=exc.headers)


for _cls in _VERSIONING_HTTP_MAPPED:
    app.add_exception_handler(_cls, _versioning_error_handler)


from backend.app.services.fork_sources import ForkHasNoStore as _ForkHasNoStore


@app.exception_handler(_ForkHasNoStore)
async def _fork_has_no_store_handler(request, exc: _ForkHasNoStore):
    """Something needed a data source's own graph store, and a fork has none: whichever route
    reached it (a write through the registry's read-only provider, a rollup rebuild, a dedicated
    rollup graph), the answer is the same 409."""
    return JSONResponse(status_code=409, content={"detail": exc.detail})


@app.exception_handler(_AccessDenied)
async def _access_denied_handler(request, exc: _AccessDenied):
    """Backstop: a draft-access refusal no route mapped is a 403, never a 500. The mapped
    subclasses above keep their own answers (the most specific handler wins)."""
    return JSONResponse(
        status_code=403,
        content={"detail": {"type": "access_denied", "message": str(exc)}},
    )


# Fallback handlers for raw connectivity errors that bypass the breaker
# (e.g. errors raised during provider instantiation, before the proxy is in
# place). In steady state these should be rare because every cached provider
# is breaker-wrapped.
app.add_exception_handler(ConnectionError, _provider_error_handler)
app.add_exception_handler(OSError, _provider_error_handler)
app.add_exception_handler(asyncio.TimeoutError, _provider_error_handler)
app.add_exception_handler(_RedisConnectionError, _provider_error_handler)
app.add_exception_handler(_RedisTimeoutError, _provider_error_handler)


# A graph server error REPLY (bad Cypher, a query over the per-query memory
# ceiling, an ACL refusal). The breaker proxy no longer relabels these as
# ProviderUnavailable — the server answered, so the provider is reachable —
# which means they would otherwise fall to the generic 500 with no code. Keep
# the 500 (the request failed) but say what happened so the frontend can tell
# a rejected query apart from an outage and never feeds it to its breaker.
async def _graph_response_error_handler(request, exc):
    path = request.url.path
    # Only a graph-bound path can attribute the reply to the graph store;
    # elsewhere (the revocation store, the job bus) the same exception class
    # means a Redis command was refused, and naming the graph would mislead.
    code = "GRAPH_QUERY_ERROR" if _is_provider_bound_path(path) else "REDIS_COMMAND_ERROR"
    logger.warning("%s on %s: %s", code, path, exc)
    return JSONResponse(
        status_code=500,
        content={
            "detail": {
                "code": code,
                "reason": str(exc)[:200],
            }
        },
    )


if _RedisResponseError is not None:
    app.add_exception_handler(_RedisResponseError, _graph_response_error_handler)

# ------------------------------------------------------------------ #
# Timeout middleware (raw ASGI — avoids BaseHTTPMiddleware streaming   #
# issues). Wraps every HTTP request in asyncio.wait_for so a hung     #
# provider can never block a request indefinitely.                     #
# ------------------------------------------------------------------ #

class _TrustedHostMiddleware(BaseHTTPMiddleware):
    """Refuse a request whose ``Host`` is not one this deployment answers to.

    Starlette ships a ``TrustedHostMiddleware`` and this is not it, for one
    reason: k8s probes connect to the pod IP, so their ``Host`` is a dynamic
    address no operator can put in an allowlist. Starlette's version has no
    path exemption, so adding it would have made every pod fail its own
    readiness probe. The probe paths are exempt here instead.

    The concrete threat this closes is narrow and worth stating, because the
    usual one does not apply: the app sends no email and builds no reset or
    invite links, so there is no Host-poisoning-to-account-takeover chain.
    What does depend on the claimed host is SAML. python3-saml derives
    ``current_url`` from it to validate an assertion's ``Destination`` and
    ``Recipient``, so an attacker replaying an assertion minted for a
    different SP can set the header to match. ``_request_https_host``
    already honours ``ALLOWED_HOSTS`` for exactly that; this refuses the
    forged host at the perimeter instead of per-consumer.

    Off when ``ALLOWED_HOSTS`` is unset — the same posture the SAML check
    takes, and it keeps every local and CI stack working unchanged.
    """

    #: Reached by kubelet on the pod IP, where Host is a dynamic address
    #: no operator can allowlist. The viz-service manifest probes
    #: ``/health`` and ``/api/v1/health/ready``; Compose probes
    #: ``/api/v1/health``. Matched by prefix rather than enumerated so a
    #: new probe route cannot silently start failing — every health
    #: endpoint is unauthenticated already and none of them reads Host,
    #: so exempting the whole family costs nothing.
    #: ``test_trusted_host`` asserts this covers every health route the
    #: app actually mounts.
    _EXEMPT_PREFIXES = ("/health", "/api/v1/health")

    def __init__(self, app, *, allowed_hosts: tuple[str, ...]):
        super().__init__(app)
        # Ports stripped on both sides: one deployment answers on :80,
        # :443 and :8000 and they are the same host, and an operator who
        # writes "example.com:8443" means the host.
        self._allowed = frozenset(
            h.split(":")[0].strip().lower() for h in allowed_hosts if h.strip()
        )

    async def dispatch(self, request: Request, call_next):
        path = request.url.path
        if any(
            path == p or path.startswith(p + "/") for p in self._EXEMPT_PREFIXES
        ):
            return await call_next(request)
        host = request.headers.get("host", "").split(":")[0].strip().lower()
        if host and host not in self._allowed:
            logger.warning(
                "Refused request claiming Host=%r (not in ALLOWED_HOSTS)", host,
            )
            return JSONResponse(
                status_code=400,
                content={
                    "detail": "Host header not recognised for this deployment."
                },
            )
        return await call_next(request)


def _route_candidates(path: str) -> list[str]:
    """``path``, and ``path`` with its workspace segment collapsed. Workspace-scoped routes are
    mounted under /api/v{1,2}/{ws_id}/..., so the literal prefixes the middlewares below match
    on (``/api/v1/versioning/``, ``/api/v1/graph/``) can still find them."""
    candidates = [path]
    for api_prefix in ("/api/v1/", "/api/v2/"):
        if path.startswith(api_prefix):
            tail = path[len(api_prefix):]
            sep = tail.find("/")
            if sep > 0:
                candidates.append(api_prefix.rstrip("/") + tail[sep:])
            break
    return candidates


#: The routes an import's file comes in on: whole (``…/imports``), as the body that starts an upload
#: (``…/imports/uploads``, when it isn't the upload's JSON description), or as a run of an upload's
#: parts (``…/parts/{n}``, up to the whole file). A body there may be as large as one import can be
#: (``IMPORT_MAX_BYTES``), and take as long as it takes to arrive: the body-size cap allows it, and
#: the timeout gives up only on a body that stops arriving. Each route holds its body to its own
#: exact bound as it reads it, and streams it to the object store: none is ever held whole.
_UPLOAD_START_PATH = re.compile(r"^/api/v1/[^/]+/versioning/graphs/[^/]+/imports/uploads$")
_IMPORT_BODY_PATHS: tuple[re.Pattern, ...] = (
    re.compile(r"^/api/v1/[^/]+/versioning/graphs/[^/]+/imports$"),
    _UPLOAD_START_PATH,
    re.compile(r"^/api/v1/[^/]+/versioning/graphs/[^/]+/imports/uploads/[^/]+/parts/[0-9]+$"),
)


class _BodySizeLimitMiddleware(BaseHTTPMiddleware):
    """Refuse a request body larger than the cap, before parsing it.

    There was no application-level limit at all. The only bound was
    nginx's ``client_max_body_size 100m``, which (a) is an edge setting
    that a caller reaching the container directly never meets, and (b)
    is deliberately generous because bulk import/export needs it. So
    every JSON endpoint would accept 100 MB and hand it to Pydantic,
    which parses it into memory before any handler sees it. The
    unbounded-array bodies are the sharp edge — ``graph/save`` takes
    ``nodes`` and ``edges`` lists with no ``max_length``.

    Enforced on ``Content-Length`` rather than by counting the stream:
    a chunked request has no declared length, and the streaming case is
    what the tiered timeout above already bounds. This closes the
    "declare 100 MB and send it" shape, which is the cheap one.

    The generous per-route needs are met by ``_LARGE_BODY_PREFIXES``
    rather than by raising the global cap, so a route that has not asked
    for a big body cannot receive one.
    """

    #: Routes that legitimately take large payloads (bulk import, graph
    #: save, a view file or package and the designs checked and imported
    #: from it). Everything else gets the ordinary cap; these routes still
    #: hold a body to their own, smaller limits (a view file is 64 MB).
    #: Matched with the workspace segment collapsed too, so the bulk
    #: import at /api/v1/{ws_id}/versioning/graphs/{gid}/imports counts.
    _LARGE_BODY_PREFIXES = (
        "/api/v1/import",
        "/api/v1/versioning",
        # A draft's save: one atomic commit of every staged change (tens of thousands of ops).
        "/api/v1/graph/changes",
        "/api/v1/views/transfer/inspect",
        "/api/v1/views/transfer/reconcile",
        "/api/v1/views/transfer/import",
        "/api/v1/views/transfer/packages/inspect",
        "/api/v1/views/transfer/packages/uploads",
    )

    def __init__(self, app, *, default_bytes: int, large_bytes: int):
        super().__init__(app)
        self._default = default_bytes
        self._large = large_bytes

    def _cap_for(self, path: str, fmt: str = "ndjson", content_type: Optional[str] = None) -> int:
        if any(p.match(path) for p in _IMPORT_BODY_PATHS):
            from backend.app.services.versioning.import_export.uploads import (
                DESCRIPTION_MAX_BYTES, MAX_BYTES, limit_for, sent_as_json)

            if _UPLOAD_START_PATH.match(path) and sent_as_json(content_type):
                return DESCRIPTION_MAX_BYTES        # the upload's description, not its file
            # A JSON or Excel file sent whole is read whole: it stays at its own, smaller cap.
            return limit_for(fmt) if path.endswith("/imports") else MAX_BYTES
        if path.endswith("/graph/save") or any(
            candidate.startswith(p)
            for candidate in _route_candidates(path)
            for p in self._LARGE_BODY_PREFIXES
        ):
            return self._large
        return self._default

    async def dispatch(self, request: Request, call_next):
        raw = request.headers.get("content-length")
        if raw:
            try:
                declared = int(raw)
            except ValueError:
                return JSONResponse(
                    status_code=400,
                    content={"detail": "Malformed Content-Length."},
                )
            cap = self._cap_for(request.url.path, request.query_params.get("format") or "ndjson",
                                request.headers.get("content-type"))
            if declared > cap:
                logger.warning(
                    "Rejecting %s %s: body %d bytes exceeds the %d cap",
                    request.method, request.url.path, declared, cap,
                )
                return JSONResponse(
                    status_code=413,
                    content={"detail": self._refusal(request, declared, cap)},
                )
        return await call_next(request)

    @staticmethod
    def _refusal(request: Request, declared: int, cap: int) -> str:
        """What a body past the cap is told. An import sent whole to
        ``…/imports``, or as the body that starts an upload, is told how to
        send a larger one: a file read whole (JSON, Excel) as NDJSON or CSV,
        any other split into several imports. A JSON body that starts an
        upload is its description: one too large is told how to send the file."""
        path = request.url.path
        if path.endswith("/imports") or _UPLOAD_START_PATH.match(path):
            from backend.app.services.versioning.import_export.uploads import (
                DESCRIPTION_TOO_LARGE, sent_as_json, too_large)

            if path.endswith("/uploads") and sent_as_json(request.headers.get("content-type")):
                return DESCRIPTION_TOO_LARGE
            return too_large(declared, request.query_params.get("format") or "ndjson")
        return f"Request body is {declared} bytes; the limit for this endpoint is {cap}."


class _TimeoutMiddleware:
    """ASGI middleware: tiered per-path timeout for HTTP requests.

    Tiers (P1.8 — anchored prefix match, ordered most-specific first):
        ANY path in SSE_PATHS                exempt entirely (long-lived)
        prefix /api/v1/health        ->   5s  (probes must be fast)
        prefix /api/v1/graph/edges/{aggregated,between}
                                     ->  90s  (edge scans; 72s / 80s budgets inside)
        prefix /api/v1/graph/trace   -> 120s  (the trace engine stops 20s under it)
        prefix /api/v1/graph         -> 120s  (read queries inc. advanced search;
                                               per-query bounded by soft deadline)
        prefix /api/v1/aggregation/  ->  90s  (write-heavy operations)
        /api/v1/admin/workspaces/{ws}/data-sources/{ds}/move,
        prefix /api/v1/admin/data-source-transfers/
                                     -> 120s  (moving a source rewrites every view on it)
        everything else              ->  30s  (default)

    Why anchored prefixes (vs. substring): substring matching meant
    ``"/health" in path`` matched ``/api/v1/internal/health-metrics``,
    ``/api/v1/admin/aggregation-foo``, etc., classifying them into the
    wrong tier. Anchored prefixes are unambiguous — a route is either
    in the tier or it isn't.

    Why an explicit SSE registry (vs. ``endswith("/events")``): suffix
    matching binds us to one URL convention. If we ever add ``/stream``
    or ``/live`` SSE endpoints, they'd silently get killed at 30s. The
    registry is the single place to declare "this is long-lived".

    Response-stream invariants (P0.1, fixes the "never recovers" freeze):

        T-1  Exactly one terminal ``http.response.body`` (more_body=False) is
             sent per request, regardless of inner-app behaviour.
        T-2  If the inner app started a response and the deadline fires, we
             emit a final empty body chunk to close the stream cleanly. We
             never re-issue ``http.response.start``, never raise.
        T-3  If the inner app finished a response and the deadline fires
             *afterwards* (race), we emit nothing further.
        T-4  ``send`` is never called after a terminal body chunk has been
             sent — ``tracked_send`` short-circuits in that state.
        T-5  We use ``asyncio.timeout()`` (Python 3.11+, lexically scoped,
             integrates cleanly with cancellation) — NOT ``asyncio.wait_for``,
             which wrapped the wrong shape and orphaned the response stream.
        T-6  First state transition wins; subsequent transitions are no-ops.

    Without these invariants, a single timeout-after-response-started leaves
    the ASGI stream half-open, ``BaseHTTPMiddleware`` raises ``RuntimeError:
    No response returned`` cascading through every middleware layer, and
    uvicorn raises ``Response content shorter than Content-Length`` — which
    poisons the keepalive connection and ratchets the backend toward an
    unrecoverable state.
    """

    # P1.8 — explicit SSE path registry: each live feed by its exact shape,
    # never by how its path ends. Matching any path ending in ``/events``
    # also exempted the activity log's event lists — ordinary paged reads —
    # from every deadline.
    _SSE_PATHS: tuple[re.Pattern, ...] = (
        # An aggregation job's progress (``aggregation.stream_job_events``).
        re.compile(r"^/api/v1/admin/data-sources/[^/]+/aggregation-jobs/[^/]+/events$"),
        # An assistant's answer, streamed as it is made (``ai.chat_stream``). The
        # AI service bounds a turn itself (``AI_TURN_TIMEOUT_SECONDS``).
        re.compile(r"^/api/v1/ai/chat/stream$"),
        # The knowledge MCP endpoint answers over streamable HTTP.
        re.compile(r"^/api/v1/ai/mcp/knowledge/?$"),
    )
    _SSE_EXACT_PATHS: frozenset[str] = frozenset()
    # Downloads streamed while they are produced (a whole data source can be gigabytes), and a
    # stored export's download (up to 50 GB, at the client's pace). A deadline would cut one
    # short, and T-2 would end it cleanly, so a truncated file would look complete. They pace
    # themselves: bounded per process, and each page is a short query or a read of the file.
    _STREAM_PATHS: tuple[re.Pattern, ...] = (
        re.compile(r"^/api/v1/[^/]+/versioning/graphs/[^/]+/exports/stream$"),
        re.compile(r"^/api/v1/[^/]+/graph/export/stream$"),
        re.compile(r"^/api/v1/[^/]+/versioning/graphs/[^/]+/exports/[^/]+/download$"),
        # A search export's file, streamed from the object store: it holds nothing else while
        # it streams (graph.search_export_download).
        re.compile(r"^/api/v1/[^/]+/graph/search/exports/[^/]+/download$"),
        # A member set's file, read from its rows a page at a time, taking turns with the
        # graph exports (graph_member_sets.download_member_set).
        re.compile(r"^/api/v1/[^/]+/graph/member-sets/[^/]+/download$"),
        # The activity log as CSV, platform-wide or one workspace's: at most 50,000 rows, a
        # short keyset read per chunk, two at a time per process (activity._EXPORTS).
        re.compile(r"^/api/v1/admin/(?:workspaces/[^/]+/)?activity/export\.csv$"),
        # The API key inventory as CSV: at most 10,000 keys, a short read per page of 500, two
        # at a time per process (api_keys._EXPORTS).
        re.compile(r"^/api/v1/admin/api-keys/export\.csv$"),
        # A change list as CSV: at most GRAPHVER_CHANGE_LIST_MAX changes, a page of 1,000 at a
        # time from the cached index, two at a time per process (versioning._CHANGE_EXPORTS).
        re.compile(r"^/api/v1/[^/]+/versioning/graphs/[^/]+/diff/export\.csv$"),
    )

    def __init__(self, app):
        self.app = app
        # P1.8 — anchored prefix tiers, ordered most-specific first.
        # Substring matching previously sorted ``/api/v1/internal/health-
        # metrics`` into the 5s health tier and ``/api/v1/admin/aggregation-
        # workers`` into the 45s aggregation tier. Anchored matching is
        # unambiguous: a path either has the exact prefix or it doesn't.
        # Tier list order matters when prefixes nest (e.g. /api/v1/health
        # vs. /api/v1/health/providers — both legitimate; longer matches
        # wins via list-then-startswith).
        # Moving a data source rewrites every view on it, their history and its versioned graph
        # in one transaction: tens of thousands of views legitimately outlast the 30s default.
        # Accepting a request or undoing a move does the same work. Below nginx's
        # proxy_read_timeout (180s), as for versioning.
        move_secs = float(os.getenv("HTTP_TIMEOUT_DATA_SOURCE_MOVE_SECS", "120"))
        # A data source's refresh may wait for the rebuild it queued (``"wait": "complete"``, up
        # to 60s, then the control plane's answer): the aggregation tier covers that.
        refresh_secs = float(os.getenv("HTTP_TIMEOUT_AGGREGATION_SECS", "90"))
        # Tiers a prefix can't name, because the part that decides sits mid-path.
        self._pattern_tiers: list[tuple[re.Pattern, float]] = [
            (re.compile(r"^/api/v1/admin/workspaces/[^/]+/data-sources/[^/]+/move$"), move_secs),
            (re.compile(r"^/api/v1/admin/data-sources/[^/]+/refresh$"), refresh_secs),
        ]
        # Trace routes get their own (longer) tier ahead of the generic
        # /graph/ tier so the prefix-longest-wins lookup picks them up.
        # Both /api/v1 and /api/v2 surface trace endpoints; main.py
        # collapses the workspace segment so the listed prefixes match
        # /api/v1/{ws}/graph/trace/... and /api/v2/{ws}/graph/trace/...
        self._tiers: list[tuple[str, float]] = [
            ("/api/v1/health",        float(os.getenv("HTTP_TIMEOUT_HEALTH_SECS", "5"))),
            ("/health",               float(os.getenv("HTTP_TIMEOUT_HEALTH_SECS", "5"))),
            ("/api/v1/graph/edges/aggregated", float(os.getenv("HTTP_TIMEOUT_AGGREGATION_SECS", "90"))),
            ("/api/v1/graph/edges/between",    float(os.getenv("HTTP_TIMEOUT_AGGREGATION_SECS", "90"))),
            ("/api/v1/graph/trace",   float(os.getenv("HTTP_TIMEOUT_TRACE_SECS", "120"))),
            ("/api/v2/graph/trace",   float(os.getenv("HTTP_TIMEOUT_TRACE_SECS", "120"))),
            ("/api/v1/graph/",        float(os.getenv("HTTP_TIMEOUT_GRAPH_SECS", "120"))),
            ("/api/v2/graph/",        float(os.getenv("HTTP_TIMEOUT_GRAPH_SECS", "120"))),
            ("/api/v1/aggregation/",  float(os.getenv("HTTP_TIMEOUT_AGGREGATION_SECS", "90"))),
            # Versioning carries request-scoped full-graph work (projection
            # reconcile drift reports, rebuild catch-up) that legitimately
            # runs past the 30s default on large graphs; the ws-segment
            # collapse below makes this match /api/v1/{ws}/versioning/...
            # Keep below nginx's proxy_read_timeout (180s) so the proxy
            # never wins the race against this tier.
            ("/api/v1/versioning/",   float(os.getenv("HTTP_TIMEOUT_VERSIONING_SECS", "120"))),
            # Moving views between environments: checking every entity a large view places
            # against the target graph legitimately outlasts the 30s default. Below nginx's
            # proxy_read_timeout (180s) for the same reason as versioning.
            ("/api/v1/views/transfer/", float(os.getenv("HTTP_TIMEOUT_VIEW_TRANSFER_SECS", "120"))),
            ("/api/v1/admin/data-source-transfers/", move_secs),
            # The AI service: drafting a query or testing a connection waits on a model.
            # Below nginx's proxy_read_timeout (180s) for the same reason as versioning.
            ("/api/v1/ai/",           float(os.getenv("HTTP_TIMEOUT_AI_SECS", "120"))),
        ]
        self._default_timeout: float = float(os.getenv("HTTP_TIMEOUT_DEFAULT_SECS", "30"))

    def _resolve_timeout(self, path: str) -> float:
        for pattern, timeout in self._pattern_tiers:
            if pattern.match(path):
                return timeout
        candidates = _route_candidates(path)
        for pattern, timeout in self._tiers:
            for candidate in candidates:
                if candidate.startswith(pattern):
                    return timeout
        return self._default_timeout

    @staticmethod
    def _renewing(receive, deadline, timeout: float):
        """``receive``, moving ``deadline`` on by ``timeout`` with every piece of the request body:
        an import's file takes as long as it takes to arrive (gigabytes, over many minutes), and
        only one that stops arriving for ``timeout`` is cut off. The work after its last piece has
        the tier's whole ``timeout``, as any request does."""
        async def renewing():
            message = await receive()
            if message["type"] == "http.request" and not deadline.expired():
                deadline.reschedule(asyncio.get_running_loop().time() + timeout)
            return message
        return renewing

    def _is_sse_path(self, path: str) -> bool:
        if path in self._SSE_EXACT_PATHS:
            return True
        return any(p.match(path) for p in (*self._SSE_PATHS, *self._STREAM_PATHS))

    # P1.10 — paths that are ALWAYS allowed through, even when the app
    # has not flipped its readiness gate. Liveness probes must answer
    # regardless of init state; the back-compat alias /health gets the
    # same treatment for the FE banner.
    _LIVE_GATE_EXEMPT_PREFIXES: tuple[str, ...] = (
        "/health/live",
        "/api/v1/health/live",
        "/health",            # alias for /health/live
        "/api/v1/health",     # alias for /health/live
    )

    @staticmethod
    def _is_live_gate_exempt(path: str) -> bool:
        for prefix in _TimeoutMiddleware._LIVE_GATE_EXEMPT_PREFIXES:
            if path.startswith(prefix):
                return True
        return False

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        path = scope.get("path", "")

        # SSE bypass — let the stream run until the client disconnects
        # or the worker emits a terminal event and the handler closes
        # the response. No timeout, no cancellation, no spurious
        # "Request timed out after response started" log noise.
        if self._is_sse_path(path):
            await self.app(scope, receive, send)
            return

        # P1.10 — readiness gate. Until lifespan flips ``app.state.live``,
        # refuse non-liveness requests with 503 + Retry-After. Eliminates
        # the lifespan-incomplete request race where a user request hits
        # half-initialised global state. Exempt paths get through always.
        if not self._is_live_gate_exempt(path):
            try:
                live = bool(getattr(scope.get("app").state, "live", True))
            except Exception:
                live = True   # belt-and-braces: never refuse on attribute lookup error
            if not live:
                response = JSONResponse(
                    {"detail": "Service is starting up. Please retry shortly."},
                    status_code=503,
                    headers={"Retry-After": "5"},
                )
                await response(scope, receive, send)
                return

        timeout = self._resolve_timeout(path)
        original_send = send

        # ASGI guarantees sends within a single request are sequential within
        # the inner task — no concurrent ``tracked_send`` invocations. The
        # timeout handler below runs ONLY after the inner task is cancelled,
        # so there is no shared-state race; flat dict suffices.
        state = {"started": False, "terminal": False}

        async def tracked_send(message):
            # T-4: refuse any send after the response is terminal. Protects
            # the wire if the inner task somehow keeps emitting after we've
            # closed the stream from the timeout handler.
            if state["terminal"]:
                return
            msg_type = message["type"]
            if msg_type == "http.response.start":
                state["started"] = True
            elif msg_type == "http.response.body" and not message.get("more_body", False):
                # Terminal body chunk — happy path.
                state["terminal"] = True
            await original_send(message)

        deadline = asyncio.timeout(timeout)
        if any(p.match(path) for p in _IMPORT_BODY_PATHS):
            receive = self._renewing(receive, deadline, timeout)
        try:
            async with deadline:
                await self.app(scope, receive, tracked_send)
        except Exception as exc:
            # ``asyncio.timeout()`` converts the inner CancelledError to a
            # TimeoutError — unless something inside caught the cancellation
            # and raised an error of its own. ``BaseHTTPMiddleware`` does
            # exactly that ("No response returned"), which used to escape as
            # a 500 for a request whose only fault was being slow. An error
            # raised once the deadline has passed is the deadline's. Either
            # way the inner task is already torn down — no more
            # ``tracked_send`` calls will arrive.
            if not isinstance(exc, TimeoutError) and not deadline.expired():
                raise
            if state["terminal"]:
                # T-3: race — inner finished cleanly just before the deadline.
                return
            if not state["started"]:
                # T-2 (clean case): we own the wire. Send a fresh 504. The
                # body carries a code + Retry-After so the frontend treats
                # it as "this request was too slow, retry" — a per-request
                # signal — rather than as evidence the graph provider is
                # down (reachability is reported by the 503 handlers).
                logger.warning(
                    "Request timed out before a response: %s %s (tier=%.0fs); "
                    "the handler was cancelled and nothing was served",
                    scope.get("method", "-"), path, timeout,
                )
                response = JSONResponse(
                    {
                        "detail": {
                            "code": "REQUEST_TIMEOUT",
                            "reason": (
                                f"Request timed out after {timeout:.0f}s. "
                                "The graph service is still available — retry shortly."
                            ),
                            "retryAfterSeconds": 2,
                        }
                    },
                    status_code=504,
                    headers={"Retry-After": "2"},
                )
                await response(scope, receive, original_send)
                state["terminal"] = True
                return
            # T-2 (stream-corruption case): the inner app already sent
            # ``http.response.start`` (and possibly partial body) before the
            # deadline fired. Emit a terminal empty body chunk to satisfy the
            # ASGI/HTTP protocol so uvicorn does not raise
            # "Response content shorter than Content-Length" and Starlette
            # does not raise "No response returned" upstream.
            try:
                await original_send({
                    "type": "http.response.body",
                    "body": b"",
                    "more_body": False,
                })
            except Exception:
                # Client connection already torn down — nothing further to do.
                pass
            state["terminal"] = True
            logger.warning(
                "Request timed out after response started: %s (timeout=%.0fs)",
                path, timeout,
            )

# ------------------------------------------------------------------ #
# Middleware                                                           #
# ------------------------------------------------------------------ #
#
# REGISTRATION ORDER IS THE REVERSE OF EXECUTION ORDER. Starlette's
# ``add_middleware`` does ``user_middleware.insert(0, ...)`` and builds
# the stack by wrapping in ``reversed()``, so the LAST one added ends up
# OUTERMOST.
#
# The block below used to be labelled "outermost → innermost" and was
# the exact opposite. Two things followed from that, neither visible:
# ``_TimeoutMiddleware``, commented "must be added FIRST so it wraps all
# other middleware", was innermost and therefore did not cover the gzip
# pass it was most needed for — the multi-MB graph payloads whose
# on-loop compression the comment forty lines down calls out as the
# thing that stalls a worker. And ``CSRFMiddleware``, commented
# "innermost", was outermost, so its early 403 returned without the
# security headers or CORS the middleware below it would have added.
#
# Registered innermost-first, which reads backwards but is what the
# framework does. ``test_middleware_order`` asserts the resulting stack
# so the comment cannot drift from it again.

# Innermost — closest to the route, so a CSRF 403 is still decorated by
# everything registered after this point on the way out.
app.add_middleware(CSRFMiddleware)

_cors_origins_env = os.getenv("CORS_ALLOWED_ORIGINS", "")
_cors_origins = (
    [o.strip() for o in _cors_origins_env.split(",") if o.strip()]
    if _cors_origins_env
    else ["http://localhost:3000", "http://localhost:5173"]
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors_origins,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "DELETE", "PATCH", "OPTIONS"],
    # ``X-Activity-Reason`` carries the optional "why" a person gives for a
    # manual operation into the activity ledger (``common/activity_context``).
    # ``Idempotency-Key`` lets a canvas save be retried without landing twice.
    allow_headers=[
        "Authorization", "Content-Type", "X-Request-ID", "X-CSRF-Token",
        "X-Activity-Reason", "Idempotency-Key",
    ],
    # Custom response headers the frontend reads from JS — must be listed
    # explicitly because allow_credentials=true forbids the wildcard.
    #
    # ``Retry-After`` is on this list even though it is a standard header:
    # it is NOT one of the seven CORS-safelisted response headers, so
    # without it ``parseRetryAfterMs`` reads null on every cross-origin
    # answer and the client falls back to its own backoff — losing the
    # server's pacing hint on exactly the 429/503/504 that carry one.
    #
    # The view-file export (``/views/transfer/export``) names its download and proves its
    # content in headers: the filename, and the hashes the Export dialog shows.
    # ``X-Next-Cursor`` pages the versioning branch list, whose body stays a bare list.
    #
    # A list's full size (``X-Total-Count``), the id to quote about a request
    # (``X-Request-ID``) and when the calling key expires (``X-API-Key-Expires-At``):
    # a page calling the API from another origin reads them as the app does.
    # ``X-Graph-Notice`` says why a node read came back flat (no ontology assigned).
    expose_headers=["X-Provider-Health", "X-Cache-Status", "Retry-After", "Content-Disposition",
                    "X-Bundle-Hash", "X-Definition-Hash", "X-View-Version", "X-Next-Cursor",
                    "X-Total-Count", "X-Request-ID", "X-API-Key-Expires-At", "X-Graph-Notice"],
)

# GZip compression for responses > 1 KB. WS1.4: compresslevel=1 (was 6, was
# Starlette's default 9). This compression runs ON the event loop, so on
# multi-MB graph payloads its CPU cost stalls every other request on the
# worker (including /health). For highly-compressible JSON, level 1 keeps
# nearly all the size win of 6 at a fraction of the CPU — the right trade for
# an on-loop codec. Env-tunable via GZIP_COMPRESSLEVEL.
app.add_middleware(
    GZipMiddleware,
    minimum_size=1024,
    compresslevel=int(os.getenv("GZIP_COMPRESSLEVEL", "1")),
    # A stored export's file downloads as it is: compressing it would drop its size, and a
    # compressed download can't be resumed where it stopped.
    exclude_content_types=DEFAULT_EXCLUDED_CONTENT_TYPES + ("application/octet-stream",),
)

# Structured JSON access log + X-Process-Time header
app.add_middleware(StructuredLoggingMiddleware)

# X-Request-ID generation / propagation
app.add_middleware(RequestIdMiddleware)

# Host allowlist, when one is configured. Registered here so it sits
# INSIDE SecurityHeadersMiddleware — a refusal still carries the headers
# — and OUTSIDE CSRFMiddleware, which derives its same-origin allowance
# from the very Host header this validates.
if ALLOWED_HOSTS:
    app.add_middleware(_TrustedHostMiddleware, allowed_hosts=ALLOWED_HOSTS)

# Security headers (X-Content-Type-Options, X-Frame-Options, CSP, HSTS, etc.)
app.add_middleware(SecurityHeadersMiddleware)

# Just inside the timeout: an oversized body is refused before anything
# reads or parses it, while the deadline still bounds the check itself.
app.add_middleware(
    _BodySizeLimitMiddleware,
    default_bytes=int(os.getenv("MAX_REQUEST_BODY_BYTES", str(8 * 1024 * 1024))),
    large_bytes=int(
        os.getenv("MAX_IMPORT_BODY_BYTES", str(100 * 1024 * 1024))
    ),
)

# Outermost, so the deadline actually covers everything inside it —
# including the gzip pass above, whose on-loop CPU cost on multi-MB
# graph payloads is the case the timeout exists for. Registered LAST
# because registration order is reversed; the previous "add first"
# placement put it innermost and left gzip outside the deadline.
app.add_middleware(_TimeoutMiddleware)

# ------------------------------------------------------------------ #
# Routers                                                              #
# ------------------------------------------------------------------ #

app.include_router(api_router, prefix="/api/v1")


def _openapi_with_api_keys() -> dict:
    """The generated schema, marking the operations an API key may call."""
    if app.openapi_schema:
        return app.openapi_schema
    from backend.app.auth import api_key_surface

    return api_key_surface.document(FastAPI.openapi(app), app)


app.openapi = _openapi_with_api_keys

# Internal pool-pressure metrics (Phase 2.5 §2.5.3) — opt-in via
# INTERNAL_METRICS_ENABLED=true. Restrict at ingress in production.
from .middleware.db_metrics import router as db_metrics_router  # noqa: E402
app.include_router(db_metrics_router)


# ------------------------------------------------------------------ #
# Health endpoint                                                       #
# ------------------------------------------------------------------ #

# ────────────────────────────────────────────────────────────────────
# Three-tier health endpoints (P0.3).
#
#   /health/live   — process liveness. NO I/O, NO DB, NO providers.
#                    Constant-time. Used by k8s livenessProbe and the
#                    frontend's banner — must NEVER fail unless the
#                    event loop is dead.
#   /health/ready  — readiness. Single 1s-budgeted DB ping (READONLY
#                    pool). Provider state does NOT affect readiness.
#                    Used by k8s readinessProbe.
#   /health/deps   — deep dependency report. DB ping + in-memory
#                    breaker state. For dashboards / on-call only.
#                    NEVER on a probe hot path.
#
#   /health        — back-compat alias for /health/live (one-release
#                    deprecation; CHANGELOG documents migration).
# ────────────────────────────────────────────────────────────────────


@app.get("/health/live", tags=["health"])
@app.get("/api/v1/health/live", tags=["health"], include_in_schema=False)
async def liveness_check():
    """Process liveness — constant-time, zero I/O. Always 200.

    A failure of /health/live means the event loop is wedged or the
    process is shutting down. By construction it can never be a 5xx
    because we don't await anything; uvicorn returning 5xx implies
    the process itself is unable to schedule a coroutine.
    """
    return {"status": "live", "version": "0.2.0"}


@app.get("/health", tags=["health"])
@app.get("/api/v1/health", tags=["health"], include_in_schema=False)
async def health_alias():
    """Back-compat alias for /health/live.

    Existing infrastructure (k8s manifests, load-balancer probes, the
    frontend banner) historically polled /health expecting a status
    field. Returning the same lightweight shape preserves that contract
    while migrating new deployments to the explicit /health/live path.
    """
    return {"status": "live", "version": "0.2.0"}


@app.get("/health/deps", tags=["health"])
@app.get("/api/v1/health/deps", tags=["health"], include_in_schema=False)
async def dependency_health(request: Request):
    """Deep dependency report — for dashboards and on-call.

    Includes:
      - Management DB ping (1s budget; READONLY pool)
      - Provider breaker states (in-memory, no I/O)
      - Degraded-mode flag + reason

    NEVER call this from a hot probe path. K8s probes use /health/live
    and /health/ready; this endpoint is for humans investigating an
    incident.
    """
    from .db.engine import get_engine
    from sqlalchemy import text

    degraded = getattr(app.state, "degraded", False)
    degraded_reason = getattr(app.state, "degraded_reason", None)

    result: dict = {
        "status": "healthy",
        "version": "0.2.0",
        "dependencies": {},
        "providers": {},
    }

    # Management DB ping (bounded; never blocks the response indefinitely).
    try:
        engine = get_engine()
        async with asyncio.timeout(1.0):
            async with engine.connect() as conn:
                await conn.execute(text("SELECT 1"))
        result["dependencies"]["management_db"] = "healthy"
    except Exception as exc:
        result["dependencies"]["management_db"] = f"unhealthy: {exc}"
        result["status"] = "unhealthy"

    # Revocation store. Not a ping — the question is whether the
    # backend is SHARED, because an in-process fallback means revoking a
    # session lands on 1 worker in 4N and a signed-out user keeps
    # working everywhere else until their token expires. The fallback is
    # deliberate (raising on the hot auth path would turn a config typo
    # into a total outage), but until now the only signal was a startup
    # log line that nothing watches.
    try:
        from backend.app.services.revocation_service import revocation_is_shared

        if revocation_is_shared():
            result["dependencies"]["revocation_store"] = "shared"
        elif os.getenv("ENV", "dev").strip().lower() in ("prod", "production"):
            result["dependencies"]["revocation_store"] = (
                "DEGRADED: in-process only — session revocation does not "
                "reach other workers or replicas"
            )
            if result["status"] == "healthy":
                result["status"] = "degraded"
                result.setdefault("reason", "revocation_not_shared")
        else:
            # Normal for a local stack with no Redis. Reported, but not
            # escalated: a dev environment that always reads "degraded"
            # teaches everyone to ignore the field, which costs more
            # than the case it would have caught.
            result["dependencies"]["revocation_store"] = (
                "in-process (expected outside production)"
            )
    except Exception as exc:  # noqa: BLE001 — a report must not 500
        result["dependencies"]["revocation_store"] = f"unknown: {exc}"

    # Provider breaker state (O(1), in-memory only — no provider I/O).
    try:
        result["providers"] = provider_manager.report_provider_states()
    except Exception as exc:
        result["providers"] = {"_error": str(exc)[:200]}

    # Graph store shape, from the reading already in hand. Zero I/O and it
    # never triggers a sweep: this is where on-call looks during an incident,
    # and dialling a store that IS the incident is the last thing wanted. A
    # breaker state says a provider is unhappy; this says which nodes of which
    # cluster are answering, and what the sweep already found wrong.
    #
    # Behind the metrics gate, though: this endpoint is unauthenticated, and
    # which nodes of which cluster are answering is the same class of internal
    # state the scrape endpoint is opt-in for. Everything else here is about
    # THIS process; this block is about the fleet.
    from backend.app.api.v1.endpoints.metrics import metrics_authorized

    if not metrics_authorized(request):
        result["graph_store"] = {"status": "restricted"}
    else:
        try:
            from backend.app.services.graph_store import topology as _gs_topology

            summary = _gs_topology.cached_summary()
            result["graph_store"] = summary if summary is not None else {
                "status": "no reading yet in this process",
            }
        except Exception as exc:  # noqa: BLE001 — a report must not 500
            result["graph_store"] = {"_error": str(exc)[:200]}

    # Resilience counters (per process, monotonic since boot). How often the
    # breaker was asked to judge a slow or rejected query and correctly did
    # NOT count it, how often it counted a real connection failure and
    # opened, and how the request-path preflight and the provider slot
    # queue decided. Read these to verify a release ("timeouts are rising
    # but breaker_opens is flat" is the healthy shape), not to page on.
    try:
        from backend.app.services.aggregation.read_pressure import read_pressure_stats
        from backend.common.adapters.circuit import breaker_stats

        result["resilience"] = {
            "breaker": breaker_stats(),
            "provider_manager": dict(provider_manager.stats),
            "read_pressure": read_pressure_stats(),
        }
    except Exception as exc:  # noqa: BLE001 — a report must not 500
        result["resilience"] = {"_error": str(exc)[:200]}

    # P3.1 — event-loop lag surface. p99 lag > 500ms implies the loop
    # is wedged; > 50ms implies coroutines are queueing.
    lag_stats = getattr(app.state, "event_loop_lag_stats", None)
    if lag_stats is not None:
        result["dependencies"]["event_loop_lag_p99_ms"] = round(
            lag_stats.p99_s * 1000, 1,
        )
        result["dependencies"]["event_loop_lag_peak_ms"] = round(
            lag_stats.peak_s * 1000, 1,
        )
        if lag_stats.p99_s >= 0.5:
            result["dependencies"]["event_loop"] = (
                f"critical: p99={lag_stats.p99_s * 1000:.0f}ms"
            )
            if result["status"] == "healthy":
                result["status"] = "degraded"
                result.setdefault("reason", "event_loop_wedged")
        elif lag_stats.p99_s >= 0.05:
            result["dependencies"]["event_loop"] = (
                f"degraded: p99={lag_stats.p99_s * 1000:.0f}ms"
            )
        else:
            result["dependencies"]["event_loop"] = "healthy"

    # P3.3 — warmup-loop heartbeat surface.
    # warmup_last_cycle_at is None until the first cycle finishes; any age
    # greater than ~3× MIN_FULL_CYCLE_S indicates the supervisor is not
    # making progress (DB outage, persistent crash, deadlock).
    import time as _time
    last_cycle = getattr(provider_manager, "warmup_last_cycle_at", None)
    if last_cycle is None:
        result["dependencies"]["warmup_loop"] = "starting"
    else:
        age_s = _time.monotonic() - last_cycle
        # 90s threshold = 3× default MIN_FULL_CYCLE_S; tune via env if needed.
        warmup_stale_threshold_s = float(
            os.getenv("WARMUP_HEARTBEAT_STALE_THRESHOLD_S", "90")
        )
        if age_s > warmup_stale_threshold_s:
            result["dependencies"]["warmup_loop"] = (
                f"degraded: stalled {age_s:.0f}s"
            )
            if result["status"] == "healthy":
                result["status"] = "degraded"
                result.setdefault("reason", "warmup_loop_stalled")
        else:
            result["dependencies"]["warmup_loop"] = (
                f"healthy (cycle {age_s:.0f}s ago)"
            )

    if degraded:
        result["status"] = "degraded"
        result["reason"] = degraded_reason or "database_unavailable"

    return result


@app.get("/health/ready", tags=["health"])
@app.get("/api/v1/health/ready", tags=["health"], include_in_schema=False)
async def readiness_check():
    """
    Readiness probe — Postgres must be reachable AND schema must be at
    the expected Alembic head. Provider health is reported informally
    but does NOT affect the readiness verdict, so non-graph endpoints
    remain available during provider outages.

    K8s: use this for readinessProbe; use /health for livenessProbe.
    """
    from .db.engine import get_engine, get_schema_state
    from sqlalchemy import text

    schema_state = get_schema_state()
    result: dict = {
        "status": "ready",
        "version": "0.2.0",
        "postgres": "healthy",
        "schema_at_head": schema_state["at_head"],
        "schema_applied": schema_state["applied"],
        "schema_expected": schema_state["expected"],
        "providers": {},
    }

    # Postgres check (required for readiness)
    try:
        engine = get_engine()
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
    except Exception as exc:
        return JSONResponse(
            status_code=503,
            content={
                "status": "not_ready",
                "postgres": f"unhealthy: {exc}",
                "schema_at_head": schema_state["at_head"],
                "providers": {},
            },
        )

    # Schema must be at head — synodic-upgrade owns this contract.
    # Returning 503 lets K8s mark the pod not-ready so traffic isn't
    # routed to an instance running against a stale schema.
    if not schema_state["at_head"]:
        return JSONResponse(
            status_code=503,
            content={
                "status": "not_ready",
                "postgres": "healthy",
                "schema_at_head": False,
                "schema_applied": schema_state["applied"],
                "schema_expected": schema_state["expected"],
                "reason": "schema_mismatch — run synodic-upgrade",
                "providers": {},
            },
        )

    # Session revocation must be SHARED across workers to mean anything.
    #
    # ``get_revocation_service`` catches broadly and installs an
    # in-process backend when Redis cannot be reached, whose own
    # docstring says not to use it in production. With 4 gunicorn
    # workers per container across N replicas, that turns every
    # revocation into a no-op for 4N-1 of them: the admin UI shows the
    # session killed and the browser keeps working. It logged at ERROR
    # and nothing failed readiness, so a Redis misconfiguration was
    # invisible.
    #
    # Reported everywhere, but only decisive in prod: a dev stack has
    # one worker, so the in-process backend is genuinely equivalent
    # there, and failing readiness would just stop ./dev.sh working.
    #
    # What this catches is a MISCONFIGURATION — the backend that got
    # built at boot — not a live outage. A Redis that was reachable at
    # startup and dies later leaves a RedisBackend installed and this
    # still reports "shared". Deliberate: a Redis round trip does not
    # belong on a probe hot path (that is what /health/deps is for), and
    # dropping every replica out of rotation on a transient blip is a
    # worse failure than the fail-open it would be protecting against.
    from backend.app.services.revocation_service import revocation_is_shared

    shared = revocation_is_shared()
    result["revocation"] = "shared" if shared else "in_process"
    if not shared and _is_production():
        return JSONResponse(
            status_code=503,
            content={
                "status": "not_ready",
                "postgres": "healthy",
                "schema_at_head": True,
                "revocation": "in_process",
                "reason": (
                    "session revocation has no shared store, so a revoked "
                    "session stays live on every other worker — fix Redis "
                    "connectivity"
                ),
                "providers": {},
            },
        )

    # Provider health from ProviderManager — no new connections, just
    # reads in-memory breaker state for cached/attempted providers.
    result["providers"] = provider_manager.report_provider_states()

    return result


# P2.2 — workspace×data_source enumeration cache, populated lazily by
# ``provider_health_check`` and TTL'd. With 50+ workspaces × 67 RPS of
# FE polling, the previous N+1 query pattern was a scaling cliff. The
# cache + single JOIN brings it to one DB roundtrip every 5s regardless
# of poll rate. Invalidation is implicit via TTL — workspace/datasource
# CRUD is rare enough that 5s staleness is acceptable; the warmup loop
# itself doesn't depend on this cache.
_DS_INDEX_CACHE: dict = {"data": None, "ts": 0.0}
_DS_INDEX_TTL_S: float = float(os.getenv("PROVIDER_HEALTH_DS_INDEX_TTL_S", "5"))
_DS_INDEX_LOAD_DEADLINE_S: float = float(
    os.getenv("PROVIDER_HEALTH_DS_INDEX_DEADLINE_S", "1.0"),
)

# Last-known last-good response for /health/providers. Used when DB is
# down so the FE preserves its provider map instead of seeing an empty
# 200 (which the FE store interprets as "no providers").
_LAST_KNOWN_HEALTH_PROVIDERS: dict = {"data": None, "ts": 0.0}


async def _load_ds_index() -> list[tuple[str, str, str]]:
    """One-shot JOIN that returns ``(workspace_id, data_source_id,
    provider_id)`` for every active data source.

    Replaces the N+1 pattern (1 + N queries for N workspaces). At 50+
    workspaces × 67 RPS poll, the previous version saturated the
    PROVIDER_PROBE pool; this one issues exactly one roundtrip.
    """
    import time as _time
    cached = _DS_INDEX_CACHE.get("data")
    cache_ts = _DS_INDEX_CACHE.get("ts", 0.0)
    if cached is not None and (_time.monotonic() - cache_ts) < _DS_INDEX_TTL_S:
        return cached  # type: ignore[return-value]

    from .db.engine import get_provider_probe_session
    from .db.models import WorkspaceORM, WorkspaceDataSourceORM
    from sqlalchemy import select

    async with asyncio.timeout(_DS_INDEX_LOAD_DEADLINE_S):
        async with get_provider_probe_session() as session:
            stmt = (
                select(
                    WorkspaceORM.id,
                    WorkspaceDataSourceORM.id,
                    WorkspaceDataSourceORM.provider_id,
                )
                .join(
                    WorkspaceDataSourceORM,
                    WorkspaceDataSourceORM.workspace_id == WorkspaceORM.id,
                )
                .where(WorkspaceORM.deleted_at.is_(None))
                .where(WorkspaceDataSourceORM.deleted_at.is_(None))
            )
            rows = (await session.execute(stmt)).all()

    result: list[tuple[str, str, str]] = [
        (str(ws_id), str(ds_id), str(prov_id))
        for ws_id, ds_id, prov_id in rows
    ]
    _DS_INDEX_CACHE["data"] = result
    _DS_INDEX_CACHE["ts"] = _time.monotonic()
    return result


@app.get("/api/v1/health/providers", tags=["health"])
async def provider_health_check():
    """
    Per-workspace provider health — STRICT structural decoupling from
    provider state.

    Polled continuously by the FE banner. MUST NOT do any outbound work
    and MUST NOT blank the FE state under DB pressure (G5 fix).

    Contract:
      - Single JOIN on the PROVIDER_PROBE pool, cached 5s (P2.2 — fixes
        the N+1 query that previously saturated the pool at scale).
      - Reads breaker + warmup state with timestamp-aware tie-breaking
        via the unified ``ProviderState`` (P1.1, fixes G7 — stale negative
        on recovery).
      - On DB timeout / failure: return last-known map with stalenessSecs,
        NOT an empty 200 (G5 fix).
      - NO outbound work, NO provider construction, NO sockets opened.
    """
    import time as _time

    # 1. Enumerate data sources via the cached single-JOIN. On failure,
    #    fall back to last-known so the FE never sees an empty 200.
    ds_meta: list[tuple[str, str, str]]
    db_error: Optional[str] = None
    try:
        ds_meta = await _load_ds_index()
    except (asyncio.TimeoutError, TimeoutError):
        db_error = "db_read_deadline_exceeded"
        ds_meta = []
    except Exception as exc:
        db_error = f"db_error: {str(exc)[:160]}"
        ds_meta = []

    if db_error and _LAST_KNOWN_HEALTH_PROVIDERS["data"] is not None:
        # Serve last-known with staleness so the FE preserves continuity.
        last = _LAST_KNOWN_HEALTH_PROVIDERS["data"]
        staleness_s = max(0.0, _time.monotonic() - _LAST_KNOWN_HEALTH_PROVIDERS["ts"])
        return {
            **last,
            "stalenessSecs": int(staleness_s),
            "error": db_error,
        }

    if not ds_meta:
        empty = {
            "providers": {},
            "dataSourceCount": 0,
            "configured": False,
        }
        if db_error:
            empty["error"] = db_error
        return empty

    # 2. Read in-memory breaker state and warmup cache — O(1), no I/O.
    try:
        breaker_states = provider_manager.report_provider_states()
    except Exception:
        breaker_states = {}
    warmup_cache = getattr(provider_manager, "warmup_cache", {}) or {}

    # 3. Map each (ws_id, ds_id, prov_id) to its best-known status with
    #    timestamp-aware tie-breaking (G7 fix).
    providers: dict = {}
    for ws_id, ds_id, prov_id in ds_meta:
        ds_key = f"{ws_id}:{ds_id}"

        # Breaker state — keyed on (prov_id, graph_name); pick first match.
        # NOTE: removed dead `breaker_key = f"{prov_id}:"` lookup (G25 fix —
        # the trailing-colon key never existed because graph_name is always
        # non-empty for FalkorDB/Neo4j).
        breaker_key = next(
            (k for k in breaker_states if k.startswith(f"{prov_id}:")),
            None,
        )
        breaker = breaker_states.get(breaker_key) if breaker_key else None
        warmup = warmup_cache.get(prov_id)

        # Timestamp-aware tie-break: if the manager has a unified state for
        # this (prov_id, graph_name) AND the warmup observation is more
        # recent than the breaker's open transition, trust warmup. This
        # closes G7: a recovered provider with a stale OPEN breaker no
        # longer reports unhealthy when warmup has confirmed recovery.
        prefer_warmup = False
        if breaker_key:
            graph_name = breaker_key[len(prov_id) + 1:]
            snapshot = provider_manager.snapshot_state(prov_id, graph_name)
            if snapshot is not None and snapshot.warmup_overrides_breaker():
                prefer_warmup = True

        # Resolution order: breaker (real traffic) → warmup (offline obs) →
        # unknown. Reversed when timestamp tie-break says warmup is fresher.
        if not prefer_warmup and breaker == "healthy":
            providers[ds_key] = {"status": "healthy", "providerId": prov_id}
        elif not prefer_warmup and breaker in ("unavailable", "instantiation_failed"):
            providers[ds_key] = {
                "status": "unhealthy",
                "providerId": prov_id,
                "error": f"provider_circuit: {breaker}",
            }
        elif not prefer_warmup and breaker == "degraded":
            providers[ds_key] = {
                "status": "unhealthy",
                "providerId": prov_id,
                "error": "provider_circuit: degraded (half-open)",
            }
        elif warmup is not None:
            providers[ds_key] = {
                "status": "healthy" if warmup.get("ok") else "unhealthy",
                "providerId": prov_id,
                "error": warmup.get("reason") if not warmup.get("ok") else None,
                "checkedAt": warmup.get("checked_at"),
            }
        else:
            providers[ds_key] = {"status": "unknown", "providerId": prov_id}

    response = {
        "providers": providers,
        "dataSourceCount": len(ds_meta),
        "configured": True,
    }
    # Cache last-known so DB outages don't blank the FE map.
    _LAST_KNOWN_HEALTH_PROVIDERS["data"] = response
    _LAST_KNOWN_HEALTH_PROVIDERS["ts"] = _time.monotonic()
    return response
