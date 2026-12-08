"""auth 서버 ES256 토큰(JWKS)과 전환 기간의 HS256 위임 토큰을 검증한다.

ES256 토큰은 auth 서버가 ROLE 기반으로 발급한 permissions를 그대로 사용한다.
HS256 위임 토큰은 기존처럼 서비스 소유 grant와의 교집합만 허용한다.
승인은 사람·에이전트를 구별하지 않고 SYSTEM/ONTOLOGY/APPROVE 권한만 본다(AGENT-388).
"""

import json
import logging
import time

import jwt

from app.security.jwks import JwksKeys, JwksVerifier
from app.security.models import AuthnMode, Permission, RequestPrincipal

logger = logging.getLogger(__name__)


def permissions(value):
    if not isinstance(value, list) or len(value) > 1000:
        raise ValueError("Invalid permission list")
    result = set()
    for item in value:
        if (
            not isinstance(item, dict)
            or set(item) != {"resource_type", "resource_id", "action_code"}
            or not all(isinstance(v, str) and v.strip() for v in item.values())
        ):
            raise ValueError("Invalid permission")
        result.add(Permission(**item))
    return frozenset(result)


def intersect(claimed, granted):
    result = set()
    for claim in claimed:
        for grant in granted:
            if (claim.resource_type, claim.action_code) != (grant.resource_type, grant.action_code):
                continue
            if claim.resource_id == grant.resource_id or grant.resource_id == "*":
                result.add(claim)
            elif claim.resource_id == "*":
                result.add(grant)
    return frozenset(result)


class Authentication:
    def __init__(self, settings):
        self.enabled = settings.auth_enabled
        if not self.enabled:
            # JWT 설정이 함께 있어도 검증하지 않는다. 노출 제한은 SecurityMiddleware가 맡는다.
            logger.warning("AUTH_ENABLED=false: JWT를 검증하지 않는 단일 사용자 로컬 모드입니다")
            return
        jwks_url = settings.auth_jwks_url.strip()
        self.jwks = None
        if jwks_url:
            try:
                self.jwks = JwksVerifier(
                    JwksKeys(jwks_url), settings.auth_issuer, settings.jwt_audience
                )
            except ValueError as error:
                raise ValueError("Invalid JWT service configuration") from error
        # 0.2.1까지의 human_review 검토 키는 더 이상 쓰지 않는다. 남아 있어도 시작은 막지 않는다.
        if settings.jwt_review_keys_json.strip() not in {"", "{}"}:
            logger.warning("JWT_REVIEW_KEYS_JSON은 더 이상 사용하지 않아 무시합니다")
        # HS256은 JWT_KEYS_JSON을 설정한 동안만 받는다. 비우면 ES256 JWKS만 허용한다.
        self.legacy = settings.jwt_keys_json.strip() not in {"", "{}"}
        if self.legacy:
            self._configure_legacy(settings)
        elif self.jwks is None:
            raise ValueError("Invalid JWT service configuration")

    def _configure_legacy(self, settings):
        self.issuer, self.audience = settings.jwt_issuer, settings.jwt_audience
        try:
            self.keys = json.loads(settings.jwt_keys_json)
            grants = json.loads(settings.jwt_grants_json)
            if not self.issuer or not self.audience or not isinstance(self.keys, dict):
                raise ValueError()
            if not self.keys or any(
                not isinstance(k, str) or not k or not isinstance(v, str) or len(v.encode()) < 32
                for k, v in self.keys.items()
            ):
                raise ValueError()
            if not isinstance(grants, dict) or any(
                not isinstance(actor, str) or not actor.strip() for actor in grants
            ):
                raise ValueError()
            self.grants = {actor: permissions(values) for actor, values in grants.items()}
        except (ValueError, TypeError) as error:
            raise ValueError("Invalid JWT service configuration") from error

    def authenticate(self, token):
        if not self.enabled or len(token) > 65536:
            raise ValueError("Invalid token")
        header = jwt.get_unverified_header(token)
        if self.jwks is not None and header.get("alg") == "ES256":
            claims = self.jwks.claims(token, header)
            return RequestPrincipal(
                claims["sub"], AuthnMode.JWT, True, permissions(claims["permissions"])
            )
        if not self.legacy:
            raise ValueError("Invalid token")
        if header.get("alg") != "HS256" or header.get("kid") not in self.keys:
            raise ValueError("Invalid token")
        claims = jwt.decode(
            token,
            self.keys[header["kid"]],
            algorithms=["HS256"],
            issuer=self.issuer,
            audience=self.audience,
            options={
                "require": ["sub", "iss", "aud", "iat", "exp", "permissions"],
                "strict_aud": True,
            },
        )
        issued, expires = claims["iat"], claims["exp"]
        if (
            type(issued) is not int
            or type(expires) is not int
            or issued > time.time()
            or not 0 < expires - issued <= 300
        ):
            raise ValueError("Invalid token lifetime")
        actor = claims["sub"]
        if not isinstance(actor, str) or not actor.strip():
            raise ValueError("Invalid subject")
        effective = intersect(permissions(claims["permissions"]), self.grants.get(actor, ()))
        return RequestPrincipal(actor, AuthnMode.JWT, True, effective)
