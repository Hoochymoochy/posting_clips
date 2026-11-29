"""
TikTok Login Kit + Content Posting API OAuth helpers (official APIs only).

Env:
  TIKTOK_CLIENT_KEY
  TIKTOK_CLIENT_SECRET
  TIKTOK_REDIRECT_URI   — must match Login Kit redirect (https, static)
  TIKTOK_SCOPES         — default: user.info.basic,video.publish
  FRONTEND_PUBLIC_URL   — where to send the creator after connect (Settings)
  TIKTOK_OAUTH_STATE_SECRET — optional; falls back to client secret
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from typing import Any

AUTH_URL = "https://www.tiktok.com/v2/auth/authorize/"
TOKEN_URL = "https://open.tiktokapis.com/v2/oauth/token/"
REVOKE_URL = "https://open.tiktokapis.com/v2/oauth/revoke/"
USER_INFO_URL = "https://open.tiktokapis.com/v2/user/info/"

DEFAULT_SCOPES = "user.info.basic,video.publish"
STATE_TTL_SEC = 600


def client_key() -> str:
    return (os.environ.get("TIKTOK_CLIENT_KEY") or "").strip()


def client_secret() -> str:
    return (os.environ.get("TIKTOK_CLIENT_SECRET") or "").strip()


def redirect_uri() -> str:
    return (os.environ.get("TIKTOK_REDIRECT_URI") or "").strip()


def scopes() -> str:
    raw = (os.environ.get("TIKTOK_SCOPES") or DEFAULT_SCOPES).strip()
    return raw or DEFAULT_SCOPES


def frontend_public_url() -> str:
    return (os.environ.get("FRONTEND_PUBLIC_URL") or "").strip().rstrip("/")


def app_configured() -> bool:
    return bool(client_key() and client_secret() and redirect_uri())


def _state_secret() -> bytes:
    raw = (
        os.environ.get("TIKTOK_OAUTH_STATE_SECRET")
        or client_secret()
        or "braindance-tiktok-oauth"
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
    """Return owner_id or raise ValueError."""
    try:
        body, sig = state.split(".", 1)
    except ValueError as e:
        raise ValueError("Invalid OAuth state") from e
    expected = _b64url_encode(
        hmac.new(_state_secret(), body.encode("ascii"), hashlib.sha256).digest()
    )
    if not hmac.compare_digest(sig, expected):
        raise ValueError("OAuth state signature mismatch")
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
            "TikTok app is not configured. Set TIKTOK_CLIENT_KEY, "
            "TIKTOK_CLIENT_SECRET, and TIKTOK_REDIRECT_URI."
        )
    params = {
        "client_key": client_key(),
        "response_type": "code",
        "scope": scopes(),
        "redirect_uri": redirect_uri(),
        "state": encode_state(owner_id),
    }
    return AUTH_URL + "?" + urllib.parse.urlencode(params)


def _form_post(url: str, data: dict[str, str]) -> dict[str, Any]:
    body = urllib.parse.urlencode(data).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        method="POST",
        headers={
            "Content-Type": "application/x-www-form-urlencoded",
            "Cache-Control": "no-cache",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            raw = resp.read().decode("utf-8")
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"TikTok token HTTP {e.code}: {detail}") from e
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as e:
        raise RuntimeError(f"TikTok token response was not JSON: {raw[:300]}") from e
    if not isinstance(parsed, dict):
        raise RuntimeError("Unexpected TikTok token response")
    # v2 token endpoint returns fields at top level (not nested under data)
    if parsed.get("error") and not parsed.get("access_token"):
        raise RuntimeError(
            f"TikTok token error: {parsed.get('error')} — {parsed.get('error_description') or parsed.get('message')}"
        )
    return parsed


def exchange_code(code: str) -> dict[str, Any]:
    if not app_configured():
        raise RuntimeError("TikTok app is not configured")
    decoded = urllib.parse.unquote(code)
    return _form_post(
        TOKEN_URL,
        {
            "client_key": client_key(),
            "client_secret": client_secret(),
            "code": decoded,
            "grant_type": "authorization_code",
            "redirect_uri": redirect_uri(),
        },
    )


def refresh_access_token(refresh_token: str) -> dict[str, Any]:
    if not app_configured():
        raise RuntimeError("TikTok app is not configured")
    return _form_post(
        TOKEN_URL,
        {
            "client_key": client_key(),
            "client_secret": client_secret(),
            "grant_type": "refresh_token",
            "refresh_token": refresh_token,
        },
    )


def revoke_access_token(access_token: str) -> None:
    if not app_configured() or not access_token:
        return
    try:
        _form_post(
            REVOKE_URL,
            {
                "client_key": client_key(),
                "client_secret": client_secret(),
                "token": access_token,
            },
        )
    except Exception:
        # Best-effort revoke — still clear local credentials
        pass


def fetch_display_name(access_token: str) -> str | None:
    if not access_token:
        return None
    qs = urllib.parse.urlencode({"fields": "open_id,display_name,avatar_url"})
    req = urllib.request.Request(
        f"{USER_INFO_URL}?{qs}",
        headers={"Authorization": f"Bearer {access_token}"},
        method="GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            parsed = json.loads(resp.read().decode("utf-8"))
    except Exception:
        return None
    user = ((parsed or {}).get("data") or {}).get("user") or {}
    name = str(user.get("display_name") or "").strip()
    return name or None


def token_expiry_iso(expires_in: int | float | None) -> str | None:
    if expires_in is None:
        return None
    try:
        seconds = int(expires_in)
    except (TypeError, ValueError):
        return None
    return (datetime.now(timezone.utc) + timedelta(seconds=seconds)).isoformat()


def settings_redirect(query: dict[str, str]) -> str:
    base = frontend_public_url()
    qs = urllib.parse.urlencode(query)
    if not base:
        # Avoid dumping the creator onto the poster host /settings (doesn't exist).
        raise RuntimeError(
            "FRONTEND_PUBLIC_URL is not set — cannot redirect after TikTok OAuth."
        )
    return f"{base}/settings?{qs}"
