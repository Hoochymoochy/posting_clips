"""
YouTube Data API v3 OAuth helpers for per-creator Studio connect.

Env (preferred):
  YOUTUBE_CLIENT_ID
  YOUTUBE_CLIENT_SECRET
  YOUTUBE_REDIRECT_URI  — must be a Web application redirect in Google Cloud
  YOUTUBE_OAUTH_SCOPES  — optional space-separated scopes
  FRONTEND_PUBLIC_URL   — Settings return URL after connect

Falls back to clients.json → youtube.client_secrets when env is unset.
Use a Google Cloud **Web application** OAuth client (not Desktop) so the
https redirect URI is accepted.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import time
import urllib.parse
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
REVOKE_URL = "https://oauth2.googleapis.com/revoke"

DEFAULT_SCOPES = (
    "https://www.googleapis.com/auth/youtube.upload "
    "https://www.googleapis.com/auth/youtube.readonly"
)
STATE_TTL_SEC = 600


def client_id() -> str:
    return (os.environ.get("YOUTUBE_CLIENT_ID") or "").strip() or _secrets_field(
        "client_id"
    )


def client_secret() -> str:
    return (os.environ.get("YOUTUBE_CLIENT_SECRET") or "").strip() or _secrets_field(
        "client_secret"
    )


def redirect_uri() -> str:
    return (os.environ.get("YOUTUBE_REDIRECT_URI") or "").strip()


def scopes() -> list[str]:
    raw = (os.environ.get("YOUTUBE_OAUTH_SCOPES") or DEFAULT_SCOPES).strip()
    return [s for s in raw.replace(",", " ").split() if s]


def frontend_public_url() -> str:
    return (os.environ.get("FRONTEND_PUBLIC_URL") or "").strip().rstrip("/")


def app_configured() -> bool:
    return bool(client_id() and client_secret() and redirect_uri())


def _secrets_blob() -> dict[str, Any]:
    """Return installed/web client_secrets dict from clients.json if present."""
    path = Path(__file__).resolve().parent / "clients.json"
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}
    yt = data.get("youtube") if isinstance(data, dict) else None
    secrets = (yt or {}).get("client_secrets") if isinstance(yt, dict) else None
    if not isinstance(secrets, dict):
        return {}
    if isinstance(secrets.get("web"), dict):
        return secrets["web"]
    if isinstance(secrets.get("installed"), dict):
        return secrets["installed"]
    return secrets


def _secrets_field(name: str) -> str:
    blob = _secrets_blob()
    return str(blob.get(name) or "").strip()


def _state_secret() -> bytes:
    raw = (
        os.environ.get("YOUTUBE_OAUTH_STATE_SECRET")
        or client_secret()
        or "braindance-youtube-oauth"
    ).encode("utf-8")
    return raw


def _b64url_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _b64url_decode(raw: str) -> bytes:
    pad = "=" * (-len(raw) % 4)
    return base64.urlsafe_b64decode(raw + pad)


def encode_state(owner_id: str) -> str:
    payload = {
        "owner_id": owner_id,
        "exp": int(time.time()) + STATE_TTL_SEC,
        "n": _b64url_encode(os.urandom(12)),
    }
    body = _b64url_encode(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
    sig = _b64url_encode(
        hmac.new(_state_secret(), body.encode("ascii"), hashlib.sha256).digest()
    )
    return f"{body}.{sig}"


def decode_state(state: str) -> str:
    try:
        body, sig = state.split(".", 1)
    except ValueError as e:
        raise ValueError("Invalid OAuth state") from e
    expected = _b64url_encode(
        hmac.new(_state_secret(), body.encode("ascii"), hashlib.sha256).digest()
    )
    if not hmac.compare_digest(sig, expected):
        raise ValueError("Invalid OAuth state signature")
    payload = json.loads(_b64url_decode(body).decode("utf-8"))
    if int(payload.get("exp") or 0) < int(time.time()):
        raise ValueError("OAuth state expired")
    owner_id = str(payload.get("owner_id") or "").strip()
    if not owner_id:
        raise ValueError("OAuth state missing owner")
    return owner_id


def build_authorize_url(owner_id: str) -> str:
    if not app_configured():
        raise RuntimeError(
            "YouTube OAuth is not configured. Set YOUTUBE_CLIENT_ID, "
            "YOUTUBE_CLIENT_SECRET, and YOUTUBE_REDIRECT_URI (Web application client)."
        )
    params = {
        "client_id": client_id(),
        "redirect_uri": redirect_uri(),
        "response_type": "code",
        "scope": " ".join(scopes()),
        "access_type": "offline",
        "include_granted_scopes": "true",
        "prompt": "consent",
        "state": encode_state(owner_id),
    }
    return f"{AUTH_URL}?{urllib.parse.urlencode(params)}"


def exchange_code(code: str) -> dict[str, Any]:
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials
    from google_auth_oauthlib.flow import Flow

    client_config = {
        "web": {
            "client_id": client_id(),
            "client_secret": client_secret(),
            "auth_uri": "https://accounts.google.com/o/oauth2/auth",
            "token_uri": TOKEN_URL,
            "redirect_uris": [redirect_uri()],
        }
    }
    flow = Flow.from_client_config(client_config, scopes=scopes())
    flow.redirect_uri = redirect_uri()
    flow.fetch_token(code=code)
    creds: Credentials = flow.credentials
    # Touch request transport so refresh works later
    _ = Request
    return {
        "token": creds.token,
        "refresh_token": creds.refresh_token,
        "token_uri": creds.token_uri or TOKEN_URL,
        "client_id": creds.client_id or client_id(),
        "client_secret": creds.client_secret or client_secret(),
        "scopes": list(creds.scopes or scopes()),
        "expiry": creds.expiry.isoformat() + "Z" if creds.expiry else None,
    }


def refresh_access_token(token_row: dict[str, Any]) -> dict[str, Any]:
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials

    info = {
        "token": token_row.get("access_token") or token_row.get("token"),
        "refresh_token": token_row.get("refresh_token"),
        "token_uri": token_row.get("token_uri") or TOKEN_URL,
        "client_id": token_row.get("client_id") or client_id(),
        "client_secret": token_row.get("client_secret") or client_secret(),
        "scopes": token_row.get("scopes") or scopes(),
    }
    creds = Credentials.from_authorized_user_info(info, scopes=scopes())
    if not creds.refresh_token:
        raise RuntimeError("YouTube refresh token missing — reconnect in Settings.")
    creds.refresh(Request())
    return {
        "token": creds.token,
        "refresh_token": creds.refresh_token or info["refresh_token"],
        "token_uri": creds.token_uri or TOKEN_URL,
        "client_id": creds.client_id or info["client_id"],
        "client_secret": creds.client_secret or info["client_secret"],
        "scopes": list(creds.scopes or scopes()),
        "expiry": creds.expiry.isoformat() + "Z" if creds.expiry else None,
    }


def revoke_token(token: str) -> None:
    if not token:
        return
    try:
        import urllib.request

        data = urllib.parse.urlencode({"token": token}).encode("utf-8")
        req = urllib.request.Request(REVOKE_URL, data=data, method="POST")
        with urllib.request.urlopen(req, timeout=20) as resp:
            resp.read()
    except Exception:
        pass


def fetch_channel_title(access_token: str) -> str | None:
    try:
        from google.oauth2.credentials import Credentials
        from googleapiclient.discovery import build

        creds = Credentials(token=access_token)
        youtube = build("youtube", "v3", credentials=creds, cache_discovery=False)
        resp = youtube.channels().list(part="snippet", mine=True).execute()
        items = resp.get("items") or []
        if not items:
            return None
        return str((items[0].get("snippet") or {}).get("title") or "") or None
    except Exception:
        return None


def settings_redirect(query: dict[str, str]) -> str:
    base = frontend_public_url()
    if not base:
        raise RuntimeError("FRONTEND_PUBLIC_URL is not set")
    return f"{base}/settings?{urllib.parse.urlencode(query)}"


def token_expiry_iso(expires_in: Any = None, expiry: str | None = None) -> str | None:
    if expiry:
        return expiry
    try:
        seconds = int(expires_in)
    except (TypeError, ValueError):
        return None
    return (datetime.now(timezone.utc) + timedelta(seconds=seconds)).isoformat()
