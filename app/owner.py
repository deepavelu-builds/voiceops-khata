"""Owner dashboard API: PIN login, approval queue and simulated WhatsApp receipts.

Security:
- The owner logs in with OWNER_PIN (set as an environment variable, never in code).
  If OWNER_PIN is not set, login is disabled (fail closed).
- The session is a signed, expiring token in an HttpOnly + Secure + SameSite=Strict cookie.
- State-changing requests need a CSRF token (double-submit cookie + X-CSRF-Token header)
  and a same-origin Origin header.
- Failed logins are rate limited.
"""
import asyncio
import hashlib
import hmac
import logging
import os
import secrets
import time
from collections import deque
from urllib.parse import urlparse

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, Field

from app.tools import store

logger = logging.getLogger("voiceops.owner")
router = APIRouter(prefix="/api/owner")

SESSION_COOKIE = "__Host-owner_session"
CSRF_COOKIE = "__Host-owner_csrf"
SESSION_SECONDS = 12 * 3600
MAX_FAILED_LOGINS = 10
FAILED_WINDOW_SECONDS = 300

OWNER_PIN = os.environ.get("OWNER_PIN", "")
SESSION_SECRET = os.environ.get("SESSION_SECRET", "")
if not SESSION_SECRET:
    # Fallback for local testing only: sessions reset on restart and don't work across instances.
    SESSION_SECRET = secrets.token_hex(32)
    logger.warning("SESSION_SECRET not set - using a temporary random secret (single instance only).")
if not OWNER_PIN:
    logger.warning("OWNER_PIN not set - owner login is disabled.")

_failed_logins = deque()


class LoginBody(BaseModel):
    pin: str = Field(min_length=4, max_length=12)


def _sign(payload: str) -> str:
    return hmac.new(SESSION_SECRET.encode(), payload.encode(), hashlib.sha256).hexdigest()


def _make_session() -> str:
    expires = str(int(time.time()) + SESSION_SECONDS)
    return f"{expires}.{_sign(expires)}"


def _session_valid(token: str) -> bool:
    try:
        expires, sig = token.split(".", 1)
        return hmac.compare_digest(sig, _sign(expires)) and int(expires) > time.time()
    except (ValueError, AttributeError):
        return False


def _same_origin(request: Request) -> bool:
    origin = request.headers.get("origin", "")
    hosts = {request.headers.get("host", ""), request.headers.get("x-forwarded-host", "")}
    return bool(origin) and urlparse(origin).netloc in hosts


def _require_owner(request: Request, state_changing: bool = False) -> None:
    if not _session_valid(request.cookies.get(SESSION_COOKIE, "")):
        raise HTTPException(status_code=401, detail="Login required")
    if state_changing:
        cookie = request.cookies.get(CSRF_COOKIE, "")
        header = request.headers.get("x-csrf-token", "")
        if not cookie or not hmac.compare_digest(cookie, header) or not _same_origin(request):
            raise HTTPException(status_code=403, detail="Request blocked")


def _no_store(response: Response) -> None:
    response.headers["Cache-Control"] = "no-store"


def _too_many_failures() -> bool:
    now = time.time()
    while _failed_logins and now - _failed_logins[0] > FAILED_WINDOW_SECONDS:
        _failed_logins.popleft()
    return len(_failed_logins) >= MAX_FAILED_LOGINS


@router.post("/login")
async def login(body: LoginBody, request: Request, response: Response):
    _no_store(response)
    if not _same_origin(request):
        raise HTTPException(status_code=403, detail="Request blocked")
    if not OWNER_PIN:
        raise HTTPException(status_code=503, detail="Owner login is not configured")
    if _too_many_failures():
        raise HTTPException(status_code=429, detail="Too many attempts. Try again in a few minutes.")
    if not hmac.compare_digest(body.pin.encode(), OWNER_PIN.encode()):
        _failed_logins.append(time.time())
        logger.warning("Failed owner login attempt")  # never log the PIN itself
        raise HTTPException(status_code=401, detail="Wrong PIN")
    response.set_cookie(SESSION_COOKIE, _make_session(), max_age=SESSION_SECONDS,
                        httponly=True, secure=True, samesite="strict", path="/")
    response.set_cookie(CSRF_COOKIE, secrets.token_urlsafe(32), max_age=SESSION_SECONDS,
                        httponly=False, secure=True, samesite="strict", path="/")
    return {"ok": True}


@router.post("/logout")
async def logout(request: Request, response: Response):
    _require_owner(request, state_changing=True)
    _no_store(response)
    response.delete_cookie(SESSION_COOKIE, path="/", secure=True, httponly=True, samesite="strict")
    response.delete_cookie(CSRF_COOKIE, path="/", secure=True, samesite="strict")
    return {"ok": True}


@router.get("/summary")
async def summary(request: Request, response: Response):
    _require_owner(request)
    _no_store(response)
    pending, receipts, overview = await asyncio.gather(
        asyncio.to_thread(store.list_pending),
        asyncio.to_thread(store.list_receipts),
        asyncio.to_thread(store.owner_overview),
    )
    return {"pending": pending, "receipts": receipts, **overview}


@router.post("/approvals/{entry_id}/approve")
async def approve(entry_id: str, request: Request, response: Response):
    _require_owner(request, state_changing=True)
    _no_store(response)
    if not store.valid_id(entry_id):
        raise HTTPException(status_code=400, detail="Bad id")
    result = await asyncio.to_thread(store.approve_entry, entry_id)
    return {"status": result.get("status")}


@router.post("/approvals/{entry_id}/reject")
async def reject(entry_id: str, request: Request, response: Response):
    _require_owner(request, state_changing=True)
    _no_store(response)
    if not store.valid_id(entry_id):
        raise HTTPException(status_code=400, detail="Bad id")
    result = await asyncio.to_thread(store.reject_entry, entry_id)
    return {"status": result.get("status")}


@router.get("/records")
async def records(request: Request, response: Response):
    """Read-only Khata records tab (owner PIN session required)."""
    _require_owner(request)
    _no_store(response)
    return await asyncio.to_thread(store.khata_records)
