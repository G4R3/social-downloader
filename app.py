import os
import hmac
import shutil
import tempfile
import logging
import mimetypes

from pathlib import Path
from urllib.parse import urlparse

from fastapi import FastAPI, HTTPException, Header
from fastapi.responses import FileResponse
from pydantic import BaseModel, HttpUrl
from starlette.background import BackgroundTask

from yt_dlp import YoutubeDL
from yt_dlp.utils import DownloadError


# --------------------------------------------------
# LOGGING
# --------------------------------------------------

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("social-downloader")


# --------------------------------------------------
# APPLICATION SETTINGS
# --------------------------------------------------

app = FastAPI(
    title="Social Downloader",
    description="Self-hosted social media video downloader API",
    version="1.1.0"
)

API_TOKEN = os.getenv("API_TOKEN", "").strip()

MAX_SIZE = 100 * 1024 * 1024


# --------------------------------------------------
# ALLOWED PLATFORMS
# --------------------------------------------------

ALLOWED_DOMAINS = {
    "tiktok.com",
    "instagram.com",
    "facebook.com",
    "fb.watch",
    "x.com",
    "twitter.com",
    "youtube.com",
    "youtu.be",
    "threads.net",
    "pinterest.com",
    "pin.it",
    "snapchat.com"
}


# --------------------------------------------------
# REQUEST MODEL
# --------------------------------------------------

class DownloadRequest(BaseModel):
    url: HttpUrl


# --------------------------------------------------
# AUTHENTICATION
# --------------------------------------------------

def authenticate(token: str):

    if not API_TOKEN:
        raise HTTPException(
            status_code=503,
            detail="Server API token is not configured"
        )

    if not token:
        raise HTTPException(
            status_code=401,
            detail="Authorization token missing"
        )

    token = token.strip()

    if token.lower().startswith("bearer "):
        token = token[7:].strip()

    if not hmac.compare_digest(token, API_TOKEN):
        raise HTTPException(
            status_code=401,
            detail="Invalid authorization token"
        )


# --------------------------------------------------
# URL VALIDATION
# --------------------------------------------------

def validate_url(url: str):

    parsed = urlparse(url)

    if parsed.scheme != "https":
        raise HTTPException(
            status_code=400,
            detail="HTTPS is required"
        )

    if parsed.username or parsed.password:
        raise HTTPException(
            status_code=400,
            detail="Invalid URL"
        )

    host = (parsed.hostname or "").lower().rstrip(".")

    allowed = any(
        host == domain or host.endswith("." + domain)
        for domain in ALLOWED_DOMAINS
    )

    if not allowed:
        raise HTTPException(
            status_code=400,
            detail="Unsupported social media platform"
        )


# --------------------------------------------------
# HOME
# --------------------------------------------------

@app.get("/")
def home():

    return {
        "service": "Social Downloader",
        "status": "online",
        "version": "1.1.0"
    }


# --------------------------------------------------
# HEALTH CHECK
# --------------------------------------------------

@app.get("/health")
def health():

    return {
        "status": "healthy"
    }


# --------------------------------------------------
# DOWNLOAD ENDPOINT
# --------------------------------------------------

@app.post("/download")
def download(
    request: DownloadRequest,
    authorization: str = Header(default="")
):

    authenticate(authorization)

    url = str(request.url)

    validate_url(url)

    folder = tempfile.mkdtemp(prefix="social_")

    try:

        output_template = str(
            Path(folder) / "video.%(ext)s"
        )

        options = {

            "outtmpl": output_template,

            "format": "best[ext=mp4]/best",

            # YouTube JavaScript challenge support
            "js_runtimes": {
                "deno": {}
            },

            "remote_components": [
                "ejs:github"
            ],

            "noplaylist": True,

            "max_filesize": MAX_SIZE,

            "socket_timeout": 30,

            "retries": 2,

            "quiet": True,

            "no_warnings": False,

            "restrictfilenames": True,

            "merge_output_format": "mp4"
        }

        logger.info("Starting download for: %s", url)

        with YoutubeDL(options) as ydl:
            ydl.download([url])

        allowed_extensions = {
            ".mp4",
            ".mov",
            ".m4v",
            ".webm",
            ".mkv"
        }

        files = [
            file for file in Path(folder).iterdir()
            if file.is_file()
            and file.suffix.lower() in allowed_extensions
        ]

        if not files:
            raise HTTPException(
                status_code=422,
                detail="No downloadable video was found"
            )

        video = max(
            files,
            key=lambda file: file.stat().st_size
        )

        if video.stat().st_size > MAX_SIZE:
            raise HTTPException(
                status_code=413,
                detail="Video exceeds the 100 MB limit"
            )

        media_type = (
            mimetypes.guess_type(video.name)[0]
            or "application/octet-stream"
        )

        logger.info(
            "Download completed successfully: %s",
            video.name
        )

        return FileResponse(
            path=str(video),
            media_type=media_type,
            filename="Social_Download" + video.suffix.lower(),
            background=BackgroundTask(
                shutil.rmtree,
                folder,
                ignore_errors=True
            )
        )

    except HTTPException:

        shutil.rmtree(
            folder,
            ignore_errors=True
        )

        raise

    except DownloadError:

        logger.exception("yt-dlp download failed")

        shutil.rmtree(
            folder,
            ignore_errors=True
        )

        raise HTTPException(
            status_code=422,
            detail="Unable to download this video. Check the URL and platform availability."
        )

    except Exception:

        logger.exception("Unexpected download error")

        shutil.rmtree(
            folder,
            ignore_errors=True
        )

        raise HTTPException(
            status_code=500,
            detail="An unexpected download error occurred"
        )
        
