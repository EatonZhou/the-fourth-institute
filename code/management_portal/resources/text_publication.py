"""Stage UTF-8 resource edits before the shared content-change publication."""
import os
from pathlib import Path
import secrets

from management_common.filesystem_paths import filesystem_path


def write_text_atomic(path: Path, text: str, *, exclusive=False) -> None:
    mode = None if exclusive else filesystem_path(path).stat().st_mode & 0o7777
    temporary = path.with_name(
        f".{path.name}.{os.getpid()}.{secrets.token_hex(4)}.tmp"
    )
    try:
        from management_common.file.permissions import prepare_atomic_permissions
        with filesystem_path(temporary).open("x", encoding="utf-8") as stream:
            if mode is not None:
                prepare_atomic_permissions(temporary, path, mode)
            stream.write(text)
        from .content_changes import publish_staged_file
        publish_staged_file(temporary, path, exclusive=exclusive)
    finally:
        try:
            filesystem_path(temporary).unlink()
        except FileNotFoundError:
            pass
