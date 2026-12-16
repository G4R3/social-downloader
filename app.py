
import os
import re
import hmac
import tempfile
import shutil
from pathlib import Path
from urllib.parse import urlparse

from fastapi import FastAPI, HTTPException, Header
from fastapi.responses import FileResponse
from pydantic import BaseModel, HttpUrl
from starlette.background import BackgroundTask
from yt_dlp import YoutubeDL

app = FastAPI(title="Social Downloader")

API_TOKEN = os.getenv("API_TOKEN", "")
MAX_SIZE = 100 * 1024 * 1024

ALLOWED_DOMAINS = {
    "tiktok.com", "instagram.com", "facebook.com",
    "fb.watch", "x.com", "twitter.com", "youtube.com",
    "youtu.be", "threads.net", "pinterest.com",
    "pin.it", "snapchat.com"
}

class DownloadRequest(BaseModel):
    url: HttpUrl

def authenticate(token):
    if not API_TOKEN or not token:
        raise HTTPException(401, "Unauthorized")
    if not hmac.compare_digest(token, API_TOKEN):
        raise HTTPException(401, "Unauthorized")

def validate_url(url):
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower().rstrip(".")

    if parsed.scheme != "https":
        raise HTTPException(400, "HTTPS required")

    if not any(
        host == domain or host.endswith("." + domain)
        for domain in ALLOWED_DOMAINS
    ):
        raise HTTPException(400, "Unsupported platform")

@app.get("/")
def home():
    return {"service": "Social Downloader", "status": "online"}

@app.get("/health")
def health():
    return {"status": "healthy"}

@app.post("/download")
def download(
    request: DownloadRequest,
    authorization: str = Header(default="")
):
    authenticate(authorization.removeprefix("Bearer ").strip())

    url = str(request.url)
    validate_url(url)

    folder = tempfile.mkdtemp(prefix="social_")

    try:
        options = {
            "outtmpl": str(Path(folder) / "video.%(ext)s"),
            "format": "best[ext=mp4]/best",
            "noplaylist": True,
            "max_filesize": MAX_SIZE,
            "socket_timeout": 20,
            "retries": 1,
            "quiet": True,
            "no_warnings": True,
        }

        with YoutubeDL(options) as ydl:
            ydl.download([url])

        files = [
            f for f in Path(folder).iterdir()
            if f.is_file() and f.suffix.lower()
            in {".mp4", ".mov", ".m4v", ".webm"}
        ]

        if not files:
            raise HTTPException(
                422, "No downloadable video was found"
            )

        video = files[0]

        if video.stat().st_size > MAX_SIZE:
            raise HTTPException(413, "Video too large")

        return FileResponse(
            str(video),
            media_type="video/mp4",
            filename="Social_Download.mp4",
            background=BackgroundTask(
                shutil.rmtree, folder, ignore_errors=True
            )
        )

    except HTTPException:
        shutil.rmtree(folder, ignore_errors=True)
        raise
    except Exception:
        shutil.rmtree(folder, ignore_errors=True)
        raise HTTPException(
            422, "Video unavailable or unsupported"
        )
      
