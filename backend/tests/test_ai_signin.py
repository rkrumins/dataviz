"""Signing in to a model gateway with a service account: a refused password
is not retried per question, expiries in any common form schedule the
renewal, the endpoint's reason is shown, tokens come from a body, a header
or JSON, and a client certificate can be presented.

Everything runs against ``httpx.MockTransport``; nothing leaves the process.
"""
from __future__ import annotations

import asyncio
import base64
import datetime as dt
import json
import ssl
import time

import httpx
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from backend.ai_service import connections
from backend.ai_service.llm.auth import describe_auth_fields
from backend.ai_service.llm.auth.strategies import (
    CLIENT_CERT_SECRETS, REFUSED_HOLD_SECONDS, SECRET_FIELDS, TokenCache, jwt_lifetime, lifetime_from,
)
from backend.ai_service.llm.egress import client_tls, normalise_pem
from backend.ai_service.llm.provider import ConnectionSpec, build_provider
from backend.ai_service.llm.types import ChatMessage, CompletionRequest, LlmError

OK = {"choices": [{"message": {"content": "ok"}}]}


def _provider(handler, auth_config, secrets=None):
    spec = ConnectionSpec(
        id="gw", name="gateway", kind="openai_compatible", base_url="https://gw.example/v1",
        auth_type="token_mint",
        auth_config={"tokenUrl": "https://idp.example/token", "username": "svc-ai", **auth_config},
        secrets=secrets if secrets is not None else {"password": "s3cret-pass"},
        options={}, models={"chat": "m"},
    )
    return build_provider(spec, allow_hosts=frozenset(), timeout=5, transport=httpx.MockTransport(handler))


async def _ask(provider):
    return await provider.complete(CompletionRequest([ChatMessage("user", "x")]))


def _gateway(token_answer, logins: list, status=200):
    """A token endpoint answering *token_answer* (a dict, a str, or an
    ``httpx.Response``), and a model that wants any bearer token."""
    def handler(request):
        if request.url.path == "/token":
            logins.append(request.content.decode())
            if isinstance(token_answer, httpx.Response):
                return token_answer
            if isinstance(token_answer, str):
                return httpx.Response(status, text=token_answer)
            return httpx.Response(status, json=token_answer)
        if not request.headers.get("authorization", "").startswith("Bearer "):
            return httpx.Response(401)
        return httpx.Response(200, json=OK)
    return handler


def _jwt(exp: float) -> str:
    def part(d):
        return base64.urlsafe_b64encode(json.dumps(d).encode()).rstrip(b"=").decode()
    return f"{part({'alg': 'none'})}.{part({'sub': 'svc-ai', 'exp': exp})}.sig"


# ── A refused sign-in is held ───────────────────────────────────────────


async def test_a_wrong_password_costs_one_login_not_one_per_question():
    logins: list = []
    provider = _provider(_gateway({"error": "invalid_grant"}, logins, status=400), {})
    results = await asyncio.gather(*[_ask(provider) for _ in range(10)], return_exceptions=True)
    assert all(isinstance(r, LlmError) and r.code == "auth" for r in results)
    for _ in range(5):
        with pytest.raises(LlmError):
            await _ask(provider)
    assert len(logins) == 1


async def test_the_hold_ends_and_a_success_clears_it():
    clock = [0.0]
    answers = [LlmError("auth", "refused", status=401), ("tok", 100.0)]
    calls = []

    async def mint():
        calls.append(1)
        answer = answers[len(calls) - 1]
        if isinstance(answer, LlmError):
            raise answer
        return answer

    cache = TokenCache(mint, now=lambda: clock[0])
    with pytest.raises(LlmError):
        await cache.get()
    clock[0] = REFUSED_HOLD_SECONDS - 1
    with pytest.raises(LlmError) as held:
        await cache.get()
    assert held.value.code == "auth" and len(calls) == 1
    clock[0] = REFUSED_HOLD_SECONDS + 1
    assert await cache.get() == "tok" and len(calls) == 2


async def test_an_endpoint_that_is_down_is_left_alone_briefly():
    clock = [0.0]
    calls = []

    async def mint():
        calls.append(1)
        raise LlmError("unavailable", "down", status=503)

    cache = TokenCache(mint, now=lambda: clock[0])
    for _ in range(3):
        with pytest.raises(LlmError):
            await cache.get()
    assert len(calls) == 1
    clock[0] = 6
    with pytest.raises(LlmError):
        await cache.get()
    assert len(calls) == 2


