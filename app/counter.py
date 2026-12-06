"""Voice counter access: one demo username + password -> signed session cookie.

Security:
- COUNTER_USER (env var) and COUNTER_PASSWORD (Secret Manager) are never in code.
  If either is missing, counter login is disabled (fail closed); a logged-in owner
  can still use the counter.
- Both values are compared in constant time, and both are always checked.
- Session: signed, expiring token (prefixed 'counter:' so it can never pass as an owner
  session) in an HttpOnly + Secure + SameSite=Lax cookie.
- Login needs a same-origin Origin header and failed attempts are rate limited.
  Credentials are never logged.
- The voice WebSocket checks has_access() on the server before accepting.
"""
import hmac
import logging
import os
import time
from collections import deque

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, Field

from app import owner

logger = logging.getLogger("voiceops.counter")
router = APIRouter(prefix="/api/counter")

COUNTER_COOKIE = "__Host-counter_session"
COUNTER_SECONDS = 8 * 3600
MAX_FAILED_LOGINS = 10
FAILED_WINDOW_SECONDS = 300

COUNTER_USER = os.environ.get("COUNTER_USER", "").strip()
COUNTER_PASSWORD = os.environ.get("COUNTER_PASSWORD", "")
if not (COUNTER_USER and COUNTER_PASSWORD):
    logger.warning("COUNTER_USER / COUNTER_PASSWORD not set - counter login is disabled.")

_failed_logins = deque()


class LoginBody(BaseModel):
    username: str = Field(min_length=3, max_length=32)
    password: str = Field(min_length=4, max_length=64)


def _make_token() -> str:
    expires = str(int(time.time()) + COUNTER_SECONDS)
    return f"{expires}.{owner._sign('counter:' + expires)}"


def _token_valid(token: str) -> bool:
    try:
        expires, sig = token.split(".", 1)
        return hmac.compare_digest(sig, owner._sign("counter:" + expires)) and int(expires) > time.time()
    except (ValueError, AttributeError):
        return False


def has_access(cookies) -> bool:
    """True for a valid counter session or a valid owner session."""
    return (_token_valid(cookies.get(COUNTER_COOKIE, ""))
            or owner._session_valid(cookies.get(owner.SESSION_COOKIE, "")))


def _too_many_failures() -> bool:
    now = time.time()
    while _failed_logins and now - _failed_logins[0] > FAILED_WINDOW_SECONDS:
        _failed_logins.popleft()
    return len(_failed_logins) >= MAX_FAILED_LOGINS


@router.post("/login")
async def login(body: LoginBody, request: Request, response: Response):
    response.headers["Cache-Control"] = "no-store"
    if not owner._same_origin(request):
        raise HTTPException(status_code=403, detail="Request blocked")
    if not (COUNTER_USER and COUNTER_PASSWORD):
        raise HTTPException(status_code=503, detail="Counter login is not configured")
    if _too_many_failures():
        raise HTTPException(status_code=429, detail="Too many attempts. Try again in a few minutes.")
    user_ok = hmac.compare_digest(body.username.strip().lower().encode(), COUNTER_USER.lower().encode())
    pass_ok = hmac.compare_digest(body.password.encode(), COUNTER_PASSWORD.encode())
    if not (user_ok and pass_ok):
        _failed_logins.append(time.time())
        logger.warning("Failed counter login attempt")  # never log credentials
        raise HTTPException(status_code=401, detail="Wrong username or password")
    response.set_cookie(COUNTER_COOKIE, _make_token(), max_age=COUNTER_SECONDS,
                        httponly=True, secure=True, samesite="lax", path="/")
    return {"ok": True}


@router.get("/session")
async def session(request: Request, response: Response):
    response.headers["Cache-Control"] = "no-store"
    if not has_access(request.cookies):
        raise HTTPException(status_code=401, detail="Login required")
    return {"ok": True}


@router.post("/logout")
async def logout(request: Request, response: Response):
    """Clear the counter session (and any owner session in this browser), then the page goes to /login."""
    response.headers["Cache-Control"] = "no-store"
    if not owner._same_origin(request):
        raise HTTPException(status_code=403, detail="Request blocked")
    response.delete_cookie(COUNTER_COOKIE, path="/", secure=True, httponly=True, samesite="lax")
    response.delete_cookie(owner.SESSION_COOKIE, path="/", secure=True, httponly=True, samesite="strict")
    response.delete_cookie(owner.CSRF_COOKIE, path="/", secure=True, samesite="strict")
    return {"ok": True}
