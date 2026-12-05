"""Version-owned report media. Successful bundles are write-once and persistent."""
from management_common.tasks import store as task_store
from management_common.tasks import runtime as task_runtime
from management_common.clock import utc_now
import hashlib
import json
import logging
import shutil
from datetime import timedelta
import uuid
from management_common.directory.retention import RetentionStore
from management_common.portal.paths import path as portal_path

from management_portal.features.home_report.report import digest, reauthorize
from management_portal.features.home_report.media import FILES, MediaStore, render, _SLOTS, bundle_files
from management_portal.features.home_report.quality import quality as normalize_quality

from .store import COLLECTION, ReportStore

KIND = "home_report.media"
_LOG = logging.getLogger(__name__)


def _atomic(path, value):
    temporary = path.with_name(path.name + '.' + uuid.uuid4().hex)
    temporary.write_text(json.dumps(value, ensure_ascii=False), encoding='utf-8')
    temporary.replace(path)


def import_candidate(job, current, actor, *, read=None):
    legacy = MediaStore()
    directory = legacy.directory(actor, job)
    if directory.is_symlink() or directory.parent.is_symlink():
        raise PermissionError('缓存路径无效')
    state = json.loads((directory / 'state.json').read_text(encoding='utf-8'))
    reauthorize(state['report'], actor=actor, read=read)
    if state.get('status') != 'ready':
        raise FileNotFoundError('旧缓存未完成或已被清理，不能恢复')
    def comparable(report):
        import copy
        value = copy.deepcopy(report)
        for key in ('version','checked_at','read_seconds','source_version','author','format','markdown','authoring','origin_key'):
            value.pop(key, None)
        value.setdefault('quality', 'medium')
        for source in value['sources']:
            source.pop('snapshot', None)
        return value
    if comparable(state['report']) != comparable(current):
        raise ValueError('旧缓存来源快照与当前报告不一致，不能混用媒体')
    bundle_files(directory)
    return directory, state


def discover_candidate(current, actor, *, read=None):
    """Inspect only this principal's extant cache; never recover deleted bytes."""
    import re
    root=MediaStore().root / digest(actor)
    if not root.is_dir() or root.is_symlink():
        return None
    candidates=sorted((path for path in root.iterdir() if re.fullmatch(r'[a-f0-9]{64}',path.name)
                       and path.is_dir() and not path.is_symlink()),key=lambda path:path.stat().st_mtime,reverse=True)
    for directory in candidates:
        try:
            return import_candidate(directory.name,current,actor,read=read)
        except Exception:
            # A retired/unreadable cache is not a failure of the newly checked
            # report. Explicit import still surfaces its exact failure.
            _LOG.warning('Skipped unavailable or incompatible legacy report media cache.')
            continue
    return None


def install_import(store, identifier, number, candidate, *, version=None):
    directory, state = candidate
    parent=store.directory(identifier) / str(number)
    stage=parent / ('.import-'+uuid.uuid4().hex)
    stage.mkdir(mode=0o700)
    try:
        hashes = {}
        for name in bundle_files(directory):
            source=directory/name
            if source.is_symlink(): raise PermissionError('旧缓存文件被替换')
            before=hashlib.sha256(source.read_bytes()).hexdigest()
            shutil.copyfile(source,stage/name)
            hashes[name] = hashlib.sha256((stage/name).read_bytes()).hexdigest()
            if hashes[name]!=before: raise ValueError('旧缓存复制期间内容变化')
        state = {k:v for k,v in state.items() if k != 'report'}
        state.update(status='ready', assets=hashes, imported_from={'job_id':state['job_id'], 'report_version':state['version']})
        state.update(version=version or state['version'], quality='medium')
        _atomic(stage / 'state.json', state)
        stage.rename(parent/'media')
    finally:
        if stage.exists(): shutil.rmtree(stage)


