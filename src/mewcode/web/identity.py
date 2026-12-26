"""网关访问令牌验证。只使用管理员配置的公钥，令牌不能指定密钥地址。"""

from __future__ import annotations

import re
from typing import Annotated
from urllib.parse import urlsplit

import jwt
from cryptography.exceptions import UnsupportedAlgorithm
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from pydantic import BaseModel, ConfigDict, Field, PrivateAttr, model_validator

from .store import Owner

AccountID = Annotated[str, Field(pattern=r"^[\w.-]{1,96}$")]


class AccessTokens(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    issuer: str
    audience: str = Field(min_length=1, max_length=256)
    public_keys: dict[str, str] = Field(min_length=1, max_length=16, repr=False)
    tenants: list[AccountID] = Field(min_length=1)
    scope: str = Field(default="mew:chat", pattern=r"^\S{1,80}$")
    _keys: dict[str, rsa.RSAPublicKey] = PrivateAttr(default_factory=dict)

    @model_validator(mode="after")
    def configured(self):
        url = urlsplit(self.issuer)
        if (
            url.scheme != "https"
            or not url.hostname
            or url.username
            or url.query
            or url.fragment
        ):
            raise ValueError("签发方须为明确的 HTTPS 地址")
        for kid, pem in self.public_keys.items():
            if not kid or len(kid) > 128:
                raise ValueError("公钥标识无效")
            try:
                key = serialization.load_pem_public_key(pem.encode("ascii"))
            except (ValueError, UnsupportedAlgorithm):
                raise ValueError("无法读取签名公钥") from None
            if not isinstance(key, rsa.RSAPublicKey) or key.key_size < 2048:
                raise ValueError("请使用至少 2048 位的 RSA 公钥")
            self._keys[kid] = key
        return self

    def verify(self, token: str) -> Owner | None:
        if len(token) > 8192 or not token.isascii():
            return None
        try:
            # 未验签头部仅用于选择本地公钥，身份信息一律取自验证后的载荷。
            header = jwt.get_unverified_header(token)
            key = self._keys.get(header.get("kid"))
            if not key or str(header.get("typ", "")).lower() not in {
                "at+jwt",
                "application/at+jwt",
                "jwt",
            }:
                return None
            payload = jwt.decode(
                token,
                key,
                algorithms=["RS256"],
                issuer=self.issuer,
                audience=self.audience,
                options={
                    "require": ["exp", "iat", "sub", "iss", "aud", "tenant_id", "scope"]
                },
            )
        except (jwt.PyJWTError, ValueError, TypeError, OverflowError, RecursionError):
            return None
        user, tenant, scope = payload["sub"], payload["tenant_id"], payload["scope"]
        if (
            not isinstance(user, str)
            or not re.fullmatch(r"[\w.-]{1,96}", user)
            or not isinstance(tenant, str)
            or tenant not in self.tenants
            or not isinstance(scope, str)
            or self.scope not in scope.split()
        ):
            return None
        return Owner(tenant, user)
