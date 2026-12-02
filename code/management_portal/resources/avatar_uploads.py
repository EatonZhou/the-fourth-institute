"""Resource-owned upload handoff to the avatar store."""
from __future__ import annotations

import base64
from pathlib import Path
from typing import Any

from management_portal.identity.avatar_store import UPLOAD_PURPOSE


def change_avatar(store, subject: str, value: Any, caller: str) -> dict[str, Any] | None:
    """Apply an ISA ``avatar`` change and return the saved avatar.

    ``value`` is ``{"sprite_index": n}``, ``{"upload_id": id}`` of a finished
    ``purpose=avatar`` upload by ``caller`` (a bare upload ID also works), or
    null, which removes the saved avatar.
    """

    if value is None:
        store.delete(subject)
        return None
    if isinstance(value, str):
        value = {"upload_id": value}
    if not isinstance(value, dict) or len(value) != 1 or not {"sprite_index", "upload_id"} & set(value):
        raise ValueError("avatar 只能是 {sprite_index}、{upload_id} 或 null")
    if "sprite_index" in value:
        return store.update(subject, {"kind": "sprite", "sprite_index": value["sprite_index"]})
    from management_common.actor_identity import same_actor
    from management_portal import permission_system
    from .upload_records import upload_directory, read_upload

    upload = read_upload(str(value["upload_id"]))
    if upload.get("purpose") != UPLOAD_PURPOSE:
        raise ValueError(f"头像需要 purpose={UPLOAD_PURPOSE} 的图片上传")
    # Where uploads stay their creator's, an avatar may only publish the caller's own.
    if permission_system.owners_only() and not same_actor(upload.get("created_by"), caller):
        raise ValueError("头像只能使用自己上传的图片")
    if not upload.get("ready"):
        raise ValueError("头像上传尚未完成")
    data = Path(str(upload["path"])).read_bytes()
    return store.update(subject, {"kind": "upload", "data_base64": base64.b64encode(data).decode("ascii")},
                        upload_directory=upload_directory(str(value['upload_id'])))
