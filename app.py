import os
import hmac
import shutil
import tempfile
import logging
import mimetypes
import zipfile
import subprocess

from pathlib import Path
from urllib.parse import urlparse

from fastapi import FastAPI, HTTPException, Header
from fastapi.responses import FileResponse
from pydantic import BaseModel, HttpUrl
from starlette.background import BackgroundTask

from yt_dlp import YoutubeDL
from yt_dlp.utils import DownloadError


# ==================================================
# APPLICATION
# ==================================================

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("social-downloader")

VERSION = "2.0.0"

MAX_SIZE = 100 * 1024 * 1024
MAX_ITEMS = 20
EXTRACTION_TIMEOUT = 180

app = FastAPI(
    title="Social Downloader",
    description="Social media image and video downloader API",
    version=VERSION
)

API_TOKEN = os.getenv("API_TOKEN", "").strip()

VIDEO_EXTENSIONS = {
    ".mp4", ".mov", ".m4v", ".webm", ".mkv"
}

IMAGE_EXTENSIONS = {
    ".jpg", ".jpeg", ".png", ".webp", ".gif"
}

ALLOWED_EXTENSIONS = VIDEO_EXTENSIONS | IMAGE_EXTENSIONS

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


# ==================================================
# REQUEST MODEL
# ==================================================

class DownloadRequest(BaseModel):
    url: HttpUrl


# ==================================================
# AUTHENTICATION
# ==================================================

def authenticate(authorization: str):

    if not API_TOKEN:
        raise HTTPException(
            status_code=503,
            detail="Server API token is not configured."
        )

    supplied_token = (authorization or "").strip()

    if supplied_token.lower().startswith("bearer "):
        supplied_token = supplied_token[7:].strip()

    if not supplied_token or not hmac.compare_digest(
        supplied_token, API_TOKEN
    ):
        raise HTTPException(
            status_code=401,
            detail="Invalid or missing authorization token."
        )


# ==================================================
# URL VALIDATION
# ==================================================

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


# ==================================================
# PLATFORM DETECTION
# ==================================================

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


# ==================================================
# YT-DLP CONFIGURATION
# ==================================================

def get_download_options(folder: str, platform: str):

    return {
        "outtmpl": str(
            Path(folder) / "%(autonumber)03d_%(id)s.%(ext)s"
        ),

        "format": "best[ext=mp4]/best",

        "noplaylist": False,
        "playlistend": MAX_ITEMS,

        "max_filesize": MAX_SIZE,

        "socket_timeout": 30,
        "retries": 3,
        "fragment_retries": 3,
        "extractor_retries": 3,

        "quiet": True,
        "no_warnings": False,
        "restrictfilenames": True,

        "merge_output_format": "mp4",

        # YouTube JavaScript challenge support.
        # Deno must also be installed on Render.
        "js_runtimes": {
            "deno": {"path": "deno"}
        },

        "remote_components": [
            "ejs:github"
        ],

        "logger": logger
    }


# ==================================================
# FIND DOWNLOADED MEDIA
# ==================================================

def find_media(folder: str):

    root = Path(folder).resolve()
    found = []

    for file in root.rglob("*"):

        if not file.is_file():
            continue

        if file.suffix.lower() not in ALLOWED_EXTENSIONS:
            continue

        try:
            resolved = file.resolve()

            if root not in resolved.parents:
                continue

            if resolved.stat().st_size > 0:
                found.append(resolved)

        except OSError:
            logger.warning(
                "Could not inspect file: %s", file
            )

    return sorted(found)


# ==================================================
# INSTAGRAM IMAGE DOWNLOADER
# ==================================================

def download_instagram_images(url: str, folder: str):

    executable = shutil.which("gallery-dl")

    if not executable:
        logger.warning(
            "gallery-dl is not installed."
        )
        return []

    logger.info(
        "Attempting login-free Instagram image extraction."
    )

    try:

        result = subprocess.run(
            [
                executable,
                "--destination",
                folder,
                url
            ],
            capture_output=True,
            text=True,
            timeout=EXTRACTION_TIMEOUT,
            check=False
        )

    except subprocess.TimeoutExpired:

        logger.warning(
            "Instagram image extraction timed out."
        )

        return []

    if result.stdout:
        logger.info(
            "gallery-dl: %s",
            result.stdout[-1500:]
        )

    if result.stderr:
        logger.warning(
            "gallery-dl: %s",
            result.stderr[-1500:]
        )

    files = find_media(folder)

    if result.returncode != 0 and not files:

        logger.warning(
            "Instagram refused or restricted image extraction. "
            "No login cookies are configured."
        )

    return files


