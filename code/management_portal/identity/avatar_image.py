"""Avatar sprite identities and normalization rules for uploaded images."""
import base64
import io
import warnings
from typing import Any

from PIL import Image, UnidentifiedImageError

SPRITE_RARITIES = (
    "R", "SR", "SR", "SSR", "R", "R", "R", "R", "R",
    "R", "R", "R", "R", "SR", "R", "R", "R", "R",
    "R", "R", "SSR", "SR", "R", "SR", "SR", "R", "R",
    "SR", "R", "SR", "SSR", "R", "R", "SR", "SR", "SSR",
    "SSSR", "SSSR", "SSSR", "SSSR", "SSSR", "SSSR",
)
MAX_IMAGE_BYTES = 2 * 1024 * 1024
MAX_JSON_BYTES = ((MAX_IMAGE_BYTES + 2) // 3) * 4 + 1024


def sprite(index: Any) -> dict[str, Any]:
    if type(index) is not int or not 0 <= index < len(SPRITE_RARITIES):
        raise ValueError("Invalid avatar sprite")
    return {"kind": "sprite", "sprite_index": index, "sprite_rarity": SPRITE_RARITIES[index]}


def normalized_image(encoded: Any) -> bytes:
    """A PNG of at most 256 px, stripped of metadata, from a base64 PNG, JPEG or WebP."""

    if not isinstance(encoded, str) or len(encoded) > ((MAX_IMAGE_BYTES + 2) // 3) * 4:
        raise ValueError("Avatar image exceeds 2 MiB")
    try:
        raw = base64.b64decode(encoded, validate=True)
    except (ValueError, TypeError) as exc:
        raise ValueError("Invalid base64 image") from exc
    if not raw or len(raw) > MAX_IMAGE_BYTES:
        raise ValueError("Avatar image must be at most 2 MiB")
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(raw)) as image:
                if image.format not in {"PNG", "JPEG", "WEBP"}:
                    raise ValueError("Only PNG, JPEG and WebP images are supported")
                if getattr(image, "n_frames", 1) != 1:
                    raise ValueError("Animated avatars are not supported")
                image.verify()
            with Image.open(io.BytesIO(raw)) as image:
                image.load()
                normalized = image.convert("RGBA")
                normalized.thumbnail((256, 256))
                clean = Image.new("RGBA", normalized.size)
                clean.paste(normalized)
                output = io.BytesIO()
                clean.save(output, format="PNG")
                return output.getvalue()
    except (UnidentifiedImageError, OSError, Image.DecompressionBombWarning, Image.DecompressionBombError) as exc:
        raise ValueError("Invalid avatar image") from exc
