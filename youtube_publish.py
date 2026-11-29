"""
YouTube Shorts publish via Data API v3 using per-creator OAuth tokens.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from youtube_oauth import (
    fetch_channel_title,
    refresh_access_token,
    token_expiry_iso,
)

PRIVACY_MAP = {
    "public": "public",
    "unlisted": "unlisted",
    "private": "private",
}


def ensure_fresh_token(owner_id: str) -> dict[str, Any]:
    from creator_credentials import get_youtube_secrets, save_youtube_tokens
    from datetime import datetime, timezone

    secrets = get_youtube_secrets(owner_id)
    if not secrets:
        raise RuntimeError("YouTube is not connected for this account.")

    expires_at = secrets.get("expires_at")
    needs_refresh = True
    if expires_at:
        try:
            exp = datetime.fromisoformat(str(expires_at).replace("Z", "+00:00"))
            if exp.tzinfo is None:
                exp = exp.replace(tzinfo=timezone.utc)
            needs_refresh = exp.timestamp() <= datetime.now(timezone.utc).timestamp() + 300
        except ValueError:
            needs_refresh = True

    if not needs_refresh and secrets.get("access_token"):
        return secrets

    refreshed = refresh_access_token(secrets)
    access_token = str(refreshed.get("token") or "")
    if not access_token:
        raise RuntimeError("YouTube token refresh failed.")

    display_name = secrets.get("display_name") or fetch_channel_title(access_token)
    save_youtube_tokens(
        owner_id,
        access_token=access_token,
        refresh_token=str(refreshed.get("refresh_token") or secrets.get("refresh_token") or ""),
        token_uri=str(refreshed.get("token_uri") or secrets.get("token_uri") or ""),
        client_id=str(refreshed.get("client_id") or secrets.get("client_id") or ""),
        client_secret=str(refreshed.get("client_secret") or secrets.get("client_secret") or ""),
        scopes=refreshed.get("scopes") or secrets.get("scopes"),
        expires_at=token_expiry_iso(expiry=refreshed.get("expiry")),
        display_name=display_name,
    )
    fresh = get_youtube_secrets(owner_id)
    if not fresh:
        raise RuntimeError("YouTube credentials missing after refresh.")
    return fresh


def publish_video_file(
    owner_id: str,
    video_path: Path,
    *,
    title: str,
    description: str = "",
    privacy: str = "public",
    tags: list[str] | None = None,
) -> dict[str, Any]:
    if not video_path.is_file():
        raise RuntimeError(f"Video not found: {video_path}")

    secrets = ensure_fresh_token(owner_id)
    privacy_status = PRIVACY_MAP.get((privacy or "public").strip().lower(), "public")
    # Unverified Google apps often cannot set public — allow override via env.
    force = (os.environ.get("YOUTUBE_FORCE_PRIVACY") or "").strip().lower()
    if force in PRIVACY_MAP:
        privacy_status = PRIVACY_MAP[force]

    hook = (title or "").strip() or "Braindance clip"
    if "#shorts" not in hook.lower():
        yt_title = f"{hook} #Shorts"
    else:
        yt_title = hook
    yt_title = yt_title[:100]

    desc = (description or "").strip()
    if "#shorts" not in desc.lower():
        desc = f"{desc}\n\n#Shorts".strip() if desc else "#Shorts"

    tag_list = [t.lstrip("#") for t in (tags or ["Shorts", "DJ", "ElectronicMusic"]) if t]

    from google.oauth2.credentials import Credentials
    from googleapiclient.discovery import build
    from googleapiclient.http import MediaFileUpload

    info = {
        "token": secrets.get("access_token"),
        "refresh_token": secrets.get("refresh_token"),
        "token_uri": secrets.get("token_uri") or "https://oauth2.googleapis.com/token",
        "client_id": secrets.get("client_id"),
        "client_secret": secrets.get("client_secret"),
        "scopes": secrets.get("scopes"),
    }
    creds = Credentials.from_authorized_user_info(info)
    youtube = build("youtube", "v3", credentials=creds, cache_discovery=False)

    body = {
        "snippet": {
            "title": yt_title,
            "description": desc,
            "tags": tag_list,
            "categoryId": "10",
        },
        "status": {
            "privacyStatus": privacy_status,
            "selfDeclaredMadeForKids": False,
        },
    }
    media = MediaFileUpload(str(video_path), chunksize=-1, resumable=True, mimetype="video/mp4")
    request = youtube.videos().insert(part="snippet,status", body=body, media_body=media)

    response = None
    while response is None:
        _status, response = request.next_chunk()

    video_id = response.get("id")
    if not video_id:
        raise RuntimeError(f"YouTube upload returned no video id: {response}")

    shorts_url = f"https://youtube.com/shorts/{video_id}"
    return {
        "success": True,
        "video_id": video_id,
        "url": shorts_url,
        "privacy_status": privacy_status,
        "display_name": secrets.get("display_name"),
        "title": yt_title,
    }
