"""
Per-creator publishing credential store (official APIs only).

Replaces the host-global clients.json model for the public Studio product.
Browser automation credentials are intentionally not stored here.
"""

from __future__ import annotations

import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

_SAFE = re.compile(r"^[A-Za-z0-9_-]+$")

PLATFORMS = ("tiktok", "instagram", "youtube")


def get_credentials_dir() -> Path:
    raw = os.environ.get("CREATOR_CREDENTIALS_DIR", "creator_credentials").strip()
    p = Path(raw).resolve()
    p.mkdir(parents=True, exist_ok=True)
    return p


def _path(owner_id: str) -> Path:
    oid = (owner_id or "").strip()
    if not _SAFE.fullmatch(oid):
        raise ValueError("Invalid owner id")
    return get_credentials_dir() / f"{oid}.json"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _tiktok_app_ready() -> bool:
    try:
        from tiktok_oauth import app_configured

        return app_configured()
    except Exception:
        return False


def _youtube_app_ready() -> bool:
    try:
        from youtube_oauth import app_configured

        return app_configured()
    except Exception:
        return False


def _default_tiktok() -> dict[str, Any]:
    if _tiktok_app_ready():
        return {
            "status": "available",
            "reason": "Connect your TikTok account to enable Content Posting.",
            "connected": False,
        }
    return {
        "status": "unavailable",
        "reason": (
            "Add TIKTOK_CLIENT_KEY, TIKTOK_CLIENT_SECRET, and TIKTOK_REDIRECT_URI "
            "after creating a TikTok developer app with Content Posting API + Login Kit."
        ),
        "connected": False,
    }


def _default_youtube() -> dict[str, Any]:
    if _youtube_app_ready():
        return {
            "status": "available",
            "reason": "Connect your YouTube channel to publish Shorts.",
            "connected": False,
        }
    return {
        "status": "unavailable",
        "reason": (
            "Add YOUTUBE_CLIENT_ID, YOUTUBE_CLIENT_SECRET, and YOUTUBE_REDIRECT_URI "
            "(Google Cloud Web application OAuth client with YouTube Data API v3)."
        ),
        "connected": False,
    }


def _default(owner_id: str) -> dict[str, Any]:
    return {
        "owner_id": owner_id,
        "updated_at": _now(),
        "connections": {
            "tiktok": _default_tiktok(),
            "instagram": {
                "status": "unavailable",
                "reason": "Official Instagram publishing integration coming soon.",
                "connected": False,
            },
            "youtube": _default_youtube(),
        },
    }


def load_credentials(owner_id: str) -> dict[str, Any]:
    path = _path(owner_id)
    if not path.is_file():
        return _default(owner_id)
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        return _default(owner_id)
    base = _default(owner_id)
    conns = data.get("connections") if isinstance(data.get("connections"), dict) else {}
    for platform in PLATFORMS:
        if platform in conns and isinstance(conns[platform], dict):
            merged = {
                **base["connections"][platform],
                **conns[platform],
            }
            # Re-evaluate availability when app credentials appear later
            if platform == "tiktok" and not merged.get("connected"):
                fresh = _default_tiktok()
                merged["status"] = fresh["status"]
                merged["reason"] = fresh["reason"]
                merged["connected"] = False
            if platform == "youtube" and not merged.get("connected"):
                fresh = _default_youtube()
                merged["status"] = fresh["status"]
                merged["reason"] = fresh["reason"]
                merged["connected"] = False
            base["connections"][platform] = merged
    base["updated_at"] = data.get("updated_at") or base["updated_at"]
    return base


def save_credentials(owner_id: str, data: dict[str, Any]) -> dict[str, Any]:
    path = _path(owner_id)
    payload = dict(data)
    payload["owner_id"] = owner_id
    payload["updated_at"] = _now()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return payload


def upsert_platform(owner_id: str, platform: str, patch: dict[str, Any]) -> dict[str, Any]:
    if platform not in PLATFORMS:
        raise ValueError(f"Unsupported platform: {platform}")
    data = load_credentials(owner_id)
    row = dict(data["connections"].get(platform) or {})
    row.update(patch)
    data["connections"][platform] = row
    return save_credentials(owner_id, data)


