"""VoiceOps Khata - web server entry point."""
import os

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

STATIC_DIR = os.path.join(os.path.dirname(__file__), "static")

# API docs are disabled so the public URL doesn't expose internal endpoints.
app = FastAPI(title="VoiceOps Khata", docs_url=None, redoc_url=None, openapi_url=None)


@app.middleware("http")
async def security_headers(request: Request, call_next):
    """Add browser security headers to every response."""
    response = await call_next(request)
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; script-src 'self'; style-src 'self'; "
        "img-src 'self' data:; connect-src 'self'; media-src 'self' blob:; "
        "object-src 'none'; frame-ancestors 'none'; base-uri 'self'"
    )
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    # Microphone is allowed only for our own page (needed for voice).
    response.headers["Permissions-Policy"] = "microphone=(self), camera=(), geolocation=()"
    return response


@app.get("/health")
async def health():
    return JSONResponse({"status": "ok"})


from fastapi import Request  # noqa: E402
from fastapi.responses import RedirectResponse  # noqa: E402
from app import counter  # noqa: E402


@app.get("/")
async def index(request: Request):
    # Voice counter needs a counter or owner session (checked on the server).
    if not counter.has_access(request.cookies):
        return RedirectResponse("/login", status_code=303)
    return FileResponse(os.path.join(STATIC_DIR, "index.html"), headers={"Cache-Control": "no-store"})


@app.get("/login")
async def login_page():
    return FileResponse(os.path.join(STATIC_DIR, "login.html"))


app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

# --- Phase 2: Gemini Live voice bridge ---
import logging  # noqa: E402
from app.live import live_endpoint  # noqa: E402

logging.basicConfig(level=logging.INFO)
app.add_api_websocket_route("/ws/live", live_endpoint)


# --- Phase 5: owner dashboard (PIN-protected approvals + simulated WhatsApp receipts) ---
from app.owner import router as owner_router  # noqa: E402

app.include_router(owner_router)
app.include_router(counter.router)


@app.get("/dashboard")
async def dashboard():
    return FileResponse(os.path.join(STATIC_DIR, "dashboard.html"))
