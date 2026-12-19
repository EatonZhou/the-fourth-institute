"""File responses: media with byte ranges, downloads and resource content streamed from
its provider.
"""
from __future__ import annotations

import mimetypes
import os
from http.server import SimpleHTTPRequestHandler
from pathlib import Path
from urllib.parse import quote

from management_portal.web import http_responses
from management_portal.web.http_media_range import plan_media_response
from management_common.filesystem_paths import logical_path


def _society_service_resolved_path(value: object, label: str) -> Path:
    if not isinstance(value, (str, os.PathLike)):
        raise ValueError(f"SocietyService returned an invalid {label}")
    raw_value = os.fspath(value)
    if not isinstance(raw_value, str) or not raw_value.strip():
        raise ValueError(f"SocietyService returned an empty {label}")
    # Society authorized this exact canonical path. Re-resolving it here
    # would follow a link installed after authorization.
    path = logical_path(raw_value)
    if not path.is_absolute() or ".." in path.parts:
        raise ValueError(f"SocietyService returned an invalid {label}")
    return path


def _serve_linked_file(handler, path: Path, *, download: bool):
    from management_portal.resources.workspace.files import open_linked_file

    if download:
        content_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    else:
        content_type = _media_content_type(path)
        if not content_type:
            return http_responses._send_empty(handler, 415)
    with open_linked_file(path) as stream:
        return serve_open_media(handler, stream, os.fstat(stream.fileno()), content_type,
                                download=download, filename=path.name)


def _serve_media_file(handler: SimpleHTTPRequestHandler, path: Path, content_type: str) -> None:
    return _serve_local_file(handler, path, content_type)


def _serve_local_file(
    handler: SimpleHTTPRequestHandler, path: Path, content_type: str, *, download: bool = False,
) -> None:
    try:
        stream = path.open("rb")
    except OSError:
        return http_responses._send_empty(handler, 404)
    with stream:
        return serve_open_media(handler, stream, os.fstat(stream.fileno()), content_type,
                                download=download, filename=path.name)


def serve_open_media(handler, stream, stat, content_type, *, download=False, filename=""):
    response = plan_media_response(
        handler, size=stat.st_size, mtime_ns=stat.st_mtime_ns, download=download,
    )
    response.send_headers(
        handler, content_type,
        content_disposition=_download_content_disposition(filename) if download else "",
    )
    if response.status not in {200, 206} or not http_responses._response_body_allowed(handler):
        return
    try:
        stream.seek(response.start)
        remaining = response.length
        while remaining > 0:
            chunk = stream.read(min(1024 * 256, remaining))
            if not chunk:
                break
            handler.wfile.write(chunk)
            remaining -= len(chunk)
    except (BrokenPipeError, ConnectionResetError):
        return


def _serve_authorized_resource_file(
    handler: SimpleHTTPRequestHandler,
    *,
    resource_service: object,
    address: str,
    actor: str,
    resolved: dict[str, object],
    content_type: str,
    download: bool,
) -> None:
    response, headers, chunks = authorized_resource_response(
        handler, resource_service=resource_service, address=address, actor=actor,
        resolved=resolved, content_type=content_type, download=download,
    )
    handler.send_response(response.status)
    for name, value in headers.items():
        handler.send_header(name, value)
    handler.end_headers()
    if not http_responses._response_body_allowed(handler):
        return
    try:
        for chunk in chunks:
            handler.wfile.write(chunk)
    except (BrokenPipeError, ConnectionResetError):
        return


def authorized_resource_response(
    handler, *, resource_service, address, actor, resolved, content_type, download=False,
):
    """Prepare headers and a bounded, authorized byte stream for either HTTP transport.

    The first range is read before headers are sent so permission and missing-file
    errors retain their status. Subsequent ranges recheck the same file metadata.
    """
    size = resolved.get("content_size")
    mtime_ns = resolved.get("content_mtime_ns")
    if type(size) is not int or size < 0 or type(mtime_ns) is not int or mtime_ns < 0:
        raise ValueError("resource provider did not return stable content metadata")
    response = plan_media_response(handler, size=size, mtime_ns=mtime_ns, download=download)
    # Files written by Residents never run in the Portal origin: only
    # browser-safe media display inline, everything else downloads.
    safe_headers = {"X-Content-Type-Options": "nosniff", "Content-Security-Policy": "sandbox"}
    inline = content_type == "application/pdf" or content_type.startswith(("image/", "audio/", "video/"))
    headers = response.header_values(
        content_type,
        content_disposition=_download_content_disposition(resolved.get("filename")) if download or not inline else "",
        extra_headers=safe_headers,
    )
    if response.status in {304, 416} or not http_responses._response_body_allowed(handler):
        return response, headers, iter(())
    chunk_size = 1024 * 1024

    def read_chunk(chunk_start: int, chunk_end: int) -> bytes:
        data, _provider_type, current = resource_service.read_content_range(
            address,
            actor=actor,
            start=chunk_start,
            end=chunk_end,
        )
        current = current if isinstance(current, dict) else {}
        if (
            current.get("content_size") != size
            or current.get("content_mtime_ns") != mtime_ns
        ):
            raise RuntimeError("resource changed while its content was being read")
        expected = chunk_end - chunk_start + 1
        if len(data) != expected:
            raise RuntimeError("resource provider returned an incomplete content range")
        return data

    first_end = min(response.end, response.start + chunk_size - 1)
    first_chunk = read_chunk(response.start, first_end) if response.length else b""
    def chunks():
        if first_chunk:
            yield first_chunk
        offset = first_end + 1
        while offset <= response.end:
            chunk_end = min(response.end, offset + chunk_size - 1)
            yield read_chunk(offset, chunk_end)
            offset = chunk_end + 1
    return response, headers, chunks()


def _download_content_disposition(filename: object) -> str:
    filename = str(filename or "download").replace("\\", "/").rsplit("/", 1)[-1]
    filename = "".join(
        "_" if ord(char) < 32 or ord(char) == 127 else char
        for char in filename
    ) or "download"
    ascii_filename = "".join(
        char
        if char.isascii() and (char.isalnum() or char in {".", "_", "-"})
        else "_"
        for char in filename
    ) or "download"
    return (
        f"attachment; filename=\"{ascii_filename}\"; "
        f"filename*=UTF-8''{quote(filename, safe='')}"
    )


def _serve_download_file(handler: SimpleHTTPRequestHandler, path: Path) -> None:
    content_type = mimetypes.guess_type(str(path))[0] or "application/octet-stream"
    return _serve_local_file(handler, path, content_type, download=True)


def _media_content_type(path: Path) -> str:
    content_type = mimetypes.guess_type(str(path))[0] or ""
    if content_type == "application/pdf" or content_type.startswith(("audio/", "image/", "video/")):
        return content_type
    return ""
