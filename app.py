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
# CONFIGURATION
# --------------------------------------------------

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("social-downloader")

app = FastAPI(
    title="Social Downloader",
    description="Download publicly accessible videos you own or have permission to download.",
    version="1.2.0"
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

ALLOWED_EXTENSIONS = {
    ".mp4",
    ".mov",
    ".m4v",
    ".webm",
    ".mkv"
}


# --------------------------------------------------
# REQUEST MODEL
# --------------------------------------------------

class DownloadRequest(BaseModel):
    url: HttpUrl


# --------------------------------------------------
# AUTHENTICATION
# --------------------------------------------------

def authenticate(authorization: str):

    if not API_TOKEN:
        raise HTTPException(
            status_code=503,
            detail="Server API token is not configured."
        )

    if not authorization:
        raise HTTPException(
            status_code=401,
            detail="Authorization token missing."
        )

    supplied_token = authorization.strip()

    if supplied_token.lower().startswith("bearer "):
        supplied_token = supplied_token[7:].strip()

    if not hmac.compare_digest(supplied_token, API_TOKEN):
        raise HTTPException(
            status_code=401,
            detail="Invalid authorization token."
        )


# --------------------------------------------------
# URL VALIDATION
# --------------------------------------------------

def validate_url(url: str):

    parsed = urlparse(url)

    if parsed.scheme.lower() != "https":
        raise HTTPException(
            status_code=400,
            detail="HTTPS is required."
        )

    if parsed.username or parsed.password:
        raise HTTPException(
            status_code=400,
            detail="URLs containing login credentials are not allowed."
        )

    host = (parsed.hostname or "").lower().rstrip(".")

    allowed = any(
        host == domain or host.endswith("." + domain)
        for domain in ALLOWED_DOMAINS
    )

    if not allowed:
        raise HTTPException(
            status_code=400,
            detail="Unsupported social media platform."
        )


# --------------------------------------------------
# SERVICE ENDPOINTS
# --------------------------------------------------

@app.get("/")
def home():

    return {
        "service": "Social Downloader",
        "status": "online",
        "version": "1.2.0"
    }


@app.get("/health")
def health():

    return {
        "status": "healthy"
    }


# --------------------------------------------------
# VIDEO DOWNLOAD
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

        logger.info("Starting download: %s", url)

        output_template = str(
            Path(folder) / "video.%(ext)s"
        )

        options = {
            "outtmpl": output_template,

            "format": "best[ext=mp4]/best",

            "noplaylist": True,

            "max_filesize": MAX_SIZE,

            "socket_timeout": 30,

            "retries": 3,

            "fragment_retries": 3,

            "extractor_retries": 2,

            "quiet": True,

            "no_warnings": True,

            "restrictfilenames": True,

            "merge_output_format": "mp4",

            "overwrites": True
        }

        with YoutubeDL(options) as ydl:
            ydl.download([url])

        # Find downloaded video files
        files = [
            file
            for file in Path(folder).iterdir()
            if file.is_file()
            and file.suffix.lower() in ALLOWED_EXTENSIONS
        ]

        if not files:

            raise HTTPException(
                status_code=422,
                detail="No downloadable video was found."
            )

        # Select the largest resulting video file
        video = max(
            files,
            key=lambda file: file.stat().st_size
        )

        file_size = video.stat().st_size

        if file_size == 0:

            raise HTTPException(
                status_code=422,
                detail="The downloaded video file is empty."
            )

        if file_size > MAX_SIZE:

            raise HTTPException(
                status_code=413,
                detail="Video exceeds the 100 MB limit."
            )

        # Determine the actual content type
        media_type = (
            mimetypes.guess_type(video.name)[0]
            or "application/octet-stream"
        )

        # Preserve the actual file extension
        filename = (
            "Social_Download" + video.suffix.lower()
        )

        logger.info(
            "Download completed: %s (%s bytes)",
            filename,
            file_size
        )

        return FileResponse(
            path=str(video),
            media_type=media_type,
            filename=filename,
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

        logger.exception(
            "yt-dlp extraction failed"
        )

        shutil.rmtree(
            folder,
            ignore_errors=True
        )

        raise HTTPException(
            status_code=422,
            detail=(
                "Unable to extract this video. "
                "The platform may restrict access, "
                "require authentication, or have changed "
                "its video delivery system."
            )
        )

    except Exception:

        logger.exception(
            "Unexpected download error"
        )

        shutil.rmtree(
            folder,
            ignore_errors=True
        )

        raise HTTPException(
            status_code=500,
            detail="An unexpected download error occurred."
        )
        
