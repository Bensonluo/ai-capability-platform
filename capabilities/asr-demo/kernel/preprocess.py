"""Image preprocessing: EXIF orientation, long-edge resize, adaptive
contrast for low-quality inputs. No upsampling.
"""
from __future__ import annotations

import base64
import binascii
from io import BytesIO

from PIL import Image, ImageOps, ImageStat

MAX_SIDE = 1600
# Low-quality thresholds (mean brightness / stddev) triggering contrast stretch
LOW_QUALITY_MEAN = 110
LOW_QUALITY_STD = 45


class ImageDecodeError(ValueError):
    """Raised when the payload is not a decodable image."""


def decode_image(image_b64: str) -> Image.Image:
    """base64 -> PIL RGB; strips a data-URL prefix if present."""
    payload = image_b64.strip()
    if "," in payload[:64] and payload[:5].lower() == "data:":
        payload = payload.split(",", 1)[1]
    try:
        raw = base64.b64decode(payload, validate=True)
        img = Image.open(BytesIO(raw))
        img.load()
    except (binascii.Error, ValueError, OSError) as e:
        raise ImageDecodeError(f"invalid image payload: {e}") from e
    return ImageOps.exif_transpose(img).convert("RGB")


def preprocess(img: Image.Image) -> Image.Image:
    """Resize to MAX_SIDE and stretch contrast for low-quality images."""
    w, h = img.size
    if max(w, h) > MAX_SIDE:
        scale = MAX_SIDE / max(w, h)
        img = img.resize((round(w * scale), round(h * scale)))

    stat = ImageStat.Stat(img.convert("L"))
    mean, std = stat.mean[0], stat.stddev[0]
    if mean < LOW_QUALITY_MEAN or std < LOW_QUALITY_STD:
        # Low quality: 2%-cutoff autocontrast on the luma channel
        gray = ImageOps.autocontrast(img.convert("L"), cutoff=2)
        img = gray.convert("RGB")
    return img
