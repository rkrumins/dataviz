"""The one HTTP client every outbound call of this service goes through.

Completion endpoints, token endpoints and MCP servers are URLs an
administrator typed, so each request is held to the shared network guard
(``backend.common.netguard``) before its connection opens:

* loopback, link-local (cloud metadata) and other non-routable addresses are
  refused, whatever the allowlist says;
* a private address is refused unless its ``host:port`` is in
  ``AI_EGRESS_ALLOWED_HOSTS`` — set by an operator, not from the UI, because
  "may this service reach that internal host" is a network decision;
* plain ``http`` is refused in production;
* redirects are never followed — a 30x to an internal address is the
  standard way around a pre-flight check.

Corporate CAs: ``AI_OUTBOUND_TLS_CA_CERTS`` names a PEM bundle trusted in
addition to the public roots. A connection may also present a client
certificate (``client_tls``) to endpoints that ask for one.
"""
from __future__ import annotations

import asyncio
import logging
import os
import re
import ssl
import tempfile
from typing import Any, Mapping, Optional
from urllib.parse import urlsplit

import certifi
import httpx

from backend.common import netguard

from .types import LlmError

logger = logging.getLogger(__name__)

CA_BUNDLE_ENV = "AI_OUTBOUND_TLS_CA_CERTS"
_PROD = {"prod", "production"}
_ssl_cache: dict[str, ssl.SSLContext] = {}


def _ca_path() -> str:
    path = os.getenv(CA_BUNDLE_ENV, "").strip()
    return path[len("file://"):] if path.startswith("file://") else path


def _trusting(ctx: ssl.SSLContext, path: str) -> bool:
    """Add the corporate CA bundle at *path* to *ctx*; False when it cannot be loaded."""
    try:
        ctx.load_verify_locations(cafile=path)
    except (OSError, ssl.SSLError) as exc:
        logger.error("%s names %r, which cannot be loaded (%s); using the system roots.",
                     CA_BUNDLE_ENV, path, exc)
        return False
    return True


def _verify() -> ssl.SSLContext | bool:
    path = _ca_path()
    if not path:
        return True
    ctx = _ssl_cache.get(path)
    if ctx is None:
        ctx = ssl.create_default_context(cafile=certifi.where())
        if not _trusting(ctx, path):
            return True
        _ssl_cache[path] = ctx
    return ctx


# ── Client certificates (mutual TLS) ────────────────────────────────────

_PEM_BLOCK = re.compile(r"-----BEGIN ([A-Z0-9 ]+)-----(.*?)-----END \1-----", re.S)


def normalise_pem(text: str) -> str:
    """*text*'s PEM blocks, each body re-wrapped at 64 characters. A PEM pasted
    into a one-line field loses its line breaks; this puts them back."""
    blocks = []
    for label, body in _PEM_BLOCK.findall(text or ""):
        compact = re.sub(r"\s+", "", body)
        lines = [compact[i:i + 64] for i in range(0, len(compact), 64)]
        blocks.append("\n".join([f"-----BEGIN {label}-----", *lines, f"-----END {label}-----"]))
    return "\n".join(blocks) + ("\n" if blocks else "")


def client_tls(secrets: Mapping[str, Any]) -> Optional[ssl.SSLContext]:
    """A TLS context that presents the connection's client certificate, or
    ``None`` when it has none. Raises ``LlmError('not_configured')`` when the
    certificate or key cannot be loaded; the message never holds either."""
    raw_cert = str(secrets.get("clientCertificate") or "").strip()
    raw_key = str(secrets.get("clientKey") or "").strip()
    if not raw_cert and not raw_key:
        return None
    if not raw_cert or not raw_key:
        raise LlmError("not_configured", "A client certificate needs both the certificate and its key.")
    cert, key = normalise_pem(raw_cert), normalise_pem(raw_key)
    if not cert or not key:
        raise LlmError("not_configured", "The client certificate and its key must be in PEM form.")
    password = secrets.get("clientKeyPassword") or None
    ctx = ssl.create_default_context(cafile=certifi.where())
    path = _ca_path()
    if path:
        _trusting(ctx, path)
    # The ssl module loads a certificate only from a file: write it where only
    # this process can read it, and remove it at once.
    fd, name = tempfile.mkstemp(prefix="ai-client-", suffix=".pem")
    try:
        with os.fdopen(fd, "w") as handle:
            handle.write(cert + key)
        ctx.load_cert_chain(certfile=name, password=password)
    except (ssl.SSLError, ValueError) as exc:
        raise LlmError(
            "not_configured",
            "The client certificate or its key could not be loaded: check that they are PEM, "
            "that they match, and the key's password.",
        ) from exc
    finally:
        try:
            os.unlink(name)
        except OSError:
            pass
    return ctx


