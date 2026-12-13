"""The sign-in strategies. See the package docstring for what each is for."""
from __future__ import annotations

import asyncio
import base64
import binascii
import json
import logging
import re
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Mapping, Optional, Protocol

import httpx

from backend.app.common import activity_context
from backend.app.jobs import metrics

from ..types import LlmError

logger = logging.getLogger(__name__)

#: The auth types a connection may have.
AUTH_TYPES = (
    "none", "api_key", "bearer", "basic", "oauth2_client_credentials", "token_mint",
)

#: A client certificate for endpoints that ask for one (mutual TLS). Any sign-in
#: method may carry it; it is presented to the model and token endpoints alike.
CLIENT_CERT_SECRETS = ("clientCertificate", "clientKey", "clientKeyPassword")

#: The names that are secrets wherever they appear: written encrypted, never
#: returned, never logged.
SECRET_FIELDS = frozenset({"apiKey", "token", "password", "clientSecret", *CLIENT_CERT_SECRETS})


class AuthStrategy(Protocol):
    async def apply(self, headers: dict[str, str], params: dict[str, str]) -> None:
        """Add credentials to an outgoing request's headers or query."""

    async def invalidate(self) -> None:
        """The endpoint refused the credentials; forget any minted token."""


# ── Helpers ─────────────────────────────────────────────────────────────

_PATH_PART = re.compile(r"([^.\[\]]+)|\[(\d+)\]")


def json_path(document: Any, path: str) -> Any:
    """A value in *document* by a dotted path with list indexes:
    ``access_token``, ``data.token``, ``result[0].value``. ``None`` when any
    step is missing."""
    current = document
    for name, index in _PATH_PART.findall(path or ""):
        if index:
            if not isinstance(current, list) or int(index) >= len(current):
                return None
            current = current[int(index)]
        else:
            if not isinstance(current, Mapping) or name not in current:
                return None
            current = current[name]
    return current


_PLACEHOLDER = re.compile(r"\{\{\s*([A-Za-z_][A-Za-z0-9_]*)\s*\}\}")


def render_template(template: Any, values: Mapping[str, Any]) -> Any:
    """*template* with every ``{{name}}`` replaced from *values*, recursively
    through dicts and lists. A placeholder that is the whole string keeps the
    value's type; an unknown name becomes the empty string."""
    if isinstance(template, str):
        whole = _PLACEHOLDER.fullmatch(template.strip())
        if whole:
            return values.get(whole.group(1), "")
        return _PLACEHOLDER.sub(lambda m: str(values.get(m.group(1), "")), template)
    if isinstance(template, Mapping):
        return {k: render_template(v, values) for k, v in template.items()}
    if isinstance(template, list):
        return [render_template(v, values) for v in template]
    return template


def _require(values: Mapping[str, Any], *names: str, kind: str) -> None:
    missing = [n for n in names if not values.get(n)]
    if missing:
        raise LlmError(
            "not_configured", f"The {kind} sign-in needs {', '.join(missing)}.",
        )


# ── Static strategies ───────────────────────────────────────────────────


class NoAuth:
    async def apply(self, headers, params) -> None:
        return None

    async def invalidate(self) -> None:
        return None


@dataclass
class HeaderAuth:
    """A fixed value in a header or a query parameter."""

    value: str
    header: str = "Authorization"
    prefix: str = "Bearer"
    in_query: bool = False
    param: str = "api-key"

    async def apply(self, headers, params) -> None:
        if self.in_query:
            params[self.param] = self.value
            return
        headers[self.header] = f"{self.prefix} {self.value}".strip() if self.prefix else self.value

    async def invalidate(self) -> None:
        return None


# ── Minted tokens ───────────────────────────────────────────────────────


#: How long a refused sign-in is remembered. A wrong or expired password then
#: costs one failed login a minute, not one per question: directories lock a
#: service account after a handful.
REFUSED_HOLD_SECONDS = 60.0
#: How long an endpoint that is down or slow is left alone before the next try.
UNAVAILABLE_HOLD_SECONDS = 5.0
#: The shortest lifetime a token is given, whatever its answer says.
MIN_LIFETIME_SECONDS = 5.0


