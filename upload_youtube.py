import json
import os
import re
import sys
from pathlib import Path

import requests

TOKEN_URL = "https://oauth2.googleapis.com/token"
UPLOAD_URL = "https://www.googleapis.com/upload/youtube/v3/videos"


def _set_github_output(key: str, value: str) -> None:
    gh_out = os.environ.get("GITHUB_OUTPUT")
    if gh_out:
        with open(gh_out, "a", encoding="utf-8") as f:
            f.write(f"{key}={value}\n")


def _clean_title(title: str) -> str:
    t = (title or "").replace("**", "").replace("__", "").replace("`", "")
    t = t.lstrip("/").strip()
    t = re.sub(r"\s+", " ", t).strip()
    return t[:100]


def get_access_token(client_id: str, client_secret: str, refresh_token: str) -> str:
    r = requests.post(
        TOKEN_URL,
        data={
            "client_id": client_id,
            "client_secret": client_secret,
            "refresh_token": refresh_token,
            "grant_type": "refresh_token",
        },
        timeout=30,
    )
    if not r.ok:
        raise RuntimeError(f"Failed to refresh YouTube OAuth token ({r.status_code}): {r.text[:300]}")
    return r.json()["access_token"]


def upload_video(video_path: Path, meta: dict, access_token: str) -> str:
    if not video_path.exists():
        raise FileNotFoundError(f"Video file not found: {video_path}")

    title = _clean_title(meta.get("yt_title") or meta.get("title") or "")
    description = (meta.get("yt_description") or meta.get("description") or "").strip()
    raw_tags = meta.get("tags") or []
    tags = [str(t).strip()[:30] for t in raw_tags if str(t).strip()][:15]
    lang = meta.get("lang", "en")
    privacy = os.environ.get("YOUTUBE_PRIVACY", "public").strip().lower() or "public"

    body = {
        "snippet": {
            "title": title,
            "description": description,
            "categoryId": "28",
            "defaultLanguage": "en",
            "defaultAudioLanguage": "hi" if lang == "mix" else "en",
        },
        "status": {
            "privacyStatus": privacy,
            "selfDeclaredMadeForKids": False,
            "containsSyntheticMedia": True,
        },
    }
    if tags:
        body["snippet"]["tags"] = tags

    file_size = video_path.stat().st_size
    init_resp = requests.post(
        UPLOAD_URL,
        params={"uploadType": "resumable", "part": "snippet,status"},
        headers={
            "Authorization": f"Bearer {access_token}",
            "Content-Type": "application/json; charset=UTF-8",
            "X-Upload-Content-Length": str(file_size),
            "X-Upload-Content-Type": "video/mp4",
        },
        json=body,
        timeout=60,
    )
    if not init_resp.ok:
        raise RuntimeError(
            f"YouTube resumable upload init failed ({init_resp.status_code}): {init_resp.text[:400]}"
        )

    session_url = init_resp.headers.get("Location")
    if not session_url:
        raise RuntimeError("YouTube did not return a resumable upload Location header.")

    with video_path.open("rb") as fh:
        up_resp = requests.put(
            session_url,
            headers={
                "Authorization": f"Bearer {access_token}",
                "Content-Length": str(file_size),
                "Content-Type": "video/mp4",
            },
            data=fh,
            timeout=300,
        )
    if not up_resp.ok:
        raise RuntimeError(
            f"YouTube video upload failed ({up_resp.status_code}): {up_resp.text[:400]}"
        )

    result = up_resp.json()
    vid_id = result["id"]
    print(f"Uploaded to YouTube: https://youtube.com/shorts/{vid_id}")
    print(f"Title: {result.get('snippet', {}).get('title')}")
    print(f"containsSyntheticMedia: {result.get('status', {}).get('containsSyntheticMedia')}")
    return vid_id


def main() -> int:
    client_id = os.environ.get("YOUTUBE_CLIENT_ID", "").strip()
    client_secret = os.environ.get("YOUTUBE_CLIENT_SECRET", "").strip()
    refresh_token = os.environ.get("YOUTUBE_REFRESH_TOKEN", "").strip()

    if not (client_id and client_secret and refresh_token):
        print(
            "YouTube OAuth secrets not fully set "
            "(need YOUTUBE_CLIENT_ID, YOUTUBE_CLIENT_SECRET, YOUTUBE_REFRESH_TOKEN). "
            "Skipping direct YouTube upload."
        )
        _set_github_output("youtube_uploaded", "false")
        return 0

    out_dir = Path("out")
    meta_path = out_dir / "meta.json"
    if meta_path.exists():
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
    else:
        meta = {
            "yt_title": (out_dir / "title.txt").read_text(encoding="utf-8").strip(),
            "yt_description": (out_dir / "description.txt").read_text(encoding="utf-8").strip(),
        }

    access_token = get_access_token(client_id, client_secret, refresh_token)
    vid_id = upload_video(out_dir / "short.mp4", meta, access_token)
    _set_github_output("youtube_uploaded", "true")
    _set_github_output("youtube_id", vid_id)
    _set_github_output("youtube_url", f"https://youtube.com/shorts/{vid_id}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
