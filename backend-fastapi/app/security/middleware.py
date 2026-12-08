import asyncio

import jwt
from starlette.responses import JSONResponse

from app.security.jwks import KeySetUnavailable
from app.security.models import AuthnMode, Permission, RequestPrincipal
from app.security.permissions import principal_context

PUBLIC_PATHS = {"/healthz", "/health", "/api/health"}

# 인증 off 단일 사용자 주체. 요청 헤더·body의 사용자 ID는 신뢰하지 않는다.
AUTH_DISABLED_PRINCIPAL = RequestPrincipal(
    "auth-disabled",
    AuthnMode.DISABLED,
    True,
    frozenset(
        {
            Permission("SYSTEM", "ONTOLOGY", "MANAGE"),
            Permission("SYSTEM", "ONTOLOGY", "APPROVE"),
        }
    ),
)


def auth_disabled_hosts(settings):
    return [h.strip().lower() for h in settings.auth_disabled_allowed_hosts.split(",") if h.strip()]


def _is_public(scope):
    path = scope.get("path", "")
    if path in PUBLIC_PATHS:
        return True
    # 정적 관리 화면에는 데이터·비밀이 없다. API 호출은 각 경로의 인증을 그대로 받는다.
    admin = path == "/admin" or path.startswith("/admin/")
    return admin and scope.get("method") in {"GET", "HEAD"}


def _header(scope, name):
    return [v for k, v in scope.get("headers", []) if k.lower() == name]


def _forbidden(message):
    return JSONResponse({"detail": message}, status_code=403)


class SecurityMiddleware:
    def __init__(self, app, authentication, settings=None):
        self.app, self.authentication = app, authentication
        self.auth_enabled = settings is None or settings.auth_enabled
        if not self.auth_enabled:
            self.hosts = set(auth_disabled_hosts(settings))
            self.origins = {f"http://{host}" for host in self.hosts}

    def _reject_unlisted(self, scope):
        # 목록을 지정한 경우에만 DNS rebinding·외부 페이지 요청을 막는다. 접속자는 제한하지 않는다.
        hosts = _header(scope, b"host")
        if len(hosts) != 1 or hosts[0].decode("latin-1").lower() not in self.hosts:
            return _forbidden("허용되지 않은 Host입니다")
        origins = _header(scope, b"origin")
        if origins and (
            len(origins) != 1 or origins[0].decode("latin-1").lower() not in self.origins
        ):
            return _forbidden("허용되지 않은 Origin입니다")
        return None

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        if not self.auth_enabled:
            rejected = self.hosts and self._reject_unlisted(scope)
            if rejected:
                await rejected(scope, receive, send)
                return
            if _is_public(scope):
                await self.app(scope, receive, send)
                return
            await self._run(scope, receive, send, AUTH_DISABLED_PRINCIPAL)
            return
        if _is_public(scope):
            await self.app(scope, receive, send)
            return
        headers = _header(scope, b"authorization")
        try:
            if len(headers) != 1:
                raise ValueError()
            scheme, token = headers[0].decode("ascii").split(" ", 1)
            if scheme.lower() != "bearer" or not token or " " in token:
                raise ValueError()
            # JWKS 재조회가 네트워크를 기다릴 수 있어 이벤트 루프 밖에서 검증한다.
            principal = await asyncio.to_thread(self.authentication.authenticate, token)
        except KeySetUnavailable:
            await JSONResponse({"detail": "인증 키를 확인할 수 없습니다"}, status_code=503)(
                scope, receive, send
            )
            return
        except (ValueError, TypeError, KeyError, jwt.PyJWTError):
            await JSONResponse(
                {"detail": "유효한 서비스 인증이 필요합니다"},
                status_code=401,
                headers={"WWW-Authenticate": "Bearer"},
            )(scope, receive, send)
            return
        await self._run(scope, receive, send, principal)

    async def _run(self, scope, receive, send, principal):
        scope.setdefault("state", {})["principal"] = principal
        context = principal_context.set(principal)
        try:
            await self.app(scope, receive, send)
        finally:
            principal_context.reset(context)
