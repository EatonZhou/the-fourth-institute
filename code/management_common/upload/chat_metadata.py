"""Read and classify a chat upload without scheduling any cleanup."""
from datetime import datetime, timezone
import json
import os
import stat

from ..secure_paths import open_child, open_directory


CHAT_PURPOSE = 'conversation_attachment'


def chat_metadata(directory):
    try:
        with open_directory(directory) as parent:
            fd = open_child(parent, 'meta.json', os.O_RDONLY | getattr(os, 'O_NONBLOCK', 0))
            with os.fdopen(fd, 'rb') as stream:
                info = os.fstat(fd)
                if not stat.S_ISREG(info.st_mode) or info.st_size > 65536:
                    raise ValueError('Invalid upload metadata')
                meta = json.loads(stream.read(65537))
    except FileNotFoundError:
        return None
    if not isinstance(meta, dict):
        raise ValueError('Invalid upload metadata')
    if meta.get('purpose') != CHAT_PURPOSE:
        return None
    if meta.get('upload_id') != directory.name:
        raise ValueError('Upload handle differs from metadata')
    # Early flat-layout records sometimes lack created_at. The metadata write
    # is the earliest observable upload event still available for them.
    if not meta.get('created_at'):
        meta['created_at'] = datetime.fromtimestamp(info.st_mtime, timezone.utc).isoformat()
    return meta


def legacy_chat_registration(row):
    """Old rows can be selected by Resident deletion before the first hourly pass."""
    from ..directory.paths import cleanup_path
    from ..portal.paths import path
    if row['category'] not in ('object_data', 'unused_upload'):
        return False
    directory = cleanup_path(row['location'])
    return (directory.name.startswith('upload_') and directory.parent == path('uploads')
            and chat_metadata(directory) is not None)
