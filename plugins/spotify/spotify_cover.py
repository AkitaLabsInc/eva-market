"""Playlist cover images for the Spotify tools.

Spotify takes a cover as raw base64-encoded JPEG data in the request body
(``Content-Type: image/jpeg``) and refuses anything over 256 KB. The bytes come
from a ``data:`` URL decoded here, or an http(s) URL cached through the host's
image cache (``services.media.cache``) so its redirect and size checks apply.
They are re-encoded as JPEG so the body fits the limit.
"""

from __future__ import annotations

import base64
import binascii
import io
from pathlib import Path
from urllib.parse import unquote_to_bytes

from hermes_sdk import Services

from .spotify_client import SpotifyError

# Spotify's documented payload ceiling for a playlist cover.
MAX_COVER_BYTES = 256 * 1024

# Quality used for the JPEG re-encode; the image is shrunk rather than the
# quality dropped to nothing when it does not fit.
_JPEG_QUALITY = 85
# Smallest edge the shrink loop gives up at.
_MIN_EDGE = 64


def _flatten(image) -> object:
    """Drop the alpha channel onto white; JPEG has no transparency."""
    from PIL import Image

    rgba = image.convert("RGBA")
    background = Image.new("RGB", rgba.size, (255, 255, 255))
    background.paste(rgba, mask=rgba.split()[-1])
    return background


def _encode_jpeg(image) -> str:
    """Base64-encode *image* as JPEG, without the data-URL prefix."""
    buffer = io.BytesIO()
    image.save(buffer, format="JPEG", quality=_JPEG_QUALITY)
    return base64.b64encode(buffer.getvalue()).decode("ascii")


def encode_cover_jpeg(data: bytes) -> str:
    """Base64-encode *data* as a JPEG body that fits Spotify's size limit.

    The source may be any format the image reader understands; it is re-encoded
    as JPEG because that is the only format the endpoint accepts. An image that
    is still too large is shrunk until it fits.
    """
    try:
        from PIL import Image, ImageOps
    except ImportError as exc:  # pragma: no cover - Pillow is a plugin dependency
        raise SpotifyError("Pillow is required to upload a playlist cover.") from exc

    try:
        with Image.open(io.BytesIO(data)) as original:
            # JPEG re-encoding drops EXIF, so apply the display orientation first.
            try:
                source = ImageOps.exif_transpose(original)
            except (SyntaxError, OSError):  # damaged orientation data in a readable image
                source = original
            image = _flatten(source) if source.mode in ("RGBA", "LA", "P") else source.convert("RGB")
            width, height = image.size
            while True:
                encoded = _encode_jpeg(image)
                if len(encoded.encode("ascii")) <= MAX_COVER_BYTES:
                    return encoded
                if width < _MIN_EDGE and height < _MIN_EDGE:
                    raise SpotifyError(
                        "The image is still over Spotify's 256 KB cover limit after shrinking it.")
                width, height = max(width // 2, _MIN_EDGE), max(height // 2, _MIN_EDGE)
                image = image.resize((width, height))
    except SpotifyError:
        raise
    except Exception as exc:
        raise SpotifyError(f"Could not read the image for the playlist cover: {exc}") from exc


def _decode_data_url(source: str) -> bytes:
    """Decode a ``data:<mime>[;base64],<payload>`` URL into bytes."""
    header, sep, payload = source.partition(",")
    if not sep:
        raise SpotifyError("image_url is not a valid data: URL.")
    if ";base64" in header.lower():
        try:
            return base64.b64decode(payload.strip(), validate=True)
        except (binascii.Error, ValueError) as exc:
            raise SpotifyError("image_url is not valid base64 data.") from exc
    return unquote_to_bytes(payload)


def resolve_cover_image(image_url: str, services: Services) -> str:
    """Resolve *image_url* to a base64-encoded JPEG body for Spotify.

    Only an http(s) URL or a ``data:`` URL is accepted: a local path is rejected
    rather than read from the host's filesystem. An http(s) URL is fetched through
    the host's image cache, so its redirect, address and size checks apply.
    """
    source = (image_url or "").strip()
    if not source:
        raise SpotifyError("image_url is required for action='upload_cover'.")
    lowered = source.lower()
    if lowered.startswith("data:"):
        return encode_cover_jpeg(_decode_data_url(source))
    if lowered.startswith(("http://", "https://")):
        try:
            cached = services.media.cache("image", source)
            data = Path(str(cached)).read_bytes()
        except SpotifyError:
            raise
        except Exception as exc:
            raise SpotifyError(f"Could not read the image for the playlist cover: {exc}") from exc
        return encode_cover_jpeg(data)
    raise SpotifyError(
        "image_url must be an http(s) URL or a data: URL; local file paths are not accepted.")


def cover_content_type() -> str:
    """The content type the cover endpoint expects."""
    return "image/jpeg"