async def test_a_request_the_endpoint_rejects_is_not_held():
    calls = []

    async def mint():
        calls.append(1)
        raise LlmError("bad_request", "no", status=400)

    cache = TokenCache(mint)
    for _ in range(2):
        with pytest.raises(LlmError):
            await cache.get()
    assert len(calls) == 2


# ── Why it was refused ──────────────────────────────────────────────────


async def test_the_endpoint_says_why_without_echoing_the_password():
    logins: list = []
    answer = {"error": "invalid_grant", "error_description": "Password expired for svc-ai (s3cret-pass)\n"}
    provider = _provider(_gateway(answer, logins, status=400), {})
    with pytest.raises(LlmError) as info:
        await _ask(provider)
    message = str(info.value)
    assert info.value.code == "auth"
    assert "invalid_grant" in message and "Password expired" in message
    assert "s3cret-pass" not in message and "\n" not in message


async def test_a_refusal_without_a_json_body_still_reads_cleanly():
    logins: list = []
    provider = _provider(_gateway(httpx.Response(502, text="<html>bad gateway</html>"), logins), {})
    with pytest.raises(LlmError) as info:
        await _ask(provider)
    assert info.value.code == "unavailable" and "HTTP 502" in str(info.value)
    assert "html" not in str(info.value)


# ── Expiry, in whatever form the answer gives it ────────────────────────


NOW = 1_700_000_000.0  # 2023-11-14T22:13:20Z


@pytest.mark.parametrize("value,expected", [
    (300, 300),
    ("300", 300),
    (NOW + 900, 900),                       # a Unix time in seconds
    ((NOW + 900) * 1000, 900),              # … in milliseconds
    (str(int(NOW + 900)), 900),
    ("2023-11-14T22:28:20Z", 900),          # ISO-8601
    ("2023-11-14T22:28:20+00:00", 900),
    ("2023-11-14T22:28:20", 900),           # no zone: taken as UTC
    (None, None), ("", None), ("soon", None), (True, None), ({"in": 5}, None),
])
def test_lifetime_from(value, expected):
    got = lifetime_from(value, now=NOW)
    if expected is None:
        assert got is None
    else:
        assert got == pytest.approx(expected, abs=0.01)


def test_jwt_lifetime_reads_exp_and_ignores_what_is_not_a_jwt():
    assert jwt_lifetime(_jwt(1300), now=1000) == pytest.approx(300)
    assert jwt_lifetime("opaque-token") is None
    assert jwt_lifetime("a.b.c") is None


@pytest.mark.parametrize("answer,config,source,life", [
    ({"access_token": "A", "expires_in": 300}, {}, "answer", 300),
    ({"token": "B", "expires_at": "EPOCH+900"}, {"tokenPath": "token", "expiresPath": "expires_at"}, "answer", 900),
    ({"access_token": "JWT"}, {"expiresPath": ""}, "jwt", 600),
    ({"access_token": "C"}, {"expiresPath": "", "defaultTtlSeconds": 1200}, "default", 1200),
])
async def test_the_renewal_follows_the_expiry_the_answer_gives(answer, config, source, life):
    answer = dict(answer)
    if answer.get("expires_at") == "EPOCH+900":
        answer["expires_at"] = int(time.time()) + 900
    if answer.get("access_token") == "JWT":
        answer["access_token"] = _jwt(time.time() + 600)
    logins: list = []
    provider = _provider(_gateway(answer, logins), config)
    report = await provider.sign_in()
    assert report["lifetimeFrom"] == source
    assert report["lifetimeSeconds"] == pytest.approx(life, abs=2)
    assert report["renewsAfterSeconds"] == pytest.approx(life * 0.8, abs=2)
    await _ask(provider)
    await _ask(provider)
    assert len(logins) == 1


# ── Where the token is ──────────────────────────────────────────────────


async def test_a_token_as_the_whole_body():
    logins: list = []
    provider = _provider(_gateway("  eyJplain.token.value \n", logins), {"tokenFrom": "text"})
    assert (await _ask(provider)).text == "ok"


async def test_a_token_in_a_response_header():
    logins: list = []
    answer = httpx.Response(204, headers={"X-Auth-Token": "Bearer hdr-token"})
    seen = {}

    def handler(request):
        if request.url.path == "/token":
            logins.append(1)
            return answer
        seen["auth"] = request.headers.get("authorization")
        return httpx.Response(200, json=OK)

    provider = _provider(handler, {"tokenFrom": "header", "tokenResponseHeader": "X-Auth-Token"})
    await _ask(provider)
    assert seen["auth"] == "Bearer hdr-token"


