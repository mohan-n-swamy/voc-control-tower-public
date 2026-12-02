"""
auth-gate — Google Identity Services sign-in + email-allowlist + nginx auth_request.

Pattern:
  Browser hits any gated path (e.g. https://app.example.org/dashboard).
    → nginx `auth_request /auth/check` calls THIS service internally.
    → If cookie missing/invalid: 401 → nginx redirects to /auth/login?next=...
    → User sees login.html, clicks "Sign in with Google" (GIS popup).
    → GIS returns ID token to client JS → POST /auth/verify with the credential.
    → Service verifies ID token (Google tokeninfo endpoint), checks email
      against VOC_CT_ALLOWED_EMAILS, signs an HMAC session cookie, sets it.
    → Browser redirects to `next`. Subsequent requests pass `auth_request`.

Env:
  VOC_CT_GOOGLE_OAUTH_CLIENT_ID  — Google Cloud OAuth client_id (Web app).
  VOC_CT_AUTH_SESSION_SECRET     — HMAC secret for session cookie (>=32 bytes random).
  VOC_CT_ALLOWED_EMAILS          — comma-separated allow-list of emails.
  VOC_CT_ALLOWED_DOMAINS         — comma-separated allow-list of email
                                   domains (e.g. ops.example.net).
                                   Any verified Google login matching a
                                   listed domain is admitted. Composes
                                   with VOC_CT_ALLOWED_EMAILS — either
                                   path admits. Added 2026-05-19 (RBAC
                                   v1.1) to open the app to all of
                                   NorthstarOps as org_viewer floor
                                   tier; voc_agent / rbac_admin still
                                   require an explicit rbac.user_role
                                   grant.
  VOC_CT_AUTH_SESSION_TTL_HOURS  — session TTL in hours (default 12).
  VOC_CT_AUTH_COOKIE_DOMAIN      — cookie Domain attribute (default unset = host-only).
  VOC_CT_AUTH_COOKIE_SECURE      — '1' for HTTPS-only cookie (default '1').

Surfaces (mounted under /auth/* by nginx):
  GET  /auth/login        — serves login.html with client_id substituted.
  POST /auth/verify       — verify ID token, set cookie, return next URL.
  GET  /auth/check        — internal nginx auth_request endpoint (200/401).
  POST /auth/logout       — clear cookie, redirect to /auth/login.
  GET  /auth/whoami       — debug: returns current authed email.
  GET  /auth/static/*     — static assets (login _shared.css).
  GET  /healthz, /readyz  — liveness/readiness.

Security notes:
  - Session cookie is HMAC-signed (HS256-style: hmac-sha256(secret, payload)).
    Payload contains email + iat + exp.  Tampering → signature mismatch → 401.
  - HttpOnly + SameSite=Lax + Secure (when VOC_CT_AUTH_COOKIE_SECURE=1).
  - ID token verified via Google tokeninfo HTTP endpoint
    (https://oauth2.googleapis.com/tokeninfo?id_token=...).  Adds 1 RTT per
    sign-in but avoids the google-auth dependency + JWKS caching complexity.
  - Allow-list comparison is case-insensitive on local-part normalized to lower.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import os
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Optional

from fastapi import Cookie, FastAPI, HTTPException, Request, Response
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.responses import Response as RawResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from src.shared.logging_setup import quiet_probe_access_logs

quiet_probe_access_logs()

log = logging.getLogger("auth_gate")
log.setLevel(logging.INFO)

# ── Env ─────────────────────────────────────────────────────────────────────
GOOGLE_OAUTH_CLIENT_ID = os.environ.get("VOC_CT_GOOGLE_OAUTH_CLIENT_ID", "")
SESSION_SECRET = os.environ.get("VOC_CT_AUTH_SESSION_SECRET", "")
ALLOWED_EMAILS_RAW = os.environ.get("VOC_CT_ALLOWED_EMAILS", "")
ALLOWED_DOMAINS_RAW = os.environ.get("VOC_CT_ALLOWED_DOMAINS", "")
SESSION_TTL_HOURS = int(os.environ.get("VOC_CT_AUTH_SESSION_TTL_HOURS", "12"))
COOKIE_DOMAIN = os.environ.get("VOC_CT_AUTH_COOKIE_DOMAIN", "") or None
COOKIE_SECURE = os.environ.get("VOC_CT_AUTH_COOKIE_SECURE", "1") == "1"

ALLOWED_EMAILS = {e.strip().lower() for e in ALLOWED_EMAILS_RAW.split(",") if e.strip()}
# Normalise each domain: lowercase + strip leading '@' if user wrote
# "@ops.example.net" instead of "ops.example.net". Empty
# strings filtered.
ALLOWED_DOMAINS = {d.strip().lower().lstrip("@") for d in ALLOWED_DOMAINS_RAW.split(",") if d.strip().lstrip("@")}


def is_email_admitted(email: str) -> bool:
    """Return True iff the email is admitted by EITHER the explicit
    email allowlist OR the domain allowlist.

    Used by /auth/verify (post Google-token verification) and
    verify_session (every cookie validation).
    """
    if not email:
        return False
    e = email.strip().lower()
    if e in ALLOWED_EMAILS:
        return True
    if "@" in e:
        domain = e.rsplit("@", 1)[-1]
        if domain in ALLOWED_DOMAINS:
            return True
    return False


COOKIE_NAME = "voc_ct_session"
TOKENINFO_URL = "https://oauth2.googleapis.com/tokeninfo"

STATIC_DIR = Path(__file__).parent / "static"
LOGIN_HTML_PATH = STATIC_DIR / "login.html"


def _resolve_build_id() -> str:
    """Build identifier shown in the login footer.

    Order: VOC_CT_BUILD_ID env (set by ops/ship-backend.sh / CI) → git short
    SHA (works inside a checkout, not inside a slim container) → "dev".
    Computed once at import; login.html substitution happens per-request.
    """
    env_id = os.environ.get("VOC_CT_BUILD_ID", "").strip()
    if env_id:
        return env_id
    try:
        import subprocess

        sha = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=Path(__file__).resolve().parent,
            capture_output=True,
            text=True,
            timeout=2,
            check=False,
        ).stdout.strip()
        if sha:
            return sha
    except Exception:  # noqa: BLE001 — best-effort, never block import
        pass
    return "dev"


BUILD_ID = _resolve_build_id()


# ── Session cookie (HMAC-signed JSON) ───────────────────────────────────────


def _b64url(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode("ascii")


def _b64url_decode(s: str) -> bytes:
    pad = "=" * (-len(s) % 4)
    return base64.urlsafe_b64decode(s + pad)


def sign_session(email: str, ttl_hours: Optional[int] = None) -> str:
    """Return a signed cookie value: <payload-b64>.<sig-b64>."""
    if not SESSION_SECRET:
        raise RuntimeError("VOC_CT_AUTH_SESSION_SECRET not configured")
    now = int(time.time())
    ttl = (ttl_hours or SESSION_TTL_HOURS) * 3600
    payload = {"email": email.lower(), "iat": now, "exp": now + ttl}
    payload_b = _b64url(json.dumps(payload, separators=(",", ":")).encode())
    sig = hmac.new(SESSION_SECRET.encode(), payload_b.encode(), hashlib.sha256).digest()
    return f"{payload_b}.{_b64url(sig)}"


def verify_session(cookie_val: Optional[str]) -> Optional[dict]:
    """Return {email, iat, exp} dict if valid; None otherwise."""
    if not cookie_val or not SESSION_SECRET:
        return None
    parts = cookie_val.split(".")
    if len(parts) != 2:
        return None
    payload_b, sig_b = parts
    expected = hmac.new(SESSION_SECRET.encode(), payload_b.encode(), hashlib.sha256).digest()
    try:
        provided = _b64url_decode(sig_b)
    except Exception:  # noqa: BLE001
        return None
    if not hmac.compare_digest(expected, provided):
        return None
    try:
        data = json.loads(_b64url_decode(payload_b))
    except Exception:  # noqa: BLE001
        return None
    if not isinstance(data, dict):
        return None
    if int(data.get("exp", 0)) < int(time.time()):
        return None
    if not is_email_admitted(data.get("email", "")):
        # Allow-list may have shrunk since the cookie was issued — revoke.
        # Composes both VOC_CT_ALLOWED_EMAILS + VOC_CT_ALLOWED_DOMAINS.
        return None
    return data


# ── Google ID-token verification ────────────────────────────────────────────


def verify_google_id_token(id_token: str, expected_aud: str) -> dict:
    """Verify a Google ID token via the public tokeninfo endpoint.

    Returns the payload dict on success.  Raises HTTPException(401) on failure.
    """
    if not id_token:
        raise HTTPException(status_code=401, detail="missing credential")
    qs = urllib.parse.urlencode({"id_token": id_token})
    url = f"{TOKENINFO_URL}?{qs}"
    try:
        with urllib.request.urlopen(url, timeout=10) as resp:
            body = resp.read()
    except Exception as e:  # noqa: BLE001
        log.warning("google_tokeninfo_failed: %s", e)
        raise HTTPException(status_code=401, detail="token verification failed") from None
    payload = json.loads(body)
    # tokeninfo returns an `error_description` field on validation failure even with HTTP 200.
    if "error_description" in payload or "error" in payload:
        raise HTTPException(status_code=401, detail="invalid credential")
    if payload.get("aud") != expected_aud:
        raise HTTPException(status_code=401, detail="audience mismatch")
    if payload.get("iss") not in ("accounts.google.com", "https://accounts.google.com"):
        raise HTTPException(status_code=401, detail="issuer mismatch")
    if int(payload.get("exp", 0)) < int(time.time()):
        raise HTTPException(status_code=401, detail="token expired")
    if payload.get("email_verified") not in (True, "true"):
        raise HTTPException(status_code=401, detail="email not verified")
    if not payload.get("email"):
        raise HTTPException(status_code=401, detail="no email in token")
    return payload


# ── App ─────────────────────────────────────────────────────────────────────

app = FastAPI(title="voc-ct-auth-gate", version="1.0.0")
app.mount("/auth/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

# RBAC v1.1 (2026-05-19) — /admin/rbac/* Users & Roles CRUD for the
# rbac_admin tier. The router is defined in a sibling module and
# mounted here so it shares auth_gate's cookie-validation surface.
from src.services.auth_gate.routes_rbac_admin import router as _rbac_admin_router  # noqa: E402

app.include_router(_rbac_admin_router)

# specs/203 (2026-07-22) — /admin/rbac/TelephonyProvider-agents/* CRUD for the mig-170
# VOC-email → TelephonyProvider-agentID map used by click-to-call. Same rbac_admin
# gate + cookie surface as the Users & Roles routes above.
from src.services.auth_gate.routes_ozonetel_agents import router as _TelephonyProvider_agents_router  # noqa: E402

app.include_router(_TelephonyProvider_agents_router)

# NSO Quality Signal admin upload. VOC mutation-capable users can upload the
# next HTML edition; org_viewer stays read-only.
from src.services.auth_gate.routes_quality_signal import (  # noqa: E402
    NEWSLETTER_DIR as _newsletter_dir,
)
from src.services.auth_gate.routes_quality_signal import (
    router as _quality_signal_router,
)
from src.services.auth_gate.routes_quality_signal import (
    seed_newsletter_data as _seed_newsletter_data,
)

app.include_router(_quality_signal_router)

# Uploads must survive image rebuilds: in prod QUALITY_SIGNAL_DATA_DIR points
# at a Docker volume; baked editions seed it, and this mount (registered
# BEFORE the /dashboard static mount, so it wins on prefix match) serves
# /dashboard/v2/newsletters from the volume instead of the image.
# Seed failure must NOT take the whole auth gate down (it fronts SSO for every
# dashboard): log loudly and fall through — with the mount skipped, the
# /dashboard static mount serves the image-baked editions (pre-volume
# behavior; uploads unavailable). Crash-looped prod on 2026-07-14 when a
# fresh root-owned volume denied mkdir.
try:
    _seed_newsletter_data()
except OSError:
    log.exception("quality-signal seed failed — serving baked newsletters, uploads disabled")
if _newsletter_dir.exists():
    app.mount(
        "/dashboard/v2/newsletters",
        StaticFiles(directory=str(_newsletter_dir)),
        name="newsletters",
    )

# Dashboard static mount — gated by nginx auth_request /auth/check upstream.
# These are the v4 UI files (index + 5 screens + _shared.css).
DASHBOARD_DIR = STATIC_DIR / "dashboard"
DASHBOARD_V2_INDEX_PATH = DASHBOARD_DIR / "v2" / "index.html"


@app.get("/dashboard/runtime-config.js", include_in_schema=False)
def dashboard_runtime_config() -> RawResponse:
    host = os.environ.get("VITE_FRESHDESK_HOST", "NorthstarOps.freshdesk.com")
    return RawResponse(
        content=f"window.VITE_FRESHDESK_HOST = {json.dumps(host)};\n",
        media_type="application/javascript",
        headers={"Cache-Control": "no-cache, must-revalidate"},
    )


# Serve v2 dashboard index.html with Cache-Control: no-cache BEFORE the static
# mount catches the path. Index.html embeds the bundle's hashed asset filenames
# (e.g. /dashboard/v2/assets/index-D4Y6c55g.js). If the browser caches a stale
# index.html, it requests an old hashed bundle that no longer exists on disk
# (Vite's emptyOutDir:true cleans the previous build) → 404 → blank dashboard.
# Bit the pilot on 2026-05-16 force-recreate deploy; no-cache + must-revalidate
# forces the browser to revalidate the HTML on every navigation. The hashed
# asset files themselves stay long-cacheable (immutable URL = immutable content).
if DASHBOARD_DIR.exists() and DASHBOARD_V2_INDEX_PATH.exists():

    @app.get("/dashboard/v2/", response_class=HTMLResponse)
    @app.get("/dashboard/v2/index.html", response_class=HTMLResponse)
    def dashboard_v2_index() -> HTMLResponse:
        html = DASHBOARD_V2_INDEX_PATH.read_text(encoding="utf-8")
        return HTMLResponse(
            content=html,
            headers={
                "Cache-Control": "no-cache, must-revalidate",
                "X-Content-Type-Options": "nosniff",
            },
        )


# Legacy v3/v4/v5 static dashboards removed 2026-05-16. The v2 React app
# (`/dashboard/v2/`) is the canonical surface. This route replaces the
# old `dashboard/index.html` meta-refresh shim so bare `/dashboard/` lands
# pilot users on the live app. Browsers preserve URL fragments across 301,
# so `/dashboard/#s2:VOC-X` → `/dashboard/v2/#s2:VOC-X` works.
@app.get("/dashboard/")
@app.get("/dashboard")
def dashboard_root_redirect() -> RedirectResponse:
    return RedirectResponse(url="/dashboard/v2/", status_code=301)


if DASHBOARD_DIR.exists():
    app.mount("/dashboard", StaticFiles(directory=str(DASHBOARD_DIR), html=True), name="dashboard")


@app.get("/healthz")
def healthz() -> dict:
    return {"status": "ok"}


@app.get("/readyz")
def readyz() -> dict:
    issues: list[str] = []
    if not GOOGLE_OAUTH_CLIENT_ID:
        issues.append("VOC_CT_GOOGLE_OAUTH_CLIENT_ID not set")
    if not SESSION_SECRET or len(SESSION_SECRET) < 32:
        issues.append("VOC_CT_AUTH_SESSION_SECRET missing or too short (<32 chars)")
    if not ALLOWED_EMAILS and not ALLOWED_DOMAINS:
        issues.append("Both VOC_CT_ALLOWED_EMAILS and VOC_CT_ALLOWED_DOMAINS empty — no one can authenticate")
    if not LOGIN_HTML_PATH.exists():
        issues.append(f"login.html missing at {LOGIN_HTML_PATH}")
    if issues:
        return JSONResponse(status_code=503, content={"status": "not_ready", "issues": issues})
    return {
        "status": "ready",
        "allowed_emails_count": len(ALLOWED_EMAILS),
        "allowed_domains_count": len(ALLOWED_DOMAINS),
    }


@app.get("/auth/login", response_class=HTMLResponse)
def login_page(next: str = "/") -> HTMLResponse:
    """Serve the login page with the OAuth client_id substituted."""
    if not LOGIN_HTML_PATH.exists():
        raise HTTPException(status_code=500, detail="login template missing")
    html = LOGIN_HTML_PATH.read_text(encoding="utf-8")
    # Inject client_id into the GSI div.  Login.html ships with the placeholder.
    html = html.replace("__GOOGLE_OAUTH_CLIENT_ID__", GOOGLE_OAUTH_CLIENT_ID or "")
    # Footer build identifier (was leaking literal `__BUILD_ID__` in prod —
    # design-audit 2026-05-19 QW-3). BUILD_ID resolved at import time.
    html = html.replace("__BUILD_ID__", BUILD_ID)
    return HTMLResponse(
        content=html,
        headers={
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


class VerifyRequest(BaseModel):
    credential: str
    next: Optional[str] = "/"


def _safe_next(raw: Optional[str]) -> str:
    """Only allow same-origin paths starting with '/' (prevents open redirect)."""
    if not raw or not isinstance(raw, str):
        return "/"
    if not raw.startswith("/") or raw.startswith("//"):
        return "/"
    return raw


@app.post("/auth/verify")
def verify(req: VerifyRequest, response: Response) -> JSONResponse:
    if not GOOGLE_OAUTH_CLIENT_ID:
        return JSONResponse(status_code=500, content={"error": "server not configured (oauth client_id)"})
    if not SESSION_SECRET:
        return JSONResponse(status_code=500, content={"error": "server not configured (session secret)"})

    payload = verify_google_id_token(req.credential, expected_aud=GOOGLE_OAUTH_CLIENT_ID)
    email = (payload.get("email") or "").lower()
    if not is_email_admitted(email):
        log.warning("auth_gate_denied", extra={"email": email})
        return JSONResponse(
            status_code=403,
            content={"error": f"{email} is not on the allow-list. Contact Mohan to request access."},
        )

    cookie_val = sign_session(email)
    nxt = _safe_next(req.next)
    log.info("auth_gate_login_ok", extra={"email": email, "next": nxt})

    out = JSONResponse(content={"ok": True, "email": email, "next": nxt})
    out.set_cookie(
        key=COOKIE_NAME,
        value=cookie_val,
        max_age=SESSION_TTL_HOURS * 3600,
        httponly=True,
        secure=COOKIE_SECURE,
        samesite="lax",
        path="/",
        domain=COOKIE_DOMAIN,
    )
    return out


@app.get("/auth/check")
def check(request: Request, voc_ct_session: Optional[str] = Cookie(default=None)) -> RawResponse:
    """nginx auth_request endpoint.  200 = pass; 401 = redirect to login."""
    sess = verify_session(voc_ct_session)
    if sess is None:
        return RawResponse(status_code=401, content="")
    # Echo the email back as a header so upstream services can audit.
    return RawResponse(status_code=200, content="", headers={"X-Auth-Email": sess["email"]})


@app.get("/auth/whoami")
def whoami(voc_ct_session: Optional[str] = Cookie(default=None)) -> JSONResponse:
    sess = verify_session(voc_ct_session)
    if sess is None:
        return JSONResponse(status_code=401, content={"authed": False})
    # M24 RBAC v1.1 — resolve tier from rbac.user_role so the AppShell
    # knows which nav + mutation controls to render. Lazy import keeps
    # the DB dependency out of test paths that exercise sign/verify only.
    try:
        from src.services.auth_gate.deps import resolve_tier_for_email

        ctx = resolve_tier_for_email(sess["email"])
        tier = ctx.tier
    except Exception:  # noqa: BLE001 — auth_gate must never 500 on /whoami
        # DB miss / pool exhaustion / role drop — degrade to org_viewer.
        # Matches the shared lib's "safer than 500" contract.
        tier = "org_viewer"
    return JSONResponse(
        content={
            "authed": True,
            "email": sess["email"],
            "exp": sess["exp"],
            "tier": tier,
        }
    )


@app.post("/auth/logout")
def logout() -> RedirectResponse:
    resp = RedirectResponse(url="/auth/login", status_code=303)
    resp.delete_cookie(key=COOKIE_NAME, path="/", domain=COOKIE_DOMAIN)
    return resp


@app.get("/auth/logout")
def logout_get() -> RedirectResponse:
    return logout()