class TokenCache:
    """One minted token, refreshed by one caller at a time.

    A token is used until 80% of its life has passed, so a request never
    starts with one about to expire; with no expiry in the answer,
    ``default_ttl`` applies.

    A refused sign-in is held for ``REFUSED_HOLD_SECONDS`` and a failed one
    (down, slow) for ``UNAVAILABLE_HOLD_SECONDS``: every caller in that time
    gets the same error without the endpoint being asked again.
    """

    def __init__(self, mint, *, default_ttl: float = 3000.0, now=time.monotonic) -> None:
        self._mint = mint
        self._default_ttl = default_ttl
        self._now = now
        self._token: Optional[str] = None
        self._refresh_at = 0.0
        self._held: Optional[tuple[float, LlmError]] = None
        self._lock = asyncio.Lock()
        #: The last token's lifetime in seconds, for the connection test.
        self.lifetime: Optional[float] = None

    async def get(self) -> str:
        if self._token and self._now() < self._refresh_at:
            return self._token
        async with self._lock:
            if self._token and self._now() < self._refresh_at:
                return self._token
            if self._held and self._now() < self._held[0]:
                held = self._held[1]
                raise LlmError(held.code, str(held), status=held.status)
            try:
                token, ttl = await self._mint()
            except LlmError as exc:
                metrics.increment("ai_token_mints_total", outcome=exc.code)
                hold = REFUSED_HOLD_SECONDS if exc.code == "auth" else (
                    UNAVAILABLE_HOLD_SECONDS if exc.retryable else 0.0)
                self._held = (self._now() + hold, exc) if hold else None
                raise
            metrics.increment("ai_token_mints_total", outcome="ok")
            self._held = None
            life = self._default_ttl if ttl is None else max(MIN_LIFETIME_SECONDS, ttl)
            self.lifetime = life
            self._token = token
            self._refresh_at = self._now() + life * 0.8
            return token

    def invalidate(self) -> None:
        self._token = None
        self._refresh_at = 0.0


@dataclass
class _MintSpec:
    token_url: str
    method: str = "POST"
    body_format: str = "form"  # form | json | none
    body: Optional[dict] = None
    headers: Optional[dict] = None
    basic_auth: bool = False
    token_path: str = "access_token"
    expires_path: str = "expires_in"
    token_header: str = "Authorization"
    token_prefix: str = "Bearer"
    default_ttl: float = 3000.0
    #: Where the answer holds the token: ``json`` (at ``token_path``), ``text``
    #: (the whole body) or ``header`` (``token_response_header``).
    token_from: str = "json"
    token_response_header: str = ""


TOKEN_SOURCES = ("json", "text", "header")

_UNIX_SECONDS = 1e9   # later than 2001-09-09: a time, not a lifetime
_UNIX_MILLIS = 1e12
_CONTROL = re.compile(r"[\x00-\x1f\x7f]+")
#: OAuth error codes that mean the credentials themselves were refused.
_OAUTH_REFUSALS = frozenset({"invalid_grant", "invalid_client", "unauthorized_client"})


def lifetime_from(value: Any, *, now: Optional[float] = None) -> Optional[float]:
    """Seconds left on a token, from the expiry an answer gives: a lifetime in
    seconds, a Unix time in seconds or milliseconds, or an ISO-8601 time —
    as a number or a string. ``None`` when *value* is none of these."""
    if value is None or isinstance(value, bool):
        return None
    now = time.time() if now is None else now
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            value = float(text)
        except ValueError:
            try:
                when = datetime.fromisoformat(text.replace("Z", "+00:00"))
            except ValueError:
                return None
            if when.tzinfo is None:
                when = when.replace(tzinfo=timezone.utc)
            return when.timestamp() - now
    if not isinstance(value, (int, float)):
        return None
    number = float(value)
    if number >= _UNIX_MILLIS:
        return number / 1000.0 - now
    if number >= _UNIX_SECONDS:
        return number - now
    return number


def jwt_lifetime(token: str, *, now: Optional[float] = None) -> Optional[float]:
    """Seconds left on a JWT by its ``exp`` claim, read but not verified — it
    only schedules the renewal. ``None`` when *token* is not a JWT with one."""
    parts = token.split(".")
    if len(parts) != 3:
        return None
    try:
        claims = json.loads(base64.urlsafe_b64decode(parts[1] + "=" * (-len(parts[1]) % 4)))
    except (ValueError, binascii.Error):
        return None
    exp = claims.get("exp") if isinstance(claims, dict) else None
    if isinstance(exp, bool) or not isinstance(exp, (int, float)):
        return None
    return float(exp) - (time.time() if now is None else now)


