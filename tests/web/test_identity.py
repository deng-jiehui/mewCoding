"""离线签发的短期访问凭据，通过真实签名和端到端租户隔离验收。"""

import json
import os
import secrets
import time

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from pydantic import ValidationError

from mewcode.web.api import Settings, create_app

from .test_assistant import reply
from .test_service import auth, client


@pytest.fixture(scope="module")
def pair():
    private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    public = (
        private.public_key()
        .public_bytes(
            serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
        )
        .decode()
    )
    return private, public


def identity(pair, group):
    return {
        "issuer": "https://id.example.org/realms/mew",
        "audience": "mew-api",
        "public_keys": {"summer": pair[1]},
        "tenants": [group, group + "-2"],
    }


def token(pair, group, kid="summer", **overrides):
    now = int(time.time())
    values = {
        "iss": "https://id.example.org/realms/mew",
        "aud": "mew-api",
        "iat": now,
        "exp": now + 300,
        "scope": "openid mew:chat",
        "sub": "alice",
        "tenant_id": group,
        **overrides,
    }
    return jwt.encode(
        values, pair[0], algorithm="RS256", headers={"kid": kid, "typ": "at+jwt"}
    )


async def test_oidc_access_token_owner_and_private_history(pair, tmp_path, monkeypatch):
    group = secrets.token_hex(8)
    monkeypatch.delenv("MEW_WEB_CREDENTIALS", raising=False)
    monkeypatch.setenv("MEW_WEB_JWT", json.dumps(identity(pair, group)))
    monkeypatch.setenv(
        "MEW_WEB_DATABASE_URL",
        os.getenv("MEW_TEST_DATABASE_URL") or f"sqlite:///{tmp_path / 'ids.db'}",
    )
    monkeypatch.setenv("MEW_WEB_MODEL", "test")
    calls = []

    def upstream(request):
        calls.append(request)
        assert "Authorization" not in request.headers
        return reply("hello")

    app = create_app(Settings.from_env(), transport=httpx.MockTransport(upstream))
    async with client(app) as c:
        headers = {**auth(token(pair, group)), "X-Tenant": group + "-2"}
        first = await c.post("/v1/chat", headers=headers, json={"message": "hi"})
        assert first.status_code == 200
        target = "/v1/conversations/" + first.json()["conversation_id"]
        assert (
            await c.get(target, headers=auth(token(pair, group)))
        ).status_code == 200
        for changes in [{"tenant_id": group + "-2"}, {"sub": "bob"}]:
            assert (
                await c.get(target, headers=auth(token(pair, group, **changes)))
            ).status_code == 404
        for bad in [
            {"aud": "another-service"},
            {"iss": "https://elsewhere.example.org"},
            {"sub": ""},
            {"exp": 0},
            {"iat": int(time.time()) + 120},
            {"tenant_id": "not-enrolled"},
            {"scope": "openid profile"},
            {"kid": "old"},
            {"tenant_id": None},
        ]:
            value = token(pair, group, **bad)
            res = await c.post("/v1/chat", headers=auth(value), json={"message": "hi"})
            assert res.status_code == 401 and value not in res.text
            assert res.headers["www-authenticate"] == "Bearer"
        assert len(calls) == 1


def test_missing_invalid_or_ambiguous_identity_sources_fail_closed(pair):
    cfg = identity(pair, "alpha")
    for extra in [
        {"jwt": {**cfg, "public_keys": {"x": "invalid"}}},
        {"jwt": {**cfg, "tenants": []}},
        {
            "jwt": cfg,
            "credentials": [{"token": "a" * 40, "tenant": "alpha", "user": "u"}],
        },
    ]:
        with pytest.raises(ValidationError):
            Settings(database_url="sqlite:///db-name", **extra)
