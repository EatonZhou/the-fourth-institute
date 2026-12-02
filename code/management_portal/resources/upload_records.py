"""Instance-local paths and metadata of registered uploads."""
from __future__ import annotations

import json
import os
from pathlib import Path
import stat
from typing import Any

from management_common import secure_paths
from management_common.upload.layout import payload_parent, payload_parts
from management_portal.hatg.contracts import invalid, not_found


def upload_root() -> Path:
    """One upload store for every deployment.

    Dev and Release share their Conversations, and the router may send one
    user's requests to either (a restart sends them to the other), so an
    upload written through one must be readable through the other.  10-12 an
    image uploaded through Release while Dev restarted was 404 on Dev.
    """

    from management_common.portal.paths import path as portal_path

    return portal_path("uploads")


def upload_directory(upload_id: str) -> Path:
    if not upload_id.startswith("upload_") or not upload_id[7:].isalnum():
        raise not_found(f"上传不存在：{upload_id}")
    return upload_root() / upload_id


def read_upload(upload_id: str) -> dict[str, Any]:
    directory = upload_directory(upload_id)
    from management_common.directory.cleanup_store import get_directory_cleanup_store
    if get_directory_cleanup_store().pending_at(directory):
        raise not_found(f"上传已注销：{upload_id}")
    try:
        with secure_paths.open_directory(directory) as descriptor:
            with os.fdopen(secure_paths.open_child(descriptor, "meta.json", os.O_RDONLY | getattr(os, "O_NONBLOCK", 0)), "rb") as stream:
                info = os.fstat(stream.fileno())
                if not stat.S_ISREG(info.st_mode) or info.st_size > 65536:
                    raise invalid("上传元数据无效")
                meta = json.loads(stream.read(65537))
            parts = payload_parts(meta)
            with payload_parent(descriptor, meta) as (parent, name):
                try:
                    info = secure_paths.stat_child(parent, name)
                except FileNotFoundError:
                    pass
                else:
                    if not stat.S_ISREG(info.st_mode):
                        raise invalid("上传文件必须是普通文件")
    except FileNotFoundError:
        raise not_found(f"上传不存在：{upload_id}") from None
    except (ValueError, OSError) as error:
        raise invalid(str(error)) from error
    # The upload belongs to this instance. Legacy absolute paths may point at
    # a retired installation even when its complete upload store was copied.
    path = directory.joinpath(*parts)
    return {**meta, "path": str(path)}