def check_destination(url: str, allow_hosts: frozenset[str]) -> None:
    """Raise ``LlmError('refused_destination')`` unless *url* may be reached."""
    parts = urlsplit(url)
    scheme = (parts.scheme or "").lower()
    if scheme not in ("http", "https"):
        raise LlmError("refused_destination", f"{scheme or 'relative'!r} URLs cannot be called.")
    if scheme == "http" and os.getenv("ENV", "dev").strip().lower() in _PROD:
        raise LlmError(
            "refused_destination",
            "Plain http is refused in production: a model endpoint sees your questions and data.",
        )
    try:
        netguard.assert_url_connectable(url, allow_hosts=allow_hosts)
    except netguard.AddressRefused as exc:
        hint = (
            " Ask an operator to add it to AI_EGRESS_ALLOWED_HOSTS."
            if exc.reason == "private_address_not_allowlisted" else ""
        )
        raise LlmError("refused_destination", f"{exc}{hint}") from exc


class GuardedClient:
    """An ``httpx.AsyncClient`` whose every request is checked first.

    ``transport`` is for tests (an ``httpx.MockTransport``); with one set the
    address check is skipped, since nothing leaves the process.
    """

    def __init__(
        self, *, allow_hosts: frozenset[str] = frozenset(), timeout: float = 60.0,
        transport: Optional[httpx.AsyncBaseTransport] = None,
        client_tls: Optional[ssl.SSLContext] = None,
    ) -> None:
        self._allow = allow_hosts
        self._checked = transport is None
        self._client = httpx.AsyncClient(
            timeout=httpx.Timeout(timeout, connect=min(10.0, timeout)),
            follow_redirects=False,
            verify=(client_tls or _verify()) if transport is None else True,
            transport=transport,
        )

    async def _check(self, url: str) -> None:
        if self._checked:
            await asyncio.to_thread(check_destination, url, self._allow)

    async def request(self, method: str, url: str, **kwargs) -> httpx.Response:
        await self._check(url)
        try:
            return await self._client.request(method, url, **kwargs)
        except httpx.ConnectTimeout as exc:
            raise LlmError("unavailable", "The endpoint could not be reached (ConnectTimeout).") from exc
        except httpx.TimeoutException as exc:
            raise LlmError("timeout", "The endpoint did not answer in time.") from exc
        except httpx.HTTPError as exc:
            raise LlmError("unavailable", f"The endpoint could not be reached ({type(exc).__name__}).") from exc

    def stream(self, method: str, url: str, **kwargs):
        """An async context manager over a streamed response; checked first."""
        return _StreamContext(self, method, url, kwargs)

    async def aclose(self) -> None:
        await self._client.aclose()


class _StreamContext:
    def __init__(self, owner: GuardedClient, method: str, url: str, kwargs: dict) -> None:
        self._owner, self._method, self._url, self._kwargs = owner, method, url, kwargs
        self._cm = None

    async def __aenter__(self) -> httpx.Response:
        await self._owner._check(self._url)
        self._cm = self._owner._client.stream(self._method, self._url, **self._kwargs)
        try:
            return await self._cm.__aenter__()
        except httpx.ConnectTimeout as exc:
            raise LlmError("unavailable", "The endpoint could not be reached (ConnectTimeout).") from exc
        except httpx.TimeoutException as exc:
            raise LlmError("timeout", "The endpoint did not answer in time.") from exc
        except httpx.HTTPError as exc:
            raise LlmError("unavailable", f"The endpoint could not be reached ({type(exc).__name__}).") from exc

    async def __aexit__(self, *exc_info):
        if self._cm is not None:
            return await self._cm.__aexit__(*exc_info)
        return False
