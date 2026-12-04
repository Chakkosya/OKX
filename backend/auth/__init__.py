import base64
import binascii
import hashlib
import hmac
import json
import logging
import math
import secrets
import time
from collections import deque
from dataclasses import dataclass
from urllib.parse import urlsplit

from fastapi import HTTPException, Request
from starlette.requests import HTTPConnection

from backend.config import Settings

COOKIE = "okx_quant_session"


def encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


def decode(value: str) -> bytes:
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


@dataclass(frozen=True)
class Session:
    exp: int
    jti: str


class Auth:
    def __init__(self, settings: Settings):
        self.settings = settings
        token = settings.app_access_token
        if token and token.get_secret_value():
            access_token = token.get_secret_value()
        elif settings.app_dev_ephemeral_token:
            access_token = secrets.token_urlsafe(32)
            logging.getLogger("uvicorn.error").warning("Development access token: %s", access_token)
        else:
            raise RuntimeError("Set APP_ACCESS_TOKEN or enable APP_DEV_EPHEMERAL_TOKEN")
        self.token = access_token.encode()
        secret = settings.app_session_secret
        self.key = secrets.token_bytes(32)
        if secret and secret.get_secret_value():
            self.key = hmac.digest(secret.get_secret_value().encode(), self.key, hashlib.sha256)
        self.revoked: dict[str, int] = {}
        self.failures: dict[str, deque[float]] = {}

    def matches(self, token: str) -> bool:
        return hmac.compare_digest(self.token, token.encode(errors="surrogatepass"))

    def login(self, ip: str, token: str) -> str:
        now = time.monotonic()
        window = self.settings.app_login_window_seconds
        for source, attempts in list(self.failures.items()):
            while attempts and attempts[0] <= now - window:
                attempts.popleft()
            if not attempts:
                del self.failures[source]
        failures = self.failures.setdefault(ip, deque())
        limit = self.settings.app_login_max_attempts
        if len(failures) < limit:
            if self.matches(token):
                del self.failures[ip]
                payload = encode(json.dumps({
                    "exp": int(time.time()) + self.settings.app_session_ttl_seconds,
                    "jti": secrets.token_urlsafe(18),
                }, separators=(",", ":")).encode())
                signature = hmac.digest(self.key, payload.encode(), hashlib.sha256)
                return f"{payload}.{encode(signature)}"
            failures.append(now)
            if len(failures) < limit:
                raise HTTPException(401, "访问 Token 不正确")
        retry_after = max(1, math.ceil(failures[0] + window - now))
        raise HTTPException(429, "登录尝试过于频繁", headers={"Retry-After": str(retry_after)})

    def session(self, connection: HTTPConnection) -> Session | None:
        value = connection.cookies.get(COOKIE, "")
        payload, sep, signature = value.partition(".")
        if not sep:
            return None
        expected = encode(hmac.digest(self.key, payload.encode(), hashlib.sha256))
        if not hmac.compare_digest(expected.encode(), signature.encode()):
            return None
        try:
            session = Session(**json.loads(decode(payload)))
        except (ValueError, TypeError, binascii.Error):
            return None
        now = time.time()
        if session.exp <= now or session.jti in self.revoked:
            return None
        return session

    def authorized(self, connection: HTTPConnection) -> bool:
        authorization = connection.headers.get("authorization")
        if authorization is not None:
            scheme, _, token = authorization.partition(" ")
            return scheme.lower() == "bearer" and self.matches(token)
        return self.session(connection) is not None

    def revoke(self, connection: HTTPConnection) -> None:
        now = time.time()
        self.revoked = {jti: exp for jti, exp in self.revoked.items() if exp > now}
        session = self.session(connection)
        if session:
            self.revoked[session.jti] = session.exp


def origin_allowed(connection: HTTPConnection, auth: Auth) -> bool:
    origin = connection.headers.get("origin")
    if origin is None and (referer := connection.headers.get("referer")) is not None:
        try:
            url = urlsplit(referer)
        except ValueError:
            return False
        origin = f"{url.scheme}://{url.netloc}"
    host = connection.headers.get("host")
    return origin is None or origin in {f"http://{host}", f"https://{host}", *auth.settings.app_cors_origins}


def require_auth(request: Request) -> None:
    auth = request.app.state.auth
    if not auth.authorized(request):
        raise HTTPException(401, "请登录", headers={"WWW-Authenticate": "Bearer"})
    if ("authorization" not in request.headers and request.method in {"POST", "PUT", "PATCH", "DELETE"}
            and not origin_allowed(request, auth)):
        raise HTTPException(403, "禁止跨源请求")