def refusal_detail(response: httpx.Response, secrets: Mapping[str, Any] = ()) -> tuple[str, str]:
    """``(oauth error code, a reason safe to show)`` from a token endpoint's
    refusal: its ``error``, ``error_description`` or ``message``, with control
    characters stripped, any secret value masked, at most 200 characters."""
    try:
        document = response.json()
    except ValueError:
        return "", ""
    if not isinstance(document, dict):
        return "", ""
    code = document.get("error") if isinstance(document.get("error"), str) else ""
    parts: list[str] = []
    for key in ("error", "error_description", "message"):
        value = document.get(key)
        if isinstance(value, str) and value.strip() and value.strip() not in parts:
            parts.append(value.strip())
    reason = _CONTROL.sub(" ", " — ".join(parts))
    for secret in (secrets.values() if isinstance(secrets, Mapping) else ()):
        if isinstance(secret, str) and len(secret) >= 4:
            reason = reason.replace(secret, "[redacted]")
    return code, reason[:200]


class MintedTokenAuth:
    """A token obtained from a token URL, cached, used in a header."""

    def __init__(self, spec: _MintSpec, values: Mapping[str, Any], http,
                 secrets: Mapping[str, Any] = ()) -> None:
        self._spec = spec
        self._values = dict(values)
        self._secrets = dict(secrets) if isinstance(secrets, Mapping) else {}
        self._http = http
        self._cache = TokenCache(self._mint, default_ttl=spec.default_ttl)
        #: Where the last token's lifetime came from, for the connection test:
        #: ``answer``, ``jwt`` or ``default``.
        self.lifetime_source: Optional[str] = None

    @property
    def lifetime(self) -> Optional[float]:
        return self._cache.lifetime

    async def _mint(self) -> tuple[str, Optional[float]]:
        spec = self._spec
        headers = {"Accept": "application/json"}
        request_id = activity_context.current().correlation_id
        if request_id:
            headers["X-Request-ID"] = request_id
        headers.update({k: str(v) for k, v in render_template(spec.headers or {}, self._values).items()})
        kwargs: dict[str, Any] = {"headers": headers}
        body = render_template(spec.body or {}, self._values)
        if spec.body_format == "json":
            kwargs["json"] = body
        elif spec.body_format == "form":
            kwargs["data"] = {k: str(v) for k, v in body.items()}
        if spec.basic_auth:
            user = str(self._values.get("clientId") or self._values.get("username") or "")
            secret = str(self._values.get("clientSecret") or self._values.get("password") or "")
            raw = base64.b64encode(f"{user}:{secret}".encode()).decode()
            headers["Authorization"] = f"Basic {raw}"
        response: httpx.Response = await self._http.request(spec.method, spec.token_url, **kwargs)
        status = response.status_code
        if status >= 400:
            oauth_code, reason = refusal_detail(response, self._secrets)
            said = f" ({reason})" if reason else ""
            if status in (401, 403) or oauth_code in _OAUTH_REFUSALS:
                raise LlmError("auth", f"The token endpoint refused the sign-in, HTTP {status}{said}.",
                               status=status)
            raise LlmError("unavailable" if status >= 500 else "bad_request",
                           f"The token endpoint answered HTTP {status}{said}.", status=status)
        document: Any = None
        if spec.token_from != "text":
            try:
                document = response.json()
            except ValueError as exc:
                if spec.token_from == "json":
                    raise LlmError("protocol", "The token endpoint did not answer with JSON.") from exc
        token = self._token_in(response, document)
        lifetime = None
        if spec.expires_path and document is not None:
            lifetime = lifetime_from(json_path(document, spec.expires_path))
        self.lifetime_source = "answer"
        if lifetime is None:
            lifetime = jwt_lifetime(token)
            self.lifetime_source = "jwt" if lifetime is not None else "default"
        return token, lifetime

    def _token_in(self, response: httpx.Response, document: Any) -> str:
        spec = self._spec
        if spec.token_from == "text":
            token, where = response.text.strip(), "its body"
        elif spec.token_from == "header":
            token = (response.headers.get(spec.token_response_header) or "").strip()
            if token.lower().startswith("bearer "):
                token = token[7:].strip()
            where = f"the {spec.token_response_header!r} header"
        else:
            token, where = json_path(document, spec.token_path), f"{spec.token_path!r}"
        if not isinstance(token, str) or not token or len(token) > 16_384 or any(c.isspace() for c in token):
            raise LlmError("protocol", f"The token endpoint's answer has no token in {where}.")
        return token

    async def apply(self, headers, params) -> None:
        token = await self._cache.get()
        prefix = self._spec.token_prefix
        headers[self._spec.token_header] = f"{prefix} {token}".strip() if prefix else token

    async def invalidate(self) -> None:
        self._cache.invalidate()


# ── Factory ─────────────────────────────────────────────────────────────


