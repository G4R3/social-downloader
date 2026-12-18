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
# APPLICATION CONFIGURATION
# --------------------------------------------------

app = FastAPI(
    title="Social Downloader",
    description="Social media video downloader API",
    version="1.4.0"
)

API_TOKEN = os.getenv("API_TOKEN", "").strip()

MAX_SIZE = 100 * 1024 * 1024

ALLOWED_EXTENSIONS = {
    ".mp4",
    ".mov",
    ".m4v",
    ".webm",
    ".mkv"
}


# --------------------------------------------------
# SUPPORTED DOMAINS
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
            detail="Invalid URL."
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

    return host


# --------------------------------------------------
# PLATFORM DETECTION
# --------------------------------------------------

def get_platform(host: str):

    if host == "youtu.be" or host.endswith("youtube.com"):
        return "youtube"

    if host.endswith("instagram.com"):
        return "instagram"

    if host.endswith("tiktok.com"):
        return "tiktok"

    if host.endswith("facebook.com") or host == "fb.watch":
        return "facebook"

    if host.endswith("twitter.com") or host.endswith("x.com"):
        return "x"

    if host.endswith("threads.net"):
        return "threads"

    if host.endswith("pinterest.com") or host == "pin.it":
        return "pinterest"

    if host.endswith("snapchat.com"):
        return "snapchat"

    return "unknown"


# --------------------------------------------------
# DOWNLOAD OPTIONS
# --------------------------------------------------

def get_download_options(folder: str, platform: str):

    options = {

        "outtmpl": str(
            Path(folder) / "video.%(ext)s"
        ),

        "format": "best[ext=mp4]/best",

        "noplaylist": True,

        "max_filesize": MAX_SIZE,

        "socket_timeout": 30,

        "retries": 3,

        "fragment_retries": 3,

        "extractor_retries": 2,

        "quiet": True,

        "no_warnings": False,

        "restrictfilenames": True,

        "merge_output_format": "mp4",

        # YouTube JavaScript challenge support.
        # Deno must also be installed on Render.

        "js_runtimes": {
            "deno": {}
        },

        "remote_components": [
            "ejs:github"
        ]
    }

    # Do not force an unsupported Instagram
    # impersonation target.

    # Do not force a single YouTube player client.
    # Allow yt-dlp to select supported clients.

    logger.info(
        "Download configuration prepared for %s",
        platform
    )

    return options


# --------------------------------------------------
# HOME
# --------------------------------------------------

@app.get("/")
def home():

    return {
        "service": "Social Downloader",
        "status": "online",
        "version": "1.4.0"
    }


# --------------------------------------------------
# HEALTH CHECK
# --------------------------------------------------

@app.get("/health")
def health():

    return {
        "status": "healthy",
        "version": "1.4.0"
    }


# --------------------------------------------------
# PLATFORM INFORMATION
# --------------------------------------------------

@app.get("/platforms")
def platforms():

    return {
        "supported": [
            "TikTok",
            "Instagram",
            "Facebook",
            "YouTube",
            "X",
            "Threads",
            "Pinterest",
            "Snapchat"
        ],
        "note": (
            "Extraction depends on public availability, "
            "platform restrictions and yt-dlp support."
        )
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

    host = validate_url(url)

    platform = get_platform(host)

    folder = tempfile.mkdtemp(
        prefix="social_"
    )

    try:

        logger.info(
            "Starting %s download",
            platform
        )

        options = get_download_options(
            folder,
            platform
        )

        with YoutubeDL(options) as ydl:
            ydl.download([url])

        files = [
            file
            for file in Path(folder).iterdir()
            if (
                file.is_file()
                and file.suffix.lower() in ALLOWED_EXTENSIONS
            )
        ]

        if not files:

            raise HTTPException(
                status_code=422,
                detail="No downloadable video was found."
            )

        video = max(
            files,
            key=lambda file: file.stat().st_size
        )

        file_size = video.stat().st_size

        if file_size == 0:

            raise HTTPException(
                status_code=422,
                detail="Downloaded file is empty."
            )

        if file_size > MAX_SIZE:

            raise HTTPException(
                status_code=413,
                detail="Video exceeds the 100 MB limit."
            )

        media_type = (
            mimetypes.guess_type(video.name)[0]
            or "application/octet-stream"
        )

        filename = (
            "Social_Download" + video.suffix.lower()
        )

        logger.info(
            "%s download completed: %s (%s bytes)",
            platform,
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
            "%s extraction failed",
            platform
        )

        shutil.rmtree(
            folder,
            ignore_errors=True
        )

        raise HTTPException(
            status_code=422,
            detail=(
                f"{platform.capitalize()} could not provide this video. "
                "It may be unavailable or restricted."
            )
        )

    except Exception:

        logger.exception(
            "Unexpected %s download error",
            platform
        )

        shutil.rmtree(
            folder,
            ignore_errors=True
        )

        raise HTTPException(
            status_code=500,
            detail="An unexpected download error occurred."
        )
