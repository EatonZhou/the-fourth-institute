"""Validated image bytes and conversation-scoped Chat attachments."""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
from io import BytesIO

from PIL import Image, UnidentifiedImageError

from management_common.file.permissions import atomic_write_private_bytes
from management_common.portal.paths import path as portal_path


def chat_image_root():
    return portal_path("uploads") / "resident_chat_images"


CHAT_IMAGE_MAX_BYTES = int(
    os.getenv("RESIDENT_CHAT_IMAGE_MAX_BYTES", "209715200")
)
CHAT_IMAGE_MAX_PIXELS = int(
    os.getenv("RESIDENT_CHAT_IMAGE_MAX_PIXELS", "40000000")
)
CHAT_IMAGE_FORMAT_TYPES = {
    "PNG": ("image/png", ".png"),
    "JPEG": ("image/jpeg", ".jpg"),
    "WEBP": ("image/webp", ".webp"),
    "GIF": ("image/gif", ".gif"),
}


def validate_image_upload(data: bytes, *, max_pixels: int) -> tuple[str, str, int, int]:
    """Decode uploaded bytes and return their canonical image type."""
    try:
        with Image.open(BytesIO(data)) as image:
            detected = CHAT_IMAGE_FORMAT_TYPES.get(str(image.format or "").upper())
            width, height = image.size
            if not detected:
                raise ValueError("只支持 PNG、JPEG、WebP 或 GIF 图片")
            if width <= 0 or height <= 0:
                raise ValueError("图片尺寸无效")
            if width * height > max_pixels:
                raise ValueError(
                    f"图片像素数不能超过 {max_pixels}"
                )
            image.verify()
        with Image.open(BytesIO(data)) as image:
            image.load()
    except (
        Image.DecompressionBombError,
        UnidentifiedImageError,
        OSError,
        SyntaxError,
    ) as exc:
        raise ValueError("上传内容不是有效图片") from exc
    return detected[0], detected[1], width, height


def save_generated_image(resident_id: str, encoded: str, *, created_at: str) -> dict:
    """Store provider bytes without consulting provider paths or accepting a URL."""
    if not re.fullmatch(r"resident_[a-zA-Z0-9_-]+", resident_id):
        raise ValueError("Invalid conversation identity")
    if encoded.startswith("data:image/"):
        header, _, encoded = encoded.partition(",")
        if not header.endswith(";base64"):
            raise ValueError("Expected base64 image data")
    if not encoded or len(encoded) > 4 * ((CHAT_IMAGE_MAX_BYTES + 2) // 3):
        raise ValueError("Invalid image length")
    data = base64.b64decode(encoded, validate=True)
    if len(data) > CHAT_IMAGE_MAX_BYTES:
        raise ValueError("Image too large")
    mime, suffix, width, height = validate_image_upload(data, max_pixels=CHAT_IMAGE_MAX_PIXELS)
    # Replays share one file. Identical bytes in another Conversation must
    # never reuse its ownership metadata.
    digest = hashlib.sha256(data).hexdigest()
    file_id = f"generated/{resident_id}/{digest}{suffix}"
    path = chat_image_root() / file_id
    name = f"generated-{digest[:12]}{suffix}"
    meta = {"file_id": file_id, "resident_id": resident_id, "actor": resident_id,
            "created_at": created_at, "filename": name, "content_type": mime,
            "size": len(data), "width": width, "height": height}
    atomic_write_private_bytes(path, data)
    atomic_write_private_bytes(path.with_suffix(suffix + ".json"), json.dumps(meta).encode())
    return {"type": "image", "generated": True, "file_id": file_id, "name": name,
            "content_type": mime, "width": width, "height": height}
