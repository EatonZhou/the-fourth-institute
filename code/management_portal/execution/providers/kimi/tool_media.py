"""Convert Kimi tool pictures before both event observation and history capture."""
from __future__ import annotations

import base64
import logging
from http.client import HTTPException
from urllib.parse import quote

from management_common.loopback_http import urlopen
from ...native.tool_events import native_tool_image_url


def _session_image(base_url: str, session: str, file_id: str) -> str:
    from management_common.upload.chat_images import (
        CHAT_IMAGE_MAX_BYTES, CHAT_IMAGE_MAX_PIXELS, validate_image_upload,
    )

    if not base_url or not session or not isinstance(file_id, str) or file_id in {"", ".", ".."}:
        raise ValueError("Missing Kimi session media reference")
    path = f"sessions/{quote(session, safe='')}/media/{quote(file_id, safe='')}"
    with urlopen(f"{base_url}/{path}", timeout=5, follow_redirects=False) as response:
        declared = response.headers.get_content_type()
        if not declared.startswith("image/"):
            raise ValueError("Expected a Kimi image")
        data = response.read(CHAT_IMAGE_MAX_BYTES + 1)
    if len(data) > CHAT_IMAGE_MAX_BYTES:
        raise ValueError("Kimi image exceeds the transport limit")
    mime, *_ = validate_image_upload(data, max_pixels=CHAT_IMAGE_MAX_PIXELS)
    if mime != declared:
        raise ValueError("Kimi image type mismatch")
    return f"data:{mime};base64,{base64.b64encode(data).decode('ascii')}"


def _image(part, base_url, session):
    source = part.get("source")
    if isinstance(source, dict) and "kind" in source:
        if source["kind"] == "session_media":
            return _session_image(base_url, session, source.get("file_id"))
        if source["kind"] == "inline":
            part = {"data": source.get("data"), "mimeType": source.get("mimeType")}
        else:
            part = {"source": {**source, "type": source["kind"]}}
    # The original live protocol carries the daemon reference in imageUrl.
    url = part.get("imageUrl") or part.get("image_url") or part.get("url")
    if isinstance(source, dict) and source.get("kind") == "url":
        url = source.get("url")
    if isinstance(url, dict):
        url = url.get("url")
    if isinstance(url, str):
        if url.startswith("kimi-file://"):
            return _session_image(base_url, session, url.removeprefix("kimi-file://").partition("?")[0])
        return native_tool_image_url({"imageUrl": url})
    return native_tool_image_url(part)


def tool_output(output, *, base_url, session):
    """Kimi already has the tool result. A missing preview must not abort its turn."""
    if not isinstance(output, list):
        return output
    parts = []
    for part in output:
        if not isinstance(part, dict) or part.get("type") not in ("image", "image_url"):
            parts.append(part)
            continue
        try:
            url = _image(part, base_url, session)
        except (OSError, HTTPException, ValueError) as exc:
            logging.getLogger(__name__).warning("Kimi tool image unavailable (%s)", type(exc).__name__)
            parts.append({"type": "text", "text": "[Kimi 工具图片无法读取]"})
        else:
            parts.append({"type": "input_image", "image_url": url})
    return parts