async def test_an_answer_without_a_token_says_where_it_looked():
    logins: list = []
    provider = _provider(_gateway({"nothing": 1}, logins), {"tokenPath": "data.jwt"})
    with pytest.raises(LlmError) as info:
        await _ask(provider)
    assert info.value.code == "protocol" and "data.jwt" in str(info.value)


def test_a_header_token_needs_the_header_named():
    with pytest.raises(LlmError):
        _provider(lambda r: httpx.Response(200), {"tokenFrom": "header"})
    with pytest.raises(LlmError):
        _provider(lambda r: httpx.Response(200), {"tokenFrom": "xml"})


# ── Client certificates ─────────────────────────────────────────────────


def _certificate() -> tuple[str, str]:
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "svc-ai")])
    now = dt.datetime.now(dt.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name)
            .public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(now).not_valid_after(now + dt.timedelta(days=1))
            .sign(key, hashes.SHA256()))
    return (cert.public_bytes(serialization.Encoding.PEM).decode(),
            key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                              serialization.NoEncryption()).decode())


def test_a_client_certificate_loads_even_pasted_on_one_line():
    cert, key = _certificate()
    assert isinstance(client_tls({"clientCertificate": cert, "clientKey": key}), ssl.SSLContext)
    one_line = {"clientCertificate": cert.replace("\n", ""), "clientKey": key.replace("\n", " ")}
    assert isinstance(client_tls(one_line), ssl.SSLContext)
    assert normalise_pem(one_line["clientCertificate"]) == cert


def test_a_client_certificate_that_cannot_be_used_is_refused_without_echoing_it():
    cert, key = _certificate()
    _, other_key = _certificate()
    assert client_tls({}) is None
    for secrets in ({"clientCertificate": cert}, {"clientCertificate": cert, "clientKey": other_key},
                    {"clientCertificate": "not a pem", "clientKey": "nor this"}):
        with pytest.raises(LlmError) as info:
            client_tls(secrets)
        assert info.value.code == "not_configured"
        assert "BEGIN" not in str(info.value)


def test_every_method_may_carry_a_client_certificate_and_it_stays_secret():
    for spec in describe_auth_fields().values():
        assert set(CLIENT_CERT_SECRETS) <= set(spec["secrets"])
    assert set(CLIENT_CERT_SECRETS) <= SECRET_FIELDS


def test_a_connection_with_a_bad_certificate_is_not_saved():
    body = connections.ConnectionInput(
        name="gw", baseUrl="https://gw.example/v1", authType="none", models={"chat": "m"},
        secrets={"clientCertificate": "-----BEGIN CERTIFICATE-----AAAA-----END CERTIFICATE-----",
                 "clientKey": "-----BEGIN PRIVATE KEY-----AAAA-----END PRIVATE KEY-----"},
    )
    with pytest.raises(connections.ConnectionInvalid):
        connections._validate(connections._merge(None, body))
    cert, key = _certificate()
    body = connections.ConnectionInput(
        name="gw", baseUrl="https://gw.example/v1", authType="none", models={"chat": "m"},
        secrets={"clientCertificate": cert, "clientKey": key},
    )
    connections._validate(connections._merge(None, body))


# ── The connection test ─────────────────────────────────────────────────


async def test_the_connection_test_reports_the_sign_in_first():
    logins: list = []
    provider = _provider(_gateway({"access_token": "A", "expires_in": 300}, logins), {})
    report = await connections.probe(provider)
    sign_in = report["checks"][0]
    assert sign_in["name"] == "sign-in" and sign_in["ok"]
    assert sign_in["detail"]["lifetimeSeconds"] == 300 and sign_in["detail"]["lifetimeFrom"] == "answer"

    refused = _provider(_gateway({"error": "invalid_client"}, [], status=401), {})
    report = await connections.probe(refused)
    assert [c["name"] for c in report["checks"]] == ["sign-in"]
    assert not report["ok"] and report["checks"][0]["code"] == "auth"


def test_a_stored_certificate_shows_as_configured_never_as_its_value():
    from backend.ai_service.models import AiLlmConnectionORM
    from backend.common import credential_crypto

    cert, key = _certificate()
    row = AiLlmConnectionORM(
        id="llm_1", name="gw", kind="openai_compatible", base_url="https://gw.example/v1",
        auth_type="none", auth_config="{}", extra_headers="{}", options="{}", models='{"chat": "m"}',
        enabled=True, secrets_encrypted=credential_crypto.encrypt({"clientCertificate": cert, "clientKey": key}),
    )
    shown = connections.public(row)
    assert shown["secrets"] == {"clientCertificate": {"configured": True}, "clientKey": {"configured": True}}
    assert "BEGIN" not in json.dumps(shown)