def build_auth(
    auth_type: str, config: Mapping[str, Any], secrets: Mapping[str, Any], http,
) -> AuthStrategy:
    """The strategy for a connection. ``http`` is the guarded client token
    requests go through."""
    cfg = dict(config or {})
    sec = dict(secrets or {})
    if auth_type in (None, "", "none"):
        return NoAuth()
    if auth_type == "api_key":
        _require(sec, "apiKey", kind="API key")
        return HeaderAuth(
            value=str(sec["apiKey"]),
            header=str(cfg.get("header") or "Authorization"),
            prefix=str(cfg.get("prefix") if cfg.get("prefix") is not None else "Bearer"),
            in_query=(cfg.get("in") == "query"),
            param=str(cfg.get("param") or "api-key"),
        )
    if auth_type == "bearer":
        _require(sec, "token", kind="bearer token")
        return HeaderAuth(value=str(sec["token"]))
    if auth_type == "basic":
        _require(cfg, "username", kind="basic")
        _require(sec, "password", kind="basic")
        raw = base64.b64encode(f"{cfg['username']}:{sec['password']}".encode()).decode()
        return HeaderAuth(value=raw, prefix="Basic")
    values = {**cfg, **sec}
    if auth_type == "oauth2_client_credentials":
        _require(cfg, "tokenUrl", "clientId", kind="OAuth client-credentials")
        _require(sec, "clientSecret", kind="OAuth client-credentials")
        body: dict[str, Any] = {"grant_type": "client_credentials"}
        if cfg.get("scope"):
            body["scope"] = cfg["scope"]
        if cfg.get("audience"):
            body["audience"] = cfg["audience"]
        basic = cfg.get("clientAuth", "basic") == "basic"
        if not basic:
            body["client_id"] = "{{clientId}}"
            body["client_secret"] = "{{clientSecret}}"
        return MintedTokenAuth(
            _MintSpec(token_url=str(cfg["tokenUrl"]), body=body, basic_auth=basic), values, http, sec,
        )
    if auth_type == "token_mint":
        _require(cfg, "tokenUrl", kind="token")
        body_format = cfg.get("bodyFormat") or "json"
        if body_format not in ("json", "form", "none"):
            raise LlmError("not_configured", "bodyFormat must be json, form or none.")
        default_body = {"username": "{{username}}", "password": "{{password}}"}
        token_from = cfg.get("tokenFrom") or "json"
        if token_from not in TOKEN_SOURCES:
            raise LlmError("not_configured", "tokenFrom must be json, text or header.")
        if token_from == "header":
            _require(cfg, "tokenResponseHeader", kind="token")
        return MintedTokenAuth(
            _MintSpec(
                token_url=str(cfg["tokenUrl"]),
                method=str(cfg.get("method") or "POST").upper(),
                body_format=body_format,
                body=cfg.get("body") if isinstance(cfg.get("body"), dict) else default_body,
                headers=cfg.get("headers") if isinstance(cfg.get("headers"), dict) else None,
                basic_auth=bool(cfg.get("basicAuth")),
                token_path=str(cfg.get("tokenPath") or "access_token"),
                expires_path=str(cfg.get("expiresPath") if cfg.get("expiresPath") is not None else "expires_in"),
                token_header=str(cfg.get("tokenHeader") or "Authorization"),
                token_prefix=str(cfg.get("tokenPrefix") if cfg.get("tokenPrefix") is not None else "Bearer"),
                default_ttl=float(cfg.get("defaultTtlSeconds") or 3000),
                token_from=token_from,
                token_response_header=str(cfg.get("tokenResponseHeader") or ""),
            ),
            values, http, sec,
        )
    raise LlmError("not_configured", f"Unknown sign-in method {auth_type!r}.")


def describe_auth_fields() -> dict[str, dict[str, list[str]]]:
    """Which fields each auth type reads — for the admin form and validation.
    Every method may also carry a client certificate (``CLIENT_CERT_SECRETS``)."""
    fields = {
        "none": {"config": [], "secrets": []},
        "api_key": {"config": ["header", "prefix", "in", "param"], "secrets": ["apiKey"]},
        "bearer": {"config": [], "secrets": ["token"]},
        "basic": {"config": ["username"], "secrets": ["password"]},
        "oauth2_client_credentials": {
            "config": ["tokenUrl", "clientId", "scope", "audience", "clientAuth"],
            "secrets": ["clientSecret"],
        },
        "token_mint": {
            "config": [
                "tokenUrl", "method", "bodyFormat", "body", "headers", "basicAuth",
                "username", "clientId", "tokenFrom", "tokenPath", "tokenResponseHeader",
                "expiresPath", "tokenHeader", "tokenPrefix", "defaultTtlSeconds",
            ],
            "secrets": ["password", "clientSecret"],
        },
    }
    for spec in fields.values():
        spec["secrets"] = [*spec["secrets"], *CLIENT_CERT_SECRETS]
    return fields
