"""auth 서버 ES256 access token을 JWKS 공개키로 검증한다."""

import json
import threading
import time
import urllib.request
from urllib.parse import urlsplit

import jwt

ALGORITHM = "ES256"
MAX_LIFETIME_SECONDS = 300
# 서버 간 시계 차이로 방금 발급된 토큰을 거절하지 않도록 iat만 허용 오차를 둔다.
CLOCK_SKEW_SECONDS = 30
# auth 서버의 JWKS 응답 max-age와 같다.
CACHE_SECONDS = 300
# 모르는 kid 토큰을 반복 전송해 auth 서버를 두드리지 못하게 재조회 간격을 제한한다.
MIN_REFRESH_SECONDS = 30
# JWKS 장애 중 이전 키를 계속 쓰는 상한. 제거된 키가 오래 유효하지 않게 한다.
MAX_STALE_SECONDS = 900
MAX_JWKS_BYTES = 65536
# 대리 발급 토큰의 act.sub로 허용하는 auth 등록 클라이언트.
TRUSTED_ACTORS = frozenset({"seed"})


class KeySetUnavailable(Exception):
    """JWKS를 받을 수 없고 사용할 수 있는 이전 키도 없다."""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


# 환경 프록시(HTTP(S)_PROXY)를 거치지 않고 설정한 JWKS 주소로 직접 연결한다.
_opener = urllib.request.build_opener(_NoRedirect, urllib.request.ProxyHandler({}))


def validate_jwks_url(url: str) -> str:
    parsed = urlsplit(url)
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.hostname
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError("Invalid JWKS URL")
    return url


def fetch_jwks(url: str) -> dict:
    request = urllib.request.Request(url, headers={"Accept": "application/json"})
    with _opener.open(request, timeout=5) as response:
        if response.status != 200:
            raise ValueError("JWKS fetch failed")
        body = response.read(MAX_JWKS_BYTES + 1)
    if len(body) > MAX_JWKS_BYTES:
        raise ValueError("JWKS too large")
    return json.loads(body)


def parse_jwks(document) -> dict:
    if not isinstance(document, dict) or not isinstance(document.get("keys"), list):
        raise ValueError("Invalid JWKS")
    keys = {}
    for item in document["keys"]:
        # 공개 P-256 서명 키만 받는다. 형식이 다른 항목은 건너뛰어 다른 키의 검증을 막지 않는다.
        if (
            not isinstance(item, dict)
            or not isinstance(item.get("kid"), str)
            or not item["kid"]
            or item.get("kty") != "EC"
            or item.get("crv") != "P-256"
            or item.get("alg", ALGORITHM) != ALGORITHM
            or item.get("use", "sig") != "sig"
            or "d" in item
        ):
            continue
        try:
            keys[item["kid"]] = jwt.PyJWK(item, algorithm=ALGORITHM).key
        except (jwt.PyJWTError, ValueError, TypeError):
            continue
    return keys


class JwksKeys:
    """kid → 공개키 캐시. 주기 만료와 모르는 kid에서 다시 받는다."""

    def __init__(self, url: str, fetch=None, clock=time.monotonic):
        self.url = validate_jwks_url(url)
        self._fetch, self._clock = fetch or fetch_jwks, clock
        self._lock = threading.Lock()
        # 조회 중에도 이미 아는 kid 검증은 기다리지 않도록 조회는 별도 lock에서 한 번만 한다.
        self._refresh_lock = threading.Lock()
        self._keys: dict = {}
        self._loaded_at: float | None = None
        self._attempted_at: float | None = None

    def _refresh(self) -> None:
        try:
            keys = parse_jwks(self._fetch(self.url))
        except Exception:  # noqa: BLE001 - 네트워크·형식 오류는 모두 이전 키 유지로 처리한다.
            return
        with self._lock:
            self._keys, self._loaded_at = keys, self._clock()

    def get(self, kid: str):
        with self._lock:
            now = self._clock()
            attempted = self._attempted_at
            can_retry = attempted is None or now - attempted >= MIN_REFRESH_SECONDS
            expired = self._loaded_at is None or now - self._loaded_at >= CACHE_SECONDS
            # 조회 권한을 같은 lock 안에서 잡아 대기 요청이 조회 시작 전에 지나가지 않게 한다.
            refresh = (
                can_retry
                and (expired or kid not in self._keys)
                and self._refresh_lock.acquire(blocking=False)
            )
            if refresh:
                self._attempted_at = now
            known = kid in self._keys
        if refresh:
            try:
                self._refresh()
            finally:
                self._refresh_lock.release()
        elif not known:
            # 다른 요청의 조회가 진행 중이면 그 결과를 기다린다.
            with self._refresh_lock:
                pass
        with self._lock:
            if self._loaded_at is None or self._clock() - self._loaded_at >= MAX_STALE_SECONDS:
                raise KeySetUnavailable()
            return self._keys.get(kid)


class JwksVerifier:
    def __init__(self, keys: JwksKeys, issuer: str, audience: str):
        if not issuer or not audience:
            raise ValueError("Invalid JWKS configuration")
        self.keys, self.issuer, self.audience = keys, issuer, audience

    def claims(self, token: str, header: dict) -> dict:
        kid = header.get("kid")
        if header.get("alg") != ALGORITHM or not isinstance(kid, str) or not kid:
            raise ValueError("Invalid token")
        key = self.keys.get(kid)
        if key is None:
            raise ValueError("Invalid token")
        claims = jwt.decode(
            token,
            key,
            algorithms=[ALGORITHM],
            issuer=self.issuer,
            audience=self.audience,
            options={
                "require": ["sub", "iss", "aud", "iat", "exp", "jti", "type", "permissions"],
                "verify_iat": False,
            },
        )
        issued, expires = claims["iat"], claims["exp"]
        if (
            type(issued) is not int
            or type(expires) is not int
            or issued > time.time() + CLOCK_SKEW_SECONDS
            or not 0 < expires - issued <= MAX_LIFETIME_SECONDS
        ):
            raise ValueError("Invalid token lifetime")
        # 파일 접근 쿠키 토큰과 비밀번호 변경 전 토큰은 서비스 API에 쓸 수 없다.
        if claims["type"] != "access" or claims.get("must_change_password", False) is not False:
            raise ValueError("Invalid token type")
        if "act" in claims and (
            not isinstance(claims["act"], dict)
            or set(claims["act"]) != {"sub"}
            or claims["act"]["sub"] not in TRUSTED_ACTORS
        ):
            raise ValueError("Invalid actor")
        if not isinstance(claims["sub"], str) or not claims["sub"].strip():
            raise ValueError("Invalid subject")
        return claims
