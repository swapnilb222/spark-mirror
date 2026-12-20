"""Uploaded images: check what they really are, then re-encode them.

A browser's file name and Content-Type say nothing a server can trust, so we look at the bytes.
Re-encoding to a fresh JPEG is the main defence: it drops EXIF (including GPS coordinates), ICC
profiles and anything hidden after the image data, and it caps the size we store and serve.
"""

import io

from PIL import Image, ImageOps, UnidentifiedImageError

MAX_UPLOAD_BYTES = 5 * 1024 * 1024     # per file, before re-encoding
MAX_PIXELS = 40_000_000                # refuse "decompression bombs": small file, huge picture
MAX_SIDE = 1600                        # longest side we keep
JPEG_QUALITY = 85


class ImageRejected(ValueError):
    """The upload is not a usable JPEG, PNG or WebP image."""


def sniff_format(data: bytes) -> str | None:
    """JPEG, PNG or WEBP by magic bytes (never by file name or Content-Type), else None."""
    if data.startswith(b"\xff\xd8\xff"):
        return "JPEG"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "PNG"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "WEBP"
    return None


def clean_jpeg(data: bytes) -> bytes:
    """Decode an upload and return a new metadata-free JPEG, at most MAX_SIDE px on a side.

    Raises ImageRejected for anything that isn't a real, reasonably sized image.
    """
    claimed = sniff_format(data)
    if claimed is None:
        raise ImageRejected("Please upload a JPEG, PNG or WebP photo.")
    try:
        image = Image.open(io.BytesIO(data))
        if image.format != claimed:
            raise ImageRejected("Please upload a JPEG, PNG or WebP photo.")
        if image.width * image.height > MAX_PIXELS:
            raise ImageRejected("That picture is too large.")
        image.load()                                     # fully decode: catches truncated files
        image = ImageOps.exif_transpose(image)           # honour phone rotation, then drop EXIF
        if image.mode != "RGB":                          # flatten transparency onto white
            rgba = image.convert("RGBA")
            flat = Image.new("RGB", rgba.size, "white")
            flat.paste(rgba, mask=rgba.getchannel("A"))
            image = flat
        image.thumbnail((MAX_SIDE, MAX_SIDE))
        out = io.BytesIO()
        image.save(out, "JPEG", quality=JPEG_QUALITY, optimize=True)   # no exif= argument: stripped
        return out.getvalue()
    except ImageRejected:
        raise
    except (UnidentifiedImageError, Image.DecompressionBombError, OSError, SyntaxError,
            ValueError):
        raise ImageRejected("We couldn't read that image.") from None
