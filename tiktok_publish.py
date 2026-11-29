"""
TikTok Content Posting API — Direct Post (official API only).

Uses stored per-creator OAuth tokens from creator_credentials.
Unaudited apps can only post as SELF_ONLY / private.
"""

from __future__ import annotations

import json
import math
import os
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from tiktok_oauth import (
    fetch_display_name,
    refresh_access_token,
    token_expiry_iso,
)

CREATOR_INFO_URL = "https://open.tiktokapis.com/v2/post/publish/creator_info/query/"
INIT_URL = "https://open.tiktokapis.com/v2/post/publish/video/init/"
STATUS_URL = "https://open.tiktokapis.com/v2/post/publish/status/fetch/"

PRIVACY_MAP = {
    "public": "PUBLIC_TO_EVERYONE",
    "friends": "MUTUAL_FOLLOW_FRIENDS",
    "followers": "FOLLOWER_OF_CREATOR",
    "private": "SELF_ONLY",
    "PUBLIC_TO_EVERYONE": "PUBLIC_TO_EVERYONE",
    "MUTUAL_FOLLOW_FRIENDS": "MUTUAL_FOLLOW_FRIENDS",
    "FOLLOWER_OF_CREATOR": "FOLLOWER_OF_CREATOR",
    "SELF_ONLY": "SELF_ONLY",
}

# TikTok media transfer: whole-file upload up to 64MB; larger files use
# fixed mid-chunks with floor(count) and an oversized final chunk (≤128MB).
# Docs: total_chunk_count == floor(video_size / chunk_size) — NOT ceil.
MIN_CHUNK = 5 * 1024 * 1024
MAX_SINGLE = 64 * 1024 * 1024


def _json_request(
    url: str,
    *,
    method: str = "POST",
    token: str,
    body: dict[str, Any] | None = None,
) -> dict[str, Any]:
    data = None if body is None else json.dumps(body).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        method=method,
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json; charset=UTF-8",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            raw = resp.read().decode("utf-8")
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", errors="replace")
        raise RuntimeError(_friendly_tiktok_http_error(e.code, detail)) from e
    parsed = json.loads(raw)
    err = (parsed.get("error") or {}) if isinstance(parsed, dict) else {}
    code = err.get("code") or ""
    if code and code != "ok":
        raise RuntimeError(_friendly_tiktok_error(code, err.get("message"), raw))
    return parsed if isinstance(parsed, dict) else {}


def _friendly_tiktok_http_error(status: int, detail: str) -> str:
    try:
        parsed = json.loads(detail)
        err = (parsed.get("error") or {}) if isinstance(parsed, dict) else {}
        code = str(err.get("code") or "")
        message = err.get("message")
        if code:
            return _friendly_tiktok_error(code, message, detail)
    except Exception:
        pass
    return f"TikTok API HTTP {status}: {detail}"


def _friendly_tiktok_error(code: str, message: Any, raw: str) -> str:
    msg = str(message or "").strip()
    if code == "unaudited_client_can_only_post_to_private_accounts":
        return (
            "TikTok blocked the post: unaudited apps can only post to Private "
            "accounts. On the TikTok app for @braindance_offical (or whichever "
            "account is connected), turn on Settings → Privacy → Private account, "
            "then retry. If the developer app is in Sandbox, also add that account "
            "under Target users. Public posting needs Content Posting audit approval."
        )
    if code == "privacy_level_option_mismatch":
        return (
            "TikTok rejected the privacy setting. For unaudited apps, only "
            "private (SELF_ONLY) posts are allowed."
        )
    if msg:
        return f"TikTok API error ({code}): {msg}"
    return f"TikTok API error ({code}): {raw[:300]}"


