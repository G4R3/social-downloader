
import os
import hmac
import shutil
import tempfile
import logging
import mimetypes

from pathlib import Path
from urllib.parse import urlparse

from fastapi import (
    FastAPI,
    HTTPException,
    Depends
)
from fastapi.security import APIKeyHeader
from fastapi.responses import FileResponse
from pydantic import BaseModel, HttpUrl
from starlette.background import BackgroundTask

from yt_dlp import YoutubeDL
from yt_dlp.utils import DownloadError


# --------------------------------------------------
# CONFIGURATION
# --------------------------------------------------

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("social-downloader")

app = FastAPI(
    title="Social Downloader",
    description="Self-hosted social media video downloader API",
    version="1.0.0"
)

API_TOKEN = os.getenv("API_TOKEN", "").strip()

MAX_SIZE = 100 * 1024 * 1024  # 100 MB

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
# AUTHENTICATION
# --------------------------------------------------

# Creates a proper Authorize button in Swagger.
authorization_scheme = APIKeyHeader(
    name="Authorization",
    scheme_name="AuthorizationToken",
    description="Enter your Render API_TOKEN value without Bearer.",
    auto_error=False
)


def authenticate(token: str = Depends(authorization_scheme)):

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

    # Accept either raw tokens or Bearer tokens.
    if token.lower().startswith("bearer "):
        token = token[7:].strip()

    if not hmac.compare_digest(token, API_TOKEN):
        raise HTTPException(
            status_code=401,
            detail="Invalid authorization token"
        )

    return True


# --------------------------------------------------
# REQUEST MODEL
# --------------------------------------------------

class DownloadRequest(BaseModel):
    url: HttpUrl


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
        "version": "1.0.0"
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
    authenticated: bool = Depends(authenticate)
):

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
            "noplaylist": True,
            "max_filesize": MAX_SIZE,
            "socket_timeout": 20,
            "retries": 2,
            "quiet": True,
            "no_warnings": True,
            "restrictfilenames": True,
            "merge_output_format": "mp4"
        }

        # Download video.
        with YoutubeDL(options) as ydl:
            ydl.download([url])

        # Find downloaded video.
        allowed_extensions = {
            ".mp4",
            ".mov",
            ".m4v",
            ".webm",
            ".mkv"
        }

        files = [
            f for f in Path(folder).iterdir()
            if f.is_file()
            and f.suffix.lower() in allowed_extensions
        ]

        if not files:
            raise HTTPException(
                status_code=422,
                detail="No downloadable video was found"
            )

        video = max(
            files,
            key=lambda f: f.stat().st_size
        )

        # Enforce maximum file size.
        if video.stat().st_size > MAX_SIZE:
            raise HTTPException(
                status_code=413,
                detail="Video exceeds the 100 MB limit"
            )

        media_type = (
            mimetypes.guess_type(video.name)[0]
            or "application/octet-stream"
        )

        # Return video and clean temporary directory.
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
        shutil.rmtree(folder, ignore_errors=True)
        raise

    except DownloadError:
        logger.exception("Video download failed")
        shutil.rmtree(folder, ignore_errors=True)

        raise HTTPException(
            status_code=422,
            detail="Unable to download this video. Check the URL and platform availability."
        )

    except Exception:
        logger.exception("Unexpected download error")
        shutil.rmtree(folder, ignore_errors=True)

        raise HTTPException(
            status_code=500,
            detail="An unexpected download error occurred"
        )
