"""Read a revision's completed or pending media without starting work."""
import json

from .quality import quality as normalize_quality


def media_names(quality):
    quality = normalize_quality(quality)
    return ('media', 'media-state.json') if quality == 'medium' else (f'media-{quality}', f'media-{quality}-state.json')


def read_media_state(store, identifier, number, actor, quality):
    record, number, _ = store.get(identifier, actor, number)
    directory = store.directory(identifier) / str(number)
    folder, pending_name = media_names(quality)
    complete = directory / folder / 'state.json'
    pending = directory / pending_name
    job = record.get('media_jobs', {}).get(f'{number}/{quality}')
    if complete.exists():
        state = json.loads(complete.read_text())
    elif job:
        state = {key: job[key] for key in ('status', 'version', 'quality', 'error', 'cancelled_by') if key in job}
    else:
        state = json.loads(pending.read_text()) if pending.exists() else None
    if state is None:
        return number, None
    if state.get('quality', 'medium') != quality:
        raise ValueError('媒体质量与固定产物不一致')
    result = {**state, 'report_id':identifier, 'revision':number, 'quality':quality,
              'base_url':f'/api/home-report/reports/{identifier}/{number}/media/{quality}/file'}
    return number, result