def ensure_fresh_token(owner_id: str) -> dict[str, Any]:
    """Refresh access token if expired / near expiry. Returns secrets row."""
    from creator_credentials import get_tiktok_secrets, save_tiktok_tokens

    secrets = get_tiktok_secrets(owner_id)
    if not secrets:
        raise RuntimeError("TikTok is not connected for this account.")

    expires_at = secrets.get("expires_at")
    needs_refresh = True
    if expires_at:
        try:
            exp = datetime.fromisoformat(str(expires_at).replace("Z", "+00:00"))
            if exp.tzinfo is None:
                exp = exp.replace(tzinfo=timezone.utc)
            # Refresh 5 minutes early
            needs_refresh = exp.timestamp() <= datetime.now(timezone.utc).timestamp() + 300
        except ValueError:
            needs_refresh = True

    if not needs_refresh:
        return secrets

    refresh = str(secrets.get("refresh_token") or "")
    if not refresh:
        raise RuntimeError("TikTok refresh token missing — reconnect in Settings.")

    token = refresh_access_token(refresh)
    access_token = str(token.get("access_token") or "")
    refresh_token = str(token.get("refresh_token") or refresh)
    open_id = str(token.get("open_id") or secrets.get("open_id") or "")
    if not access_token or not open_id:
        raise RuntimeError("TikTok token refresh failed.")

    display_name = secrets.get("display_name") or fetch_display_name(access_token)
    save_tiktok_tokens(
        owner_id,
        access_token=access_token,
        refresh_token=refresh_token,
        open_id=open_id,
        scope=str(token.get("scope") or secrets.get("scope") or "") or None,
        expires_at=token_expiry_iso(token.get("expires_in")),
        refresh_expires_at=token_expiry_iso(token.get("refresh_expires_in"))
        or secrets.get("refresh_expires_at"),
        display_name=display_name,
    )
    fresh = get_tiktok_secrets(owner_id)
    if not fresh:
        raise RuntimeError("TikTok credentials missing after refresh.")
    return fresh


def query_creator_info(access_token: str) -> dict[str, Any]:
    parsed = _json_request(CREATOR_INFO_URL, token=access_token, body={})
    data = parsed.get("data") if isinstance(parsed.get("data"), dict) else {}
    return data


def _unaudited_client() -> bool:
    """Unaudited TikTok apps may only Direct Post as SELF_ONLY."""
    raw = (os.environ.get("TIKTOK_AUDIT_APPROVED") or "").strip().lower()
    return raw not in ("1", "true", "yes", "on")


def resolve_privacy(requested: str | None, creator: dict[str, Any]) -> str:
    options = creator.get("privacy_level_options") or []
    if not isinstance(options, list):
        options = []

    # Until Content Posting passes TikTok audit, only SELF_ONLY is accepted.
    if _unaudited_client():
        return "SELF_ONLY"

    wanted = PRIVACY_MAP.get((requested or "private").strip(), "SELF_ONLY")
    if wanted in options:
        return wanted
    for fallback in ("SELF_ONLY", "MUTUAL_FOLLOW_FRIENDS", "FOLLOWER_OF_CREATOR"):
        if fallback in options:
            return fallback
    if options:
        return str(options[0])
    return "SELF_ONLY"