class PersistentMedia:
    def __init__(self, store, renderer=render):
        self.store = store
        self.renderer = renderer

    def names(self, quality):
        quality = normalize_quality(quality)
        return ('media', 'media-state.json') if quality == 'medium' else (f'media-{quality}', f'media-{quality}-state.json')

    def status(self, identifier, number, actor, *, quality='medium', include_review=True):
        quality = normalize_quality(quality)
        record, number, snapshot = self.store.get(identifier, actor, number)
        directory = self.store.directory(identifier) / str(number)
        folder, pending_name = self.names(quality)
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
            if quality != 'low':
                from management_portal.features.home_report.review import authoring_status
                return authoring_status(self.store,identifier,number,actor,quality)
            return None
        if state.get('quality', 'medium') != quality:
            raise ValueError('媒体质量与固定产物不一致')
        result = {**state, 'report_id':identifier, 'revision':number, 'quality':quality,
                  'base_url':f'/api/home-report/reports/{identifier}/{number}/media/{quality}/file'}
        if quality == 'high' and result['status'] == 'ready' and include_review:
            from management_portal.features.home_report.review import status
            result['review'] = status(self.store, identifier, number, actor, media=result)
        return result

    def start(self, identifier, number, actor, *, retry=False, quality='medium'):
        quality = normalize_quality(quality)
        _, number, snapshot = self.store.get(identifier, actor, number)
        self.store.require_template(snapshot)
        self.store.authorize(actor, 'UpdateResource', identifier)
        if quality != 'low':
            from management_portal.features.home_report.review import require_authored, submit_authoring
            existing=self.status(identifier,number,actor,quality=quality)
            if existing and existing['status'] in {'ready','cancelled','pending'}:
                return existing
            if not require_authored(self.store,snapshot,actor,quality):
                return submit_authoring(self.store,identifier,number,actor,quality)
            if quality == 'high':
                from management_portal.features.home_report.review import ReviewService, responsible
                ReviewService().ensure_reviewers({'kind': 'report_video',
                    'author': snapshot.get('author'),
                    'responsible_resident_id': responsible(self.store, snapshot, actor)}, actor)
        key = f'{number}/{quality}'
        with self.store.lock(identifier):
            previous = self.status(identifier, number, actor, quality=quality)
            if previous and (previous['status'] != 'failed' or not retry):
                return previous
            task_id = uuid.uuid4().hex
            state = {'status': 'pending', 'version': snapshot['version'], 'quality': quality}
            with self.store.writer(identifier) as writer:
                record = writer.get(COLLECTION, identifier)
                record.setdefault('media_jobs', {})[key] = {**state, 'actor': actor, 'task_id': task_id}
                writer.put(COLLECTION, identifier, record)
                task_store.enqueue(writer.connection, kind=KIND, task_id=task_id,
                    subject=identifier, actor=actor,
                    payload={'report_id': identifier, 'revision': number, 'quality': quality},
                    deadline_at=utc_now() + timedelta(hours=2))
        return {**state, 'report_id': identifier, 'revision': number}

    def finish(self, task_id, payload, status, **details):
        identifier = payload['report_id']
        key = f"{payload['revision']}/{payload['quality']}"
        try:
            with self.store.lock(identifier), self.store.writer(identifier) as writer:
                record = writer.get(COLLECTION, identifier)
                job = record.get('media_jobs', {}).get(key, {})
                if job.get('task_id') == task_id and job['status'] == 'pending':
                    job.update(status=status, **details)
                    writer.put(COLLECTION, identifier, record)
        except FileNotFoundError:
            pass  # Deletion owns the terminal outcome.
        RetentionStore().release_owner(f'home-report-render:{task_id}')

    def run(self, task_id, payload):
        identifier, number, quality = payload['report_id'], payload['revision'], payload['quality']
        key = f'{number}/{quality}'
        try:
            job = self.store.record(identifier).get('media_jobs', {}).get(key, {})
        except FileNotFoundError:
            job = {}
        if job.get('task_id') != task_id or job['status'] != 'pending':
            RetentionStore().release_owner(f'home-report-render:{task_id}')
            return
        actor = job['actor']
        folder = self.store.directory(identifier) / str(number) / self.names(quality)[0]
        try:
            _, _, snapshot = self.store.get(identifier, actor, number)
            self.store.authorize(actor, 'UpdateResource', identifier)
            if snapshot['version'] != job['version']:
                raise ValueError('固定报告已变化')
            if not folder.exists():
                if not _SLOTS.acquire(blocking=False):
                    return 5
                try:
                    self.render_bundle(task_id, identifier, number, quality, actor, snapshot, folder)
                finally:
                    _SLOTS.release()
        except (PermissionError, FileNotFoundError, ValueError, RuntimeError) as exc:
            self.finish(task_id, payload, 'failed', error=f'媒体生成失败（{type(exc).__name__}）')
            return
        if folder.exists() and quality == 'high':
            from .review import submit
            submit(self.store, identifier, number, actor, media=json.loads((folder / 'state.json').read_text()))
        self.finish(task_id, payload, 'ready')

    def render_bundle(self, task_id, identifier, number, quality, actor, snapshot, folder):
        from .review import require_authored
        owner = f'home-report-render:{task_id}'
        stage = portal_path('runtime') / 'tmp' / 'home-report' / uuid.uuid4().hex
        retention = RetentionStore()
        retention.declare(stage, category='runtime_tmp', owner_id=owner)
        try:
            stage.mkdir(parents=True, mode=0o700)
            result = self.renderer({**snapshot, 'media_quality': quality}, stage)
            hashes = {name: hashlib.sha256((stage / name).read_bytes()).hexdigest() for name in bundle_files(stage)}
            _atomic(stage / 'state.json', {**result, 'status': 'ready', 'version': snapshot['version'],
                                            'quality': quality, 'assets': hashes})
            with self.store.lock(identifier), self.store.writer(identifier) as writer:
                record = writer.get(COLLECTION, identifier)
                job = record['media_jobs'][f'{number}/{quality}']
                if job['task_id'] != task_id or job['status'] != 'pending' or folder.exists():
                    return
                self.store.get(identifier, actor, number)
                self.store.authorize(actor, 'UpdateResource', identifier)
                if quality != 'low' and not require_authored(self.store, snapshot, actor, quality):
                    raise ValueError('分镜创作未完成')
                commit = folder.parent / ('.media-' + task_id)
                if commit.exists():
                    shutil.rmtree(commit)
                shutil.copytree(stage, commit)
                commit.rename(folder)
        finally:
            try:
                if stage.exists():
                    shutil.rmtree(stage)
            finally:
                retention.finish(owner)

    def cancel(self, identifier, number, actor, *, quality='medium'):
        quality = normalize_quality(quality)
        _, number, _ = self.store.get(identifier, actor, number)
        self.store.authorize(actor, 'UpdateResource', identifier)
        state=self.status(identifier,number,actor,quality=quality)
        if state and state.get('authoring') and state['status']=='authoring':
            from management_portal.features.home_report.review import AuthoringService
            AuthoringService().cancel(state['authoring']['id'],actor)
            return self.status(identifier,number,actor,quality=quality)
        with self.store.lock(identifier):
            state = self.status(identifier, number, actor, quality=quality)
            if state is None:
                raise FileNotFoundError('尚未生成视频')
            if state['status'] != 'pending':
                return state
            state = {**state, 'status':'cancelled','cancelled_by':actor}
            with self.store.writer(identifier) as writer:
                record = writer.get(COLLECTION, identifier)
                job = record.get('media_jobs', {}).get(f'{number}/{quality}')
                if job:
                    job.update(status='cancelled', cancelled_by=actor)
                    writer.put(COLLECTION, identifier, record)
                else:
                    _atomic(self.store.directory(identifier) / str(number) / self.names(quality)[1], state)
            return state

    def file(self, identifier, number, name, actor, *, quality='medium'):
        quality = normalize_quality(quality)
        state = self.status(identifier, number, actor, quality=quality, include_review=False)
        if name not in FILES or not state or state['status'] != 'ready':
            raise FileNotFoundError('媒体尚未生成')
        path = self.store.directory(identifier) / str(number) / self.names(quality)[0] / name
        if path.is_symlink() or not path.is_file():
            raise FileNotFoundError('媒体资产不存在')
        # The saved digest binds this file to the immutable report revision.
        # Check in bounded chunks: a damaged video is an explicit failure,
        # never an invitation to replace the published bundle by rendering.
        expected = (state.get('assets') or {}).get(name)
        digest = hashlib.sha256()
        with path.open('rb') as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b''):
                digest.update(chunk)
        if digest.hexdigest() != expected:
            raise FileNotFoundError('媒体资产摘要缺失或不符')
        return path, FILES[name]

def run_media(task_id, payload):
    return PersistentMedia(ReportStore()).run(task_id, payload)


def expire_media(task_id, payload, reason):
    PersistentMedia(ReportStore()).finish(task_id, payload, 'failed', error=reason)


def register_tasks():
    from . import home_explanation_media
    task_runtime.register(KIND, run_media, expire_media)
    home_explanation_media.register_tasks()
