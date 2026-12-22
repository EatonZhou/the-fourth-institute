from __future__ import annotations
from management_common.portal.paths import path as portal_path

import os
from pathlib import Path

from management_common.upload.chat_images import (
    CHAT_IMAGE_MAX_BYTES as CHAT_IMAGE_MAX_BYTES, CHAT_IMAGE_MAX_PIXELS, chat_image_root,
    validate_image_upload as validate_image,
)


CHAT_IMAGE_CACHE_ROOT = chat_image_root()
CHAT_ATTACHMENT_CACHE_ROOT = portal_path("uploads") / "resident_chat_attachments"
CHAT_ATTACHMENT_MAX_BYTES = int(
    os.getenv("RESIDENT_CHAT_ATTACHMENT_MAX_BYTES", "209715200")
)
CHAT_IMAGE_ALLOWED_TYPES = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/webp": ".webp",
    "image/gif": ".gif",
}


def image_type(filename: str, content_type: str) -> tuple[str, str]:
    normalized = str(content_type or "").split(";", 1)[0].strip().lower()
    if normalized in CHAT_IMAGE_ALLOWED_TYPES:
        return normalized, CHAT_IMAGE_ALLOWED_TYPES[normalized]
    suffix = Path(str(filename or "")).suffix.lower()
    for allowed_type, allowed_suffix in CHAT_IMAGE_ALLOWED_TYPES.items():
        if suffix == allowed_suffix or (
            suffix == ".jpeg" and allowed_suffix == ".jpg"
        ):
            return allowed_type, allowed_suffix
    raise ValueError("只支持 PNG、JPEG、WebP 或 GIF 图片")


def validate_image_upload(data: bytes) -> tuple[str, str, int, int]:
    return validate_image(data, max_pixels=CHAT_IMAGE_MAX_PIXELS)