def _chunk_plan(size: int) -> tuple[int, int]:
    """Return (chunk_size, total_chunk_count) per TikTok FILE_UPLOAD rules.

    total_chunk_count must equal floor(video_size / chunk_size).
    When count is 1, chunk_size must equal video_size.
    """
    if size <= 0:
        raise RuntimeError("Video file is empty")
    # Whole-file upload required under 5MB and preferred up to 64MB.
    if size <= MAX_SINGLE:
        return size, 1
    # Split large files: pick a count, then round chunk_size DOWN so
    # floor(size / chunk_size) still equals that count. Final PUT absorbs
    # the remainder (may exceed chunk_size, up to 128MB).
    count = int(math.ceil(size / MAX_SINGLE))
    chunk = size // count
    if chunk < MIN_CHUNK:
        chunk = MIN_CHUNK
        count = max(1, size // chunk)
    return chunk, count


def init_direct_post(
    access_token: str,
    *,
    title: str,
    privacy_level: str,
    video_size: int,
    disable_comment: bool = False,
    disable_duet: bool = False,
    disable_stitch: bool = False,
) -> dict[str, Any]:
    chunk_size, total_chunks = _chunk_plan(video_size)
    body = {
        "post_info": {
            "title": (title or "")[:2200],
            "privacy_level": privacy_level,
            "disable_duet": bool(disable_duet),
            "disable_comment": bool(disable_comment),
            "disable_stitch": bool(disable_stitch),
            "brand_content_toggle": False,
            "brand_organic_toggle": False,
        },
        "source_info": {
            "source": "FILE_UPLOAD",
            "video_size": int(video_size),
            "chunk_size": int(chunk_size),
            "total_chunk_count": int(total_chunks),
        },
    }
    parsed = _json_request(INIT_URL, token=access_token, body=body)
    data = parsed.get("data") if isinstance(parsed.get("data"), dict) else {}
    if not data.get("upload_url") or not data.get("publish_id"):
        raise RuntimeError(f"TikTok init missing upload fields: {parsed}")
    return {
        "publish_id": data["publish_id"],
        "upload_url": data["upload_url"],
        "chunk_size": chunk_size,
        "total_chunks": total_chunks,
    }


def upload_video_file(
    upload_url: str,
    path: Path,
    chunk_size: int,
    total_chunks: int,
) -> None:
    """Upload sequentially. Final chunk absorbs remainder (may exceed chunk_size)."""
    size = path.stat().st_size
    with path.open("rb") as f:
        for i in range(total_chunks):
            start = i * chunk_size
            if i == total_chunks - 1:
                end = size - 1
            else:
                end = start + chunk_size - 1
            chunk = f.read(end - start + 1)
            if len(chunk) != (end - start + 1):
                raise RuntimeError("Unexpected short read while uploading to TikTok")
            req = urllib.request.Request(
                upload_url,
                data=chunk,
                method="PUT",
                headers={
                    "Content-Type": "video/mp4",
                    "Content-Length": str(len(chunk)),
                    "Content-Range": f"bytes {start}-{end}/{size}",
                },
            )
            try:
                with urllib.request.urlopen(req, timeout=300) as resp:
                    resp.read()
            except urllib.error.HTTPError as e:
                detail = e.read().decode("utf-8", errors="replace")
                raise RuntimeError(
                    f"TikTok upload HTTP {e.code}: {detail}"
                ) from e


def fetch_publish_status(access_token: str, publish_id: str) -> dict[str, Any]:
    parsed = _json_request(
        STATUS_URL,
        token=access_token,
        body={"publish_id": publish_id},
    )
    data = parsed.get("data") if isinstance(parsed.get("data"), dict) else {}
    return data


def publish_video_file(
    owner_id: str,
    video_path: Path,
    *,
    title: str,
    privacy: str = "private",
    disable_comment: bool = False,
    disable_duet: bool = False,
    disable_stitch: bool = False,
) -> dict[str, Any]:
    if not video_path.is_file():
        raise RuntimeError(f"Video not found: {video_path}")

    secrets = ensure_fresh_token(owner_id)
    token = str(secrets["access_token"])
    scope = str(secrets.get("scope") or "")
    if "video.publish" not in scope.split(","):
        raise RuntimeError(
            "TikTok connection is missing video.publish — reconnect in Settings "
            "after enabling Content Posting API."
        )

    creator = query_creator_info(token)
    privacy_level = resolve_privacy(privacy, creator)
    size = video_path.stat().st_size
    init = init_direct_post(
        token,
        title=title,
        privacy_level=privacy_level,
        video_size=size,
        disable_comment=disable_comment,
        disable_duet=disable_duet,
        disable_stitch=disable_stitch,
    )
    upload_video_file(
        init["upload_url"],
        video_path,
        init["chunk_size"],
        init["total_chunks"],
    )

    status = {}
    try:
        status = fetch_publish_status(token, init["publish_id"])
    except Exception as e:
        status = {"status": "unknown", "error": str(e)}

    return {
        "success": True,
        "publish_id": init["publish_id"],
        "privacy_level": privacy_level,
        "display_name": secrets.get("display_name"),
        "creator": {
            "privacy_level_options": creator.get("privacy_level_options"),
            "comment_disabled": creator.get("comment_disabled"),
            "duet_disabled": creator.get("duet_disabled"),
            "stitch_disabled": creator.get("stitch_disabled"),
            "max_video_post_duration_sec": creator.get("max_video_post_duration_sec"),
        },
        "status": status,
        "note": (
            "Unaudited TikTok apps can only post privately until Content Posting "
            "passes audit."
            if privacy_level == "SELF_ONLY"
            else None
        ),
    }
