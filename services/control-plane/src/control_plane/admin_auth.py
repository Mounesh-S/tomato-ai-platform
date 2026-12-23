import hashlib
import hmac
import time
from functools import lru_cache
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field

from tomato_common.fixed_window_limiter import FixedWindowLimiter
from tomato_common.settings import get_settings

ADMIN_COOKIE = "tomato_admin"
# Browsers never add a custom header to a cross-site request without CORS approval, so this blocks CSRF.
ADMIN_HEADER = "x-tomato-admin"
SESSION_KEY_LABEL = b"tomato-admin-session"
# Sessions are not stored, so logging out records a time instead: every session issued before it is over.
SIGNED_OUT_AT_KEY = "admin:signed-out-at-ms"

router = APIRouter(prefix="/api/admin")


class AdminSessions:
    # Stateless sessions: "<expiry ms>.<signature>", signed with a key derived from the admin password,
    # so changing the password logs every session out and no session store is needed.
    def __init__(self, password: str, ttl_s: int) -> None:
        self._password_digest = hashlib.sha256(password.encode()).digest()
        self._signing_key = hmac.new(password.encode(), SESSION_KEY_LABEL, hashlib.sha256).digest()
        self._enabled = bool(password)
        self.ttl_s = ttl_s

    @property
    def enabled(self) -> bool:
        return self._enabled

    def password_matches(self, attempt: str) -> bool:
        return self._enabled and hmac.compare_digest(hashlib.sha256(attempt.encode()).digest(), self._password_digest)

    def issue(self, now_s: float) -> str:
        expires_at_ms = str(int((now_s + self.ttl_s) * 1000))
        return f"{expires_at_ms}.{self._sign(expires_at_ms)}"

    def is_valid(self, token: str | None, now_s: float, signed_out_at_ms: int = 0) -> bool:
        if not self._enabled or not token or token.count(".") != 1:
            return False
        expires_at_ms, signature = token.split(".")
        if not expires_at_ms.isdigit() or not hmac.compare_digest(signature, self._sign(expires_at_ms)):
            return False
        issued_at_ms = int(expires_at_ms) - self.ttl_s * 1000
        return int(expires_at_ms) > now_s * 1000 and issued_at_ms > signed_out_at_ms

    @staticmethod
    def expires_at_s(token: str) -> int:
        return int(token.split(".")[0]) // 1000

    def _sign(self, payload: str) -> str:
        return hmac.new(self._signing_key, payload.encode(), hashlib.sha256).hexdigest()


@lru_cache
def admin_sessions() -> AdminSessions:
    settings = get_settings()
    return AdminSessions(settings.admin_password.get_secret_value(), settings.admin_session_ttl_s)


async def require_admin(request: Request) -> None:
    sessions = admin_sessions()
    if not sessions.enabled:
        raise HTTPException(404, "The admin console is off")
    if request.headers.get(ADMIN_HEADER) != "1":
        raise HTTPException(401, "Admin login required")
    signed_out_at_ms = await request.app.state.connections.redis_client.get(SIGNED_OUT_AT_KEY)
    if not sessions.is_valid(request.cookies.get(ADMIN_COOKIE), time.time(), int(signed_out_at_ms or 0)):
        raise HTTPException(401, "Admin login required")


AdminOnly = Annotated[None, Depends(require_admin)]


class AdminLogin(BaseModel):
    password: str = Field(min_length=1, max_length=200)


class AdminSessionView(BaseModel):
    admin: bool
    expires_at: int


@router.post("/login")
async def log_in(request: Request, response: Response, login: AdminLogin) -> AdminSessionView:
    sessions = admin_sessions()
    if not sessions.enabled:
        raise HTTPException(404, "The admin console is off")
    settings = get_settings()
    # Counted before checking, so parallel guesses can't all slip in; a right password gives its count back.
    limiter = FixedWindowLimiter(
        request.app.state.connections.redis_client,
        "admin-login",
        settings.admin_login_attempts_per_window,
        window_s=settings.admin_login_window_s,
    )
    limit_check = await limiter.check(request.client.host if request.client else "unknown")
    if not limit_check.allowed:
        raise HTTPException(429, "Too many login attempts; try later", {"Retry-After": str(limit_check.retry_after_s)})
    if not sessions.password_matches(login.password):
        raise HTTPException(401, "Wrong password")
    await limiter.give_back(limit_check)
    now_s = time.time()
    response.set_cookie(
        ADMIN_COOKIE,
        sessions.issue(now_s),
        max_age=sessions.ttl_s,
        path="/api",
        httponly=True,
        secure=True,
        samesite="strict",
    )
    return AdminSessionView(admin=True, expires_at=int(now_s + sessions.ttl_s))


@router.post("/logout", status_code=204)
async def log_out(request: Request, response: Response, _: AdminOnly) -> None:
    # Ends every admin session, not just this browser's copy, in case a cookie was copied.
    await request.app.state.connections.redis_client.set(SIGNED_OUT_AT_KEY, int(time.time() * 1000))
    response.delete_cookie(ADMIN_COOKIE, path="/api", httponly=True, secure=True, samesite="strict")


@router.get("/session")
async def current_session(request: Request, _: AdminOnly) -> AdminSessionView:
    return AdminSessionView(admin=True, expires_at=AdminSessions.expires_at_s(request.cookies.get(ADMIN_COOKIE, "")))
