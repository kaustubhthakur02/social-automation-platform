"""Uploaded images: checks them, turns them into what Instagram accepts, stores them, and serves them.

They live in the media folder and are public, because approvers and Meta open them without a login.
Their long random names can't be guessed.
"""

import io
import re
import secrets
from pathlib import Path

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse
from PIL import Image, ImageOps

from app.config import settings

router = APIRouter(include_in_schema=False)

# Instagram's limits: https://developers.facebook.com/docs/instagram-platform/instagram-graph-api/reference/ig-user/media
MAX_WIDTH, MIN_WIDTH = 1440, 320
TALLEST, WIDEST = 4 / 5, 1.91
ROUNDING = 0.01  # 1080 x 1351 is close enough
MAX_UPLOAD_MB = 15
MAX_PIXELS = 40_000_000  # a small file can unpack to a huge image and fill the memory
NAME = re.compile(r"[0-9a-f]{32}\.jpg")


class ImageError(Exception):
    """The message is shown to the admin."""


def prepare(filename: str, data: bytes) -> Image.Image:
    """Check one upload and return it upright, without transparency, and not too wide."""
    if len(data) > MAX_UPLOAD_MB * 1024 * 1024:
        raise ImageError(f"{filename} is larger than {MAX_UPLOAD_MB} MB.")
    try:
        image = Image.open(io.BytesIO(data), formats=["JPEG", "PNG", "WEBP"])
        if image.width * image.height > MAX_PIXELS:
            raise ImageError(f"{filename} is too large: {image.width} x {image.height}. Use 1080 x 1350.")
        profile = image.info.get("icc_profile") if image.mode in ("RGB", "RGBA") else None
        image = ImageOps.exif_transpose(image)  # phones store "turn this photo" separately
        image = image.convert("RGBA")
    except ImageError:
        raise
    except Exception as error:  # a damaged file can fail in many ways
        raise ImageError(f"{filename} can't be read. Save it as JPG or PNG and try again.") from error

    ratio = image.width / image.height
    if not TALLEST - ROUNDING <= ratio <= WIDEST + ROUNDING:
        problem = "tall" if ratio < TALLEST else "wide"
        raise ImageError(
            f"{filename} is too {problem} for Instagram: {image.width} x {image.height}. Use 1080 x 1350 or 1080 x 1080."
        )
    if image.width < MIN_WIDTH:
        raise ImageError(f"{filename} is too small: {image.width} px wide. Use 1080 px.")
    if image.width > MAX_WIDTH:
        image = image.resize((MAX_WIDTH, round(MAX_WIDTH / ratio)), Image.Resampling.LANCZOS)
    flat = Image.new("RGB", image.size, "white")
    flat.paste(image, mask=image.getchannel("A"))
    flat.info = {"icc_profile": profile} if profile else {}
    return flat


def file_order(filename: str) -> list:
    """slide_2 before slide_10."""
    return [(0, int(part), "") if part.isdecimal() else (1, 0, part) for part in re.split(r"(\d+)", filename.lower())]


def store(files: list[tuple[str, bytes]]) -> list[str]:
    """Save the images in file name order and return their addresses. Saves nothing if one is wrong."""
    files = sorted(files, key=lambda file: file_order(file[0]))
    images = []
    for name, data in files:
        image = prepare(name, data)
        if images and abs(image.width / image.height - images[0].width / images[0].height) > ROUNDING:
            raise ImageError(f"{name} has a different shape from {files[0][0]}. All slides need the same size.")
        images.append(image)

    folder = Path(settings.media_dir)
    folder.mkdir(exist_ok=True)
    urls = []
    for image in images:
        name = f"{secrets.token_hex(16)}.jpg"
        # A new file: details hidden in the photo, such as where it was taken, are not copied
        image.save(folder / name, "JPEG", quality=92, icc_profile=image.info.get("icc_profile"))
        urls.append(f"/media/{name}")
    return urls


@router.get("/media/{name}")
def media(name: str):
    path = Path(settings.media_dir) / name
    if not NAME.fullmatch(name) or not path.is_file():
        raise HTTPException(status_code=404, detail="Not found")
    headers = {
        "Cache-Control": "public, max-age=31536000, immutable",  # a name is never used twice
        "X-Content-Type-Options": "nosniff",
        "X-Robots-Tag": "noindex",
    }
    return FileResponse(path, media_type="image/jpeg", headers=headers)
