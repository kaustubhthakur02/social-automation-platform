"""Images: checks uploads, turns them into what Instagram accepts, stores them, and serves them. Also stores Reels and music.

They live in the media folder and are public, because approvers and Meta open them without a login.
Their long random names can't be guessed.
"""

import io
import re
import secrets
from pathlib import Path

from fastapi import APIRouter, HTTPException, UploadFile
from fastapi.responses import FileResponse
from PIL import Image, ImageCms, ImageOps
from pillow_heif import register_heif_opener

from app.config import settings

router = APIRouter(include_in_schema=False)
register_heif_opener()  # iPhone photos (HEIC)

# Instagram's limits: https://developers.facebook.com/docs/instagram-platform/instagram-graph-api/reference/ig-user/media
MAX_WIDTH, MIN_WIDTH = 1440, 320
TALLEST, WIDEST = 4 / 5, 1.91
ROUNDING = 0.01  # 1080 x 1351 is close enough
MAX_UPLOAD_MB = 15
PHOTO_SIZE = (2700, 2700)  # twice the height of a slide: enough to crop from
MIN_PHOTO = 600
LOGO_SIZE = 800
MAX_PIXELS = 40_000_000  # a small file can unpack to a huge image and fill the memory
MEDIA_TYPES = {"jpg": "image/jpeg", "png": "image/png", "mp4": "video/mp4", "m4a": "audio/mp4"}
NAME = re.compile(rf"[0-9a-f]{{32}}\.({'|'.join(MEDIA_TYPES)})")


class ImageError(Exception):
    """The message is shown to the admin."""


def read_upload(file: UploadFile) -> bytes:
    return file.file.read(MAX_UPLOAD_MB * 1024 * 1024 + 1)  # one byte more shows that it is too large


def read(filename: str, data: bytes, shrink_to: tuple[int, int] | None = None) -> Image.Image:
    """Open one upload, upright. shrink_to makes a big one smaller first, to save memory."""
    if len(data) > MAX_UPLOAD_MB * 1024 * 1024:
        raise ImageError(f"{filename} is larger than {MAX_UPLOAD_MB} MB.")
    try:
        image = Image.open(io.BytesIO(data), formats=["JPEG", "PNG", "WEBP", "HEIF"])
        if image.width * image.height > MAX_PIXELS:
            raise ImageError(f"{filename} is too large: {image.width} x {image.height}. Use 1080 x 1350.")
        profile = image.info.get("icc_profile") if image.mode in ("RGB", "RGBA") else None
        if shrink_to:
            image.thumbnail(shrink_to, Image.Resampling.LANCZOS)
        image = ImageOps.exif_transpose(image)  # phones store "turn this photo" separately
        image = image.convert("RGBA")
    except ImageError:
        raise
    except Exception as error:  # a damaged file can fail in many ways
        raise ImageError(f"{filename} can't be read. Save it as JPG or PNG and try again.") from error
    image.info = {"icc_profile": profile} if profile else {}
    return image


def flatten(image: Image.Image) -> Image.Image:
    """Without transparency, and without the details hidden in the file."""
    flat = Image.new("RGB", image.size, "white")
    flat.paste(image, mask=image.getchannel("A"))
    profile = image.info.get("icc_profile")
    flat.info = {"icc_profile": profile} if profile else {}
    return flat


def prepare(filename: str, data: bytes) -> Image.Image:
    """Check one finished image and return it upright, without transparency, and not too wide."""
    image = read(filename, data)
    ratio = image.width / image.height
    if not TALLEST - ROUNDING <= ratio <= WIDEST + ROUNDING:
        problem = "tall" if ratio < TALLEST else "wide"
        raise ImageError(
            f"{filename} is too {problem} for Instagram: {image.width} x {image.height}. Use 1080 x 1350 or 1080 x 1080."
        )
    if image.width < MIN_WIDTH:
        raise ImageError(f"{filename} is too small: {image.width} px wide. Use 1080 px.")
    if image.width > MAX_WIDTH:
        info = image.info
        image = image.resize((MAX_WIDTH, round(MAX_WIDTH / ratio)), Image.Resampling.LANCZOS)
        image.info = info
    return flatten(image)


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

    return [save(image) for image in images]


def new_file(ending: str) -> tuple[Path, str]:
    """Where to write a new file, and its address."""
    folder = Path(settings.media_dir)
    folder.mkdir(exist_ok=True)
    name = f"{secrets.token_hex(16)}.{ending}"
    return folder / name, f"/media/{name}"


def save(image: Image.Image, format: str = "JPEG") -> str:
    """Write a new file and return its address. Details hidden in a photo, such as where it was taken, are not copied."""
    path, url = new_file("jpg" if format == "JPEG" else "png")
    options = {"quality": 92} if format == "JPEG" else {"optimize": True}
    image.save(path, format, icc_profile=image.info.get("icc_profile"), **options)
    return url


def store_photo(filename: str, data: bytes) -> str:
    """Save a photo of any shape, to put behind the text of a slide."""
    image = read(filename, data, PHOTO_SIZE)
    if min(image.size) < MIN_PHOTO:
        raise ImageError(
            f"{filename} is too small: {image.width} x {image.height}. It would look blurred;"
            f" use a photo of at least {MIN_PHOTO} px on each side."
        )
    # Colours are converted now, because a finished slide mixes the photo with the brand's colours
    return save(to_srgb(flatten(image)))


def store_logo(filename: str, data: bytes) -> str:
    """Save a logo with its transparency."""
    image = read(filename, data)
    if image.getchannel("A").getbbox() is None:
        raise ImageError(f"{filename} is empty.")
    image.thumbnail((LOGO_SIZE, LOGO_SIZE), Image.Resampling.LANCZOS)
    image.info = {}
    return save(image, "PNG")


def to_srgb(image: Image.Image) -> Image.Image:
    profile = image.info.get("icc_profile")
    if profile:
        try:
            image = ImageCms.profileToProfile(image, io.BytesIO(profile), ImageCms.createProfile("sRGB"))
        except (ImageCms.PyCMSError, OSError):
            pass  # a damaged profile: the colours may be slightly off
    image.info = {}
    return image


def path_of(url: str | None) -> Path | None:
    """The file behind a /media/ address, if it exists."""
    name = (url or "").removeprefix("/media/")
    path = Path(settings.media_dir) / name
    return path if NAME.fullmatch(name) and path.is_file() else None


@router.get("/media/{name}")
def media(name: str):
    path = path_of(f"/media/{name}")
    if path is None:
        raise HTTPException(status_code=404, detail="Not found")
    headers = {
        "Cache-Control": "public, max-age=31536000, immutable",  # a name is never used twice
        "X-Content-Type-Options": "nosniff",
        "X-Robots-Tag": "noindex",
    }
    return FileResponse(path, media_type=MEDIA_TYPES[path.suffix[1:]], headers=headers)