# ==================================================
# SIZE VALIDATION
# ==================================================

def check_media_size(files):

    total_size = sum(
        file.stat().st_size
        for file in files
    )

    if total_size > MAX_SIZE:
        raise HTTPException(
            status_code=413,
            detail="Total media exceeds the 100 MB limit."
        )

    return total_size


# ==================================================
# ZIP MULTIPLE FILES
# ==================================================

def create_archive(files, folder: str):

    archive_path = Path(folder) / "Social_Download.zip"

    with zipfile.ZipFile(
        archive_path,
        "w",
        compression=zipfile.ZIP_DEFLATED
    ) as archive:

        for index, file in enumerate(files, start=1):

            archive.write(
                file,
                arcname=f"{index:03d}_{file.name}"
            )

    return archive_path


# ==================================================
# RESPONSE
# ==================================================

def media_response(files, folder: str, platform: str):

    if not files:
        raise HTTPException(
            status_code=422,
            detail="No downloadable media was found."
        )

    total_size = check_media_size(files)

    # Single image or video.
    if len(files) == 1:

        media = files[0]

        media_type = (
            mimetypes.guess_type(media.name)[0]
            or "application/octet-stream"
        )

        filename = (
            "Social_Download" + media.suffix.lower()
        )

        logger.info(
            "%s download completed: %s (%s bytes)",
            platform,
            filename,
            total_size
        )

        return FileResponse(
            path=str(media),
            media_type=media_type,
            filename=filename,
            background=BackgroundTask(
                shutil.rmtree,
                folder,
                ignore_errors=True
            )
        )

    # Multiple images or videos.
    archive = create_archive(files, folder)

    logger.info(
        "%s multi-media download completed: %s files",
        platform,
        len(files)
    )

    return FileResponse(
        path=str(archive),
        media_type="application/zip",
        filename="Social_Download.zip",
        background=BackgroundTask(
            shutil.rmtree,
            folder,
            ignore_errors=True
        )
    )


# ==================================================
# HOME
# ==================================================

@app.get("/")
def home():

    return {
        "service": "Social Downloader",
        "status": "online",
        "version": VERSION
    }


# ==================================================
# HEALTH CHECK
# ==================================================

@app.get("/health")
def health():

    return {
        "status": "healthy",
        "version": VERSION
    }


# ==================================================
# SUPPORTED PLATFORMS
# ==================================================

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

        "media_types": [
            "Videos",
            "Images",
            "Multi-item posts where supported"
        ],

        "instagram": (
            "Login-free extraction only. "
            "Some posts may be unavailable."
        ),

        "note": (
            "Availability depends on public access, "
            "platform restrictions and extractor support. "
            "Only download content you own or have permission to save."
        )
    }


# ==================================================
# DOWNLOAD ENDPOINT
# ==================================================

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
            "Starting %s download.",
            platform
        )

        options = get_download_options(
            folder,
            platform
        )

        # First attempt: yt-dlp.
        try:

            with YoutubeDL(options) as ydl:
                ydl.download([url])

        except DownloadError:

            logger.exception(
                "%s yt-dlp extraction failed.",
                platform
            )

            if platform != "instagram":
                raise

        files = find_media(folder)

        # Instagram image fallback:
        # Try even if a video was already downloaded.
        if platform == "instagram":

            has_images = any(
                file.suffix.lower() in IMAGE_EXTENSIONS
                for file in files
            )

            if not has_images:

                logger.info(
                    "Trying Instagram image extraction."
                )

                download_instagram_images(
                    url,
                    folder
                )

                files = find_media(folder)

        if not files:

            raise HTTPException(
                status_code=422,
                detail=(
                    f"{platform.capitalize()} did not provide "
                    "downloadable media. The post may be "
                    "unavailable or restricted."
                )
            )

        return media_response(
            files,
            folder,
            platform
        )

    except HTTPException:

        shutil.rmtree(
            folder,
            ignore_errors=True
        )

        raise

    except subprocess.TimeoutExpired:

        shutil.rmtree(
            folder,
            ignore_errors=True
        )

        raise HTTPException(
            status_code=504,
            detail="Media extraction timed out."
        )

    except DownloadError:

        shutil.rmtree(
            folder,
            ignore_errors=True
        )

        raise HTTPException(
            status_code=422,
            detail=(
                f"{platform.capitalize()} could not provide "
                "this media. It may be unavailable or restricted."
            )
        )

    except Exception:

        logger.exception(
            "Unexpected %s download error.",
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
        
