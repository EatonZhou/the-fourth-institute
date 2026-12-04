"""Offline inventory of pre-queue renders, after stopping all old Web writers."""
import json
import re

from .media import MediaStore
from .persistent_media import PersistentMedia, _atomic
from .store import COLLECTION, ReportStore, revision_number

INTERRUPTED = '旧版生成已中断，请由当前有权限的请求者重试。'


def _pending(path, apply):
    if not path.is_file() or path.is_symlink():
        return False
    state = json.loads(path.read_text())
    if state.get('status') != 'pending':
        return False
    if apply:
        _atomic(path, {**state, 'status': 'failed', 'error': INTERRUPTED})
    return True


def report_media(*, apply=False, store=None, cache=None):
    """Inspect fixed reports and retired caches. Old files have no trusted submitter."""
    store = store or ReportStore()
    media = PersistentMedia(store)
    inventory = []
    for identifier, record in store.registry.documents(COLLECTION).items():
        if record.get('deleted_at'):
            continue
        for revision in record['revisions']:
            directory = store.directory(identifier) / str(revision_number(revision))
            if directory.is_symlink():
                raise ValueError('汇报修订目录不能为符号链接')
            for quality in ('low', 'medium', 'high'):
                if f'{revision}/{quality}' in record.get('media_jobs', {}):
                    continue
                folder, filename = media.names(quality)
                if not (directory / folder / 'state.json').exists() and _pending(directory / filename, apply):
                    inventory.append(f'{identifier}/{revision}/{quality}')
    root = (cache or MediaStore()).root
    if root.is_symlink():
        raise ValueError('缓存目录不能为符号链接')
    for path in root.glob('*/*/state.json'):
        principal, job = path.relative_to(root).parts[:2]
        if (re.fullmatch('[0-9a-f]{64}', principal) and re.fullmatch('[0-9a-f]{64}', job)
                and not path.parent.is_symlink() and not path.parent.parent.is_symlink() and _pending(path, apply)):
            inventory.append(f'cache/{principal}/{job}')
    return inventory


def explanation_media(media, *, address, sha256, quality, actor, apply=False):
    """Inspect one inventoried Workspace package using the operator's own access."""
    from .home_explanation_media import JOBS, job_key
    from management_portal.resources.registry_store import get_registry_store
    ctx = media.context(address, sha256, actor, quality)
    if get_registry_store().get(JOBS, job_key(ctx)):
        return False
    state = media._file_state(ctx, actor)
    if not state or state['status'] != 'generating':
        return False
    if apply:
        media._save(ctx, actor, {**state, 'status': 'failed', 'error': INTERRUPTED})
    return True
