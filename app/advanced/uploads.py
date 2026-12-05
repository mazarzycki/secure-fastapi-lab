import io
import uuid
from pathlib import Path

from fastapi import HTTPException, UploadFile, status
from PIL import Image, UnidentifiedImageError

MAX_BYTES = 5 * 1024 * 1024          # 5 MB
MAX_PIXELS = 25_000_000              # e.g. 5000 x 5000; stops "decompression bombs"
CHUNK = 64 * 1024
ALLOWED = {"image/png": "png", "image/jpeg": "jpg", "image/webp": "webp"}
PIL_FORMAT = {"image/png": "PNG", "image/jpeg": "JPEG", "image/webp": "WEBP"}


async def read_limited(upload: UploadFile, max_bytes: int = MAX_BYTES) -> bytes:
    """Read in chunks and stop as soon as the limit is passed."""
    data = bytearray()
    while chunk := await upload.read(CHUNK):
        data += chunk
        if len(data) > max_bytes:
            raise HTTPException(status.HTTP_413_CONTENT_TOO_LARGE, "File too large")
    return bytes(data)


def sniff_type(data: bytes) -> str | None:
    """Decide the type from the file's first bytes ("magic numbers"), not from its name."""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


def reencode_image(data: bytes, mime: str) -> bytes:
    """Decode the pixels and save a brand-new file.

    Drops metadata (EXIF can contain GPS coordinates) and anything an attacker
    hid after or inside the image (polyglot files that are also HTML or scripts).
    """
    try:
        with Image.open(io.BytesIO(data)) as img:
            if img.width * img.height > MAX_PIXELS:          # checked from the header, before decoding
                raise HTTPException(status.HTTP_413_CONTENT_TOO_LARGE, "Image dimensions too large")
            img.load()
            out = io.BytesIO()
            pixels = img.convert("RGB") if mime == "image/jpeg" else img
            pixels.save(out, format=PIL_FORMAT[mime])        # no exif=..., so none is written
            return out.getvalue()
    except (UnidentifiedImageError, OSError):
        raise HTTPException(status.HTTP_415_UNSUPPORTED_MEDIA_TYPE, "Not a valid image") from None


def store(data: bytes, mime: str, base: Path) -> str:
    """Random name chosen by the server; the user's filename is never used as a path."""
    name = f"{uuid.uuid4().hex}.{ALLOWED[mime]}"
    (base / name).write_bytes(data)
    return name


def safe_path(base: Path, name: str) -> Path:
    """Resolve a requested filename and refuse anything outside the upload folder."""
    candidate = (base / name).resolve()
    if not candidate.is_relative_to(base.resolve()) or not candidate.is_file():
        raise HTTPException(status.HTTP_404_NOT_FOUND, "File not found")
    return candidate


async def accept_image(upload: UploadFile, base: Path) -> str:
    data = await read_limited(upload)
    mime = sniff_type(data)
    if mime not in ALLOWED:
        raise HTTPException(status.HTTP_415_UNSUPPORTED_MEDIA_TYPE, "Only PNG, JPEG or WebP images")
    return store(reencode_image(data, mime), mime, base)
