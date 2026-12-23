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

router = APIRouter(prefix="/api/admin")


class AdminSessions:
    # Stateless sessions: "<expiry>.<signature>", signed with a key derived from the admin password,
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
        expires_at = str(int(now_s + self.ttl_s))
        return f"{expires_at}.{self._sign(expires_at)}"

    def is_valid(self, token: str | None, now_s: float) -> bool:
        if not self._enabled or not token or token.count(".") != 1:
            return False
        expires_at, signature = token.split(".")
        return (
            expires_at.isdigit() and hmac.compare_digest(signature, self._sign(expires_at)) and int(expires_at) > now_s
        )

    def _sign(self, payload: str) -> str:
        return hmac.new(self._signing_key, payload.encode(), hashlib.sha256).hexdigest()


@lru_cache
def admin_sessions() -> AdminSessions:
    settings = get_settings()
    return AdminSessions(settings.admin_password.get_secret_value(), settings.admin_session_ttl_s)


def is_admin_request(request: Request) -> bool:
    return request.headers.get(ADMIN_HEADER) == "1" and admin_sessions().is_valid(
        request.cookies.get(ADMIN_COOKIE), time.time()
    )


def require_admin(request: Request) -> None:
    if not admin_sessions().enabled:
        raise HTTPException(404, "The admin console is off")
    if not is_admin_request(request):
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
    # Counted before checking, so wrong guesses and right ones share one small budget per address.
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
async def log_out(response: Response) -> None:
    response.delete_cookie(ADMIN_COOKIE, path="/api", httponly=True, secure=True, samesite="strict")


@router.get("/session")
async def current_session(request: Request, _: AdminOnly) -> AdminSessionView:
    token = request.cookies.get(ADMIN_COOKIE, "")
    return AdminSessionView(admin=True, expires_at=int(token.split(".")[0]))