def save_tiktok_tokens(
    owner_id: str,
    *,
    access_token: str,
    refresh_token: str,
    open_id: str,
    scope: str | None = None,
    expires_at: str | None = None,
    refresh_expires_at: str | None = None,
    display_name: str | None = None,
) -> dict[str, Any]:
    return upsert_platform(
        owner_id,
        "tiktok",
        {
            "status": "connected",
            "connected": True,
            "reason": None,
            "display_name": display_name,
            "open_id": open_id,
            "scope": scope,
            "access_token": access_token,
            "refresh_token": refresh_token,
            "expires_at": expires_at,
            "refresh_expires_at": refresh_expires_at,
            "connected_at": _now(),
        },
    )


def clear_tiktok(owner_id: str) -> dict[str, Any]:
    fresh = _default_tiktok()
    return upsert_platform(
        owner_id,
        "tiktok",
        {
            **fresh,
            "display_name": None,
            "open_id": None,
            "scope": None,
            "access_token": None,
            "refresh_token": None,
            "expires_at": None,
            "refresh_expires_at": None,
            "connected_at": None,
        },
    )


def get_tiktok_secrets(owner_id: str) -> dict[str, Any] | None:
    """Internal: return stored TikTok tokens (never expose via public API)."""
    data = load_credentials(owner_id)
    row = (data.get("connections") or {}).get("tiktok") or {}
    if not row.get("connected") or not row.get("access_token"):
        return None
    return row


def save_youtube_tokens(
    owner_id: str,
    *,
    access_token: str,
    refresh_token: str,
    token_uri: str | None = None,
    client_id: str | None = None,
    client_secret: str | None = None,
    scopes: list[str] | str | None = None,
    expires_at: str | None = None,
    display_name: str | None = None,
) -> dict[str, Any]:
    scope_val: str | None
    if isinstance(scopes, list):
        scope_val = " ".join(scopes)
    else:
        scope_val = scopes
    return upsert_platform(
        owner_id,
        "youtube",
        {
            "status": "connected",
            "connected": True,
            "reason": None,
            "display_name": display_name,
            "scope": scope_val,
            "scopes": scopes if isinstance(scopes, list) else (
                scope_val.split() if scope_val else None
            ),
            "access_token": access_token,
            "refresh_token": refresh_token,
            "token_uri": token_uri or "https://oauth2.googleapis.com/token",
            "client_id": client_id,
            "client_secret": client_secret,
            "expires_at": expires_at,
            "connected_at": _now(),
        },
    )


def clear_youtube(owner_id: str) -> dict[str, Any]:
    fresh = _default_youtube()
    return upsert_platform(
        owner_id,
        "youtube",
        {
            **fresh,
            "display_name": None,
            "scope": None,
            "scopes": None,
            "access_token": None,
            "refresh_token": None,
            "token_uri": None,
            "client_id": None,
            "client_secret": None,
            "expires_at": None,
            "connected_at": None,
        },
    )


def get_youtube_secrets(owner_id: str) -> dict[str, Any] | None:
    """Internal: return stored YouTube tokens (never expose via public API)."""
    data = load_credentials(owner_id)
    row = (data.get("connections") or {}).get("youtube") or {}
    if not row.get("connected") or not row.get("access_token"):
        return None
    return row


def public_connections(owner_id: str | None) -> dict[str, Any]:
    """Safe status payload — never includes secrets."""
    if not owner_id:
        return {
            "authenticated": False,
            "connections": _default("anonymous")["connections"],
            "note": "Sign in to manage per-creator publishing connections.",
            "tiktok_app_configured": _tiktok_app_ready(),
            "youtube_app_configured": _youtube_app_ready(),
        }
    data = load_credentials(owner_id)
    safe: dict[str, Any] = {}
    for platform, row in (data.get("connections") or {}).items():
        if not isinstance(row, dict):
            continue
        safe[platform] = {
            "status": row.get("status") or "unavailable",
            "connected": bool(row.get("connected")),
            "reason": row.get("reason"),
            "display_name": row.get("display_name"),
            "scope": row.get("scope") if platform in ("tiktok", "youtube") else None,
        }
    return {
        "authenticated": True,
        "owner_id": owner_id,
        "connections": safe,
        "updated_at": data.get("updated_at"),
        "tiktok_app_configured": _tiktok_app_ready(),
        "youtube_app_configured": _youtube_app_ready(),
    }
