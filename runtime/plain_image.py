"""Opt-in bounded PNG/JPEG helpers for Plain's Python bridge and upload validation."""

import io
import os
from pathlib import Path
import stat
import sys
import tempfile

from PIL import Image, UnidentifiedImageError


MAX_BYTES = 5_000_000
MAX_SIDE = 8192
MAX_PIXELS = 16_000_000


def _dimensions(width, height):
    if not (type(width) is type(height) is int and 1 <= width <= MAX_SIDE
            and 1 <= height <= MAX_SIDE and width * height <= MAX_PIXELS):
        raise ValueError("Image dimensions exceed the allowed bounds.")


def _decode(data):
    if not data or len(data) > MAX_BYTES:
        raise ValueError("Image file size exceeds the allowed bounds.")
    try:
        with Image.open(io.BytesIO(data), formats=("PNG", "JPEG")) as image:
            _dimensions(*image.size)
            if getattr(image, "n_frames", 1) != 1:
                raise ValueError("Only single-frame images are supported.")
            image.verify()
        with Image.open(io.BytesIO(data), formats=("PNG", "JPEG")) as image:
            # Force pixel decoding; checking a header or even verify() alone is insufficient.
            image.load()
            return image.convert("RGBA" if image.format == "PNG" else "RGB")
    except (UnidentifiedImageError, Image.DecompressionBombError, OSError, SyntaxError) as error:
        raise ValueError("The PNG or JPEG could not be decoded.") from error


def valid(data):
    """Return whether a bounded input is a supported, decodable image."""
    try:
        with _decode(data):
            return True
    except (ValueError, EOFError, OverflowError):
        return False


def _read(source):
    fd = os.open(source, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as handle:
        if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
            raise ValueError("The input must be a regular file.")
        return handle.read(MAX_BYTES + 1)


def _save(image, destination):
    destination = Path(destination)
    if destination.suffix.lower() == ".png":
        fmt = "PNG"
    elif destination.suffix.lower() in (".jpg", ".jpeg"):
        fmt = "JPEG"
        if image.mode == "RGBA" and image.getextrema()[3] != (255, 255):
            raise ValueError("Save an image with transparency as PNG.")
    else:
        raise ValueError("Save the image to a .png, .jpg or .jpeg path.")
    # Save into the same directory, publish only a complete encoded result, and
    # replace the directory entry rather than following a destination symlink.
    encoded = image if fmt == "PNG" or image.mode == "RGB" else image.convert("RGB")
    temporary = None
    try:
        encoded.info.clear()
        with tempfile.NamedTemporaryFile(dir=destination.parent, prefix=".plain-image-", delete=False) as handle:
            temporary = handle.name
            encoded.save(handle, format=fmt)
            handle.flush()
            if os.fstat(handle.fileno()).st_size > MAX_BYTES:
                raise ValueError("Encoded image exceeds the allowed file size.")
            os.fsync(handle.fileno())
        os.replace(temporary, destination)
        temporary = None
    finally:
        if temporary is not None:
            try:
                os.unlink(temporary)
            except FileNotFoundError:
                pass
        if encoded is not image:
            encoded.close()
    return str(destination)


def resize(source, destination, max_width, max_height):
    """Fit within the requested box, keeping aspect ratio and avoiding enlargement."""
    _dimensions(max_width, max_height)
    with _decode(_read(source)) as image:
        image.thumbnail((max_width, max_height), Image.Resampling.LANCZOS)
        return _save(image, destination)


def crop(source, destination, left, top, width, height):
    """Save the zero-based bounded pixel rectangle without padding."""
    _dimensions(width, height)
    if type(left) is not int or type(top) is not int or left < 0 or top < 0:
        raise ValueError("Crop offsets must be nonnegative whole numbers.")
    with _decode(_read(source)) as image:
        if left + width > image.width or top + height > image.height:
            raise ValueError("The crop lies outside the image.")
        with image.crop((left, top, left + width, top + height)) as result:
            return _save(result, destination)


if __name__ == "__main__":
    raise SystemExit(0 if valid(sys.stdin.buffer.read(MAX_BYTES + 1)) else 1)
