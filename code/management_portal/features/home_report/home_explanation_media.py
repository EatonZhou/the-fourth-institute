"""Workspace-owned, hash-pinned explanation media; explicit generation only.

Successful bundles are not cache entries. They live below the manifest's package
directory, and are removed by the same explicit Workspace/file deletion policy.
Temporary render files are private and removed on completion/failure. All writes
use the Workspace file authorization and no-follow directory primitives.
"""
from __future__ import annotations
from management_common.tasks import store as task_store
from management_common.tasks import runtime as task_runtime
from management_common.clock import utc_now

from management_common.canonical_json import canonical_json_digest
from contextlib import contextmanager
from collections import OrderedDict
from management_common.file.lock import lock_descriptor, try_lock_descriptor
from datetime import timedelta
import hashlib
import json
import logging
import os
from pathlib import Path
import re
import stat
import tempfile
import threading
import time
from urllib.parse import urlencode
import uuid

from management_common import secure_paths
from management_common.portal.paths import path as portal_path
from management_portal.features.home_report.home_explanation_plan import validate
from management_portal.features.home_report.home_explanation_render import render
from management_portal.features.home_report import home_explanation_review as review
from management_portal.features.home_report.home_explanation_quality import quality as normalize_quality, policy, prepare_plan
from management_portal.web.views.quality_review_transfer import selection

from management_common.tasks import store as tasks

TASK_KIND = 'home_report.explanation_media'


def job_key(ctx):
    return canonical_json_digest([ctx['root_id'], *ctx['output']])


def current_job(key, workspace, connection=None):
    """The newest admission for this output, under the original Workspace subject."""
    if connection is None:
        with tasks.database().read() as connection:
            return current_job(key, workspace, connection)
    job = connection.execute("""
        SELECT task_id,actor,payload,created_at,ended_at,cancel_requested_at,progress FROM tasks
        WHERE subject=%s AND kind=%s AND payload->>'key'=%s
        ORDER BY created_at DESC,task_id DESC LIMIT 1""", (workspace, TASK_KIND, key)).fetchone()
    if (not job or job['cancel_requested_at'] or job['progress'].get('saved')
            or job['ended_at'] and not job['progress']):
        return None
    state = {'status': 'generating', 'job_id': job['task_id'], 'generation_actor': job['actor'],
             'updated_at': job['created_at'].timestamp(), 'previous_review_id': job['payload'].get('previous_review_id'),
             'authoring_proof': job['payload'].get('authoring_proof')}
    progress = job['progress']
    if 'ready_digest' in progress:
        state.update(status='ready', ready_digest=progress['ready_digest'])
        if progress.get('error'):
            state['review_error'] = progress['error']
    elif progress.get('error') or job['ended_at']:
        state.update(status='failed', error=progress.get('error') or '生成任务已结束，请重试。',
                     updated_at=progress.get('failed_at') or job['ended_at'].timestamp())
    return state


def fail_job(task_id, payload, reason):
    attempt = tasks.current_attempt()
    if not attempt or attempt['task_id'] != task_id or attempt['kind'] != TASK_KIND:
        return
    with tasks.database().transaction() as connection:
        state = current_job(payload['key'], attempt['subject'], connection)
        if not state or state['job_id'] != task_id:
            return
        if state['status'] == 'generating':
            progress = {'error': reason, 'failed_at': time.time()}
        elif 'ready_digest' in state and not state.get('review_error'):
            progress = {'ready_digest': state['ready_digest'], 'error': reason}
        else:
            return
        tasks.update_progress(connection, attempt, progress, force=True)


def run_job(task_id, payload):
    return Media().run(task_id, payload)


def register_tasks():
    task_runtime.register(TASK_KIND, run_job, fail_job)


MAX_BUNDLE = 128 * 1024 * 1024
FILES = {'video.mp4': 'video/mp4', 'captions.vtt': 'text/vtt; charset=utf-8',
         'transcript.txt': 'text/plain; charset=utf-8', 'poster.png': 'image/png'}
_VERIFIED = OrderedDict()
_VERIFIED_LOCK = threading.Lock()
_LOG = logging.getLogger(__name__)


def verify_stream(stream, info, digest):
    # Range/seek requests reauthorize each time, but do not repeatedly hash a
    # large unchanged video. Any replacement or in-place edit invalidates this
    # small inode fingerprint cache; it never caches an authorization decision.
    key = (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns, digest)
    with _VERIFIED_LOCK:
        if key in _VERIFIED:
            _VERIFIED.move_to_end(key)
            return
    if hashlib.file_digest(stream, 'sha256').hexdigest() != digest:
        raise ValueError('媒体文件已变化')
    stream.seek(0)
    with _VERIFIED_LOCK:
        _VERIFIED[key] = True
        while len(_VERIFIED) > 64:
            _VERIFIED.popitem(last=False)


def pointer(ref):
    if not isinstance(ref, dict):
        raise ValueError('内容引用需要地址与SHA256')
    address, digest = ref.get('address'), ref.get('sha256')
    if not isinstance(address, str) or not re.fullmatch(r'workspace_[0-9a-f]{12}/file/.+', address) or not isinstance(digest, str) or not re.fullmatch('[0-9a-f]{64}', digest):
        raise ValueError('需要正式Workspace文件地址与完整SHA256')
    root_id, relative = address.split('/file/', 1)
    parts = secure_paths.relative_parts(relative)
    from management_portal.resources.providers.folder_files import hidden
    if hidden(parts):
        raise ValueError('不能引用隐藏或敏感文件')
    return root_id, parts


class Media:
    def __init__(self, service=None, renderer=render):
        if service is None:
            from management_portal.resources import get_resource_service
            service = get_resource_service()
        self.service, self.renderer = service, renderer

    def read(self, ref, actor, limit=512*1024):
        pointer(ref)
        data, _mime, _resolved = self.service.read_content(ref['address'], actor=actor, max_bytes=limit+1)
        if len(data) > limit or hashlib.sha256(data).hexdigest() != ref['sha256']:
            raise ValueError('内容已变化或超过大小限制，请重新生成解释页引用')
        return data

    def context(self, address, sha256, actor, quality='medium'):
        quality = normalize_quality(quality)
        ref = {'address': address, 'sha256': sha256}
        root_id, parts = pointer(ref)
        manifest = json.loads(self.read(ref, actor))
        if not isinstance(manifest, dict):
            raise ValueError('不支持的解释页')
        plan_ref = manifest.get('video_plan')
        # Generated bytes inherit the package Workspace ACL. Therefore the
        # renderer's input bytes must already belong to this exact package,
        # rather than copying a more-private external Workspace into it.
        if plan_ref:
            plan_root, plan_parts = pointer(plan_ref)
            if plan_root != root_id or plan_parts[:-1] != parts[:-1]:
                raise ValueError('视频生成计划须与解释页位于同一Workspace内容包目录')
        plan = validate(json.loads(self.read(plan_ref, actor))) if plan_ref else None
        # Authorize every contributing source on every request, including ready
        # media reads; ownership/created_by is never a substitute for permission.
        refs = [manifest.get('interaction'), manifest.get('supplement')]
        if plan and plan.get('audio'):
            audio_root, audio_parts = pointer(plan['audio'])
            if audio_root != root_id or audio_parts[:-1] != parts[:-1]:
                raise ValueError('视频音轨须与解释页位于同一Workspace内容包目录')
            refs.append(plan['audio'])
        sources = manifest.get('sources', [])
        if not isinstance(sources, list) or len(sources) > 32:
            raise ValueError('解释页来源列表超过限制')
        for source in sources:
            if isinstance(source, dict) and source.get('address'):
                self.service.resolve(source['address'], actor=actor)
        for item in refs:
            if item:
                pointer(item)
                self.service.resolve(item['address'], actor=actor)
        record = self.service.get(root_id, actor=actor)
        from management_portal.resources.providers.workspace import _root
        root = _root(record)
        output = (*parts[:-1], 'explanation-media', sha256 if quality == 'medium' else sha256 + '-' + quality)
        return {'ref': ref, 'root_id': root_id, 'root': root, 'output': output, 'plan': plan, 'manifest': manifest, 'quality': quality,
                'owner_id': record.get('attributes', {}).get('directory', {}).get('owner_id', '')}

    def review_assets(self, ctx, generated=()):
        """Select declared fixed dependencies, never discover private siblings.

        The review owner reads and freezes these refs as the submitting actor.
        Generic provenance links (sources) are not an implicit sharing request.
        """
        manifest = ctx['manifest']
        extra = manifest.get('review_assets', [])
        if not isinstance(extra, list) or len(extra) > 32:
            raise ValueError('review_assets须为最多32个明确选定的固定文件')
        refs = [ctx['ref']]
        refs.extend(manifest[key] for key in ('interaction', 'supplement', 'video_plan', 'video') if manifest.get(key))
        video = manifest.get('video')
        if isinstance(video, dict):
            refs.extend(video[key] for key in ('captions', 'transcript') if video.get(key))
        if ctx['plan'] and ctx['plan'].get('audio'):
            refs.append(ctx['plan']['audio'])
        refs.extend(extra)
        refs.extend(generated)
        fixed = {}
        for ref in refs:
            pointer(ref)
            item = {'address': ref['address'], 'sha256': ref['sha256']}
            previous = fixed.get(item['address'])
            if previous is not None and previous != item:
                raise ValueError('同一审查文件不能声明不同摘要')
            fixed[item['address']] = item
        # Enforce the shared member-name and aggregate count contract before
        # handing the exact selection to the immutable transfer owner.
        return [{key: item[key] for key in ('address', 'sha256')}
                for item in selection(list(fixed.values()))]

    def page_review_subject(self, address, sha256, actor, task='', *, creating=False):
        context = self.context(address, sha256, actor)
        if creating:
            self.writable(context, actor)
        manifest = context['manifest']
        if manifest.get('quality') != 'high':
            raise ValueError('仅high解释页需要独立审核')
        return {
            'kind': 'explanation', 'ref': address, 'version': sha256, 'digest': sha256,
            'quality': 'high', 'author': actor, 'assets': self.review_assets(context),
            'task': task or manifest.get('summary', ''),
        }

    def page_review(self, address, sha256, actor):
        subject = self.page_review_subject(address, sha256, actor)
        return review.ReviewService(resources=self.service).package_projection(
            subject['ref'], subject['version'], actor)

    def submit_page_review(self, address, sha256, actor, *, task='', reviewer='', previous_review_id=None):
        subject = self.page_review_subject(address, sha256, actor, task, creating=True)
        subject['previous_review_id'] = previous_review_id
        owner = review.ReviewService(resources=self.service)
        binding = owner.package_binding(address, sha256, actor)
        if binding and binding['author'] != actor:
            raise PermissionError('该固定包已关联正式作者；合法读者可读质量状态，不能冒充作者重新送审')
        return owner.submit(subject, actor, reviewer)

    def writable(self, ctx, actor):
        from management_portal.society_service.lineage.access_policy import workspace_reaches
        # Re-read authoritative Workspace record before each commit. A missing
        # or offline registered root must fail, never be created or relocated.
        from management_portal.resources.providers.workspace import _root
        if _root(self.service.get(ctx['root_id'], actor=actor)) != ctx['root']:
            raise PermissionError('Workspace位置已变化')
        if not workspace_reaches(actor, ctx['root_id'], write=True, path=str(ctx['root'].joinpath(*ctx['output']))):
            raise PermissionError('生成讲解视频需要此Workspace的文件写权限')

    def _state(self, ctx, actor):
        saved = self._file_state(ctx, actor)
        job = current_job(job_key(ctx), ctx['root_id'])
        if not job or 'ready_digest' not in job:
            return job or saved
        if not saved:
            raise ValueError('固定媒体状态与任务提交版本不符')
        if canonical_json_digest(saved) != job['ready_digest']:
            pending = {**saved, 'review': {'status': 'pending', 'requested_by': job['generation_actor']}}
            if job.get('review_error') and canonical_json_digest(pending) == job['ready_digest']:
                return saved  # An explicit review retry updated only its receipt.
            raise ValueError('固定媒体状态与任务提交版本不符')
        if job.get('review_error'):
            return {**saved, 'review': {**saved['review'], 'status': 'submission_failed',
                                       'error': job['review_error']}}
        return saved

    def _file_state(self, ctx, actor):
        address = ctx['root_id'] + '/file/' + '/'.join((*ctx['output'], 'state.json'))
        try:
            data, _, _ = self.service.read_content(address, actor=actor, max_bytes=65537)
        except FileNotFoundError:
            return None
        if len(data) > 65536:
            raise ValueError('媒体状态无效')
        state = json.loads(data)
        if state.get('manifest_sha256') != ctx['ref']['sha256'] or state.get('quality', 'medium') != ctx['quality']:
            raise ValueError('媒体状态与内容版本不符')
        return state

    def response(self, ctx, state, actor=None):
        if state is None:
            return None
        result = {key: state[key] for key in ('status', 'job_id', 'chapters', 'duration', 'voice_note', 'error') if key in state}
        result.update(quality=ctx['quality'], policy=policy(ctx['quality']))
        if state.get('authoring'):
            result['authoring'] = state['authoring']
            if actor and result['authoring'].get('id'):
                result['authoring'] = review.AuthoringService(resources=self.service).read(result['authoring']['id'], actor) or result['authoring']
            result['quality_met'] = False
            task = result['authoring']
            if actor and state.get('status') == 'awaiting_authoring' and task.get('status') == 'submitted' and task.get('result'):
                subject = task['subject']
                if (subject['ref'], subject['digest'], subject['quality']) != (ctx['ref']['address'], ctx['ref']['sha256'], ctx['quality']):
                    raise ValueError('创作结果与原固定请求不匹配')
                target = task['result']
                destination = self.context(target['address'], target['sha256'], actor, ctx['quality'])
                completed = self._state(destination, actor)
                proof = (completed or {}).get('authoring_proof') or {}
                if (proof.get('id'), proof.get('source_digest'), proof.get('resident_id'), proof.get('quality'), proof.get('plan_digest')) != (
                        task['id'], ctx['ref']['sha256'], subject['responsible_resident_id'], ctx['quality'], self.plan_digest(destination['plan'])):
                    raise ValueError('创作结果缺少匹配的固定分镜证明')
                # Project the explicitly linked result, never replace the source
                # package or infer a successor from a title/directory search.
                linked = self.response(destination, completed, actor)
                return {**linked, 'result_target': destination['ref']}
        if result.get('status') == 'ready':
            base = '/api/home-explanation/media/file?' + urlencode({**ctx['ref'], 'quality': ctx['quality']})
            result.update(video_url=base+'&file=video.mp4', captions_url=base+'&file=captions.vtt',
                          transcript_url=base+'&file=transcript.txt')
            cached_review = state.get('review') or {}
            result['review'] = None
            if cached_review.get('id') and actor:
                result['review'] = review.ReviewService(resources=self.service).artifact_projection(
                    cached_review['id'], actor, ctx['ref']['address'], ctx['ref']['sha256'])
            if result['review'] is None:
                # Media caches never confer review access or prove a verdict.
                # Missing canonical records must not expose their private copy.
                result['review'] = {
                    'status': 'not_required' if ctx['quality'] != 'high' else 'unavailable' if cached_review else 'not_requested',
                    'capabilities': dict.fromkeys(('can_cancel', 'can_resume', 'can_retry', 'can_read_evidence'), False)}
                if cached_review and ctx['quality'] == 'high':
                    result['review']['error'] = '审查记录不可确认；不能依据媒体缓存判定质量通过。'
            result['quality_met'] = ctx['quality'] != 'high' or result['review'].get('status') == 'passed'
        return result

    def status(self, address, sha256, actor, quality='medium'):
        ctx = self.context(address, sha256, actor, quality)
        state = self._state(ctx, actor)
        return self.response(ctx, state, actor)

    def _write(self, ctx, actor, filename, data):
        self.writable(ctx, actor)
        with secure_paths.open_directory(ctx['root'], ctx['output'], create=True) as directory, secure_paths.lock_directory(directory):
            temporary = '.' + uuid.uuid4().hex + '.tmp'
            fd = secure_paths.open_child(directory, temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o664)
            try:
                with os.fdopen(fd, 'wb') as stream:
                    stream.write(data)
                    stream.flush()
                    os.fsync(stream.fileno())
                secure_paths.replace_child(directory, temporary, filename)
            finally:
                try:
                    secure_paths.unlink_child(directory, temporary)
                except FileNotFoundError:
                    pass

    def _save(self, ctx, actor, state):
        state = {**state, 'manifest_sha256': ctx['ref']['sha256'], 'quality': ctx['quality']}
        self.writable(ctx, actor)
        with secure_paths.open_directory(ctx['root'], ctx['output'], create=True) as directory:
            fd = secure_paths.open_child(directory, 'state.lock', os.O_RDWR | os.O_CREAT, 0o600)
            try:
                lock_descriptor(fd)
                key = job_key(ctx)
                with tasks.database().transaction() as connection:
                    job = current_job(key, ctx['root_id'], connection)
                    if job and (job.get('job_id') != state.get('job_id') or
                                job['status'] in {'failed', 'cancelled'} and state['status'] == 'ready'):
                        return False
                    old = self._file_state(ctx, actor)
                    if old and old.get('status') == 'cancelled' and old.get('job_id') == state.get('job_id') and state['status'] != 'cancelled':
                        return False
                    attempt = tasks.current_attempt()
                    if attempt and attempt['kind'] == TASK_KIND:
                        if not job or attempt['task_id'] != state['job_id']:
                            return False
                        pending = (state['status'] == 'ready' and ctx['quality'] == 'high'
                                   and state['review']['status'] == 'pending')
                        progress = {'ready_digest': canonical_json_digest(state)} if pending else {'saved': True}
                        if not tasks.update_progress(connection, attempt, progress, force=True):
                            return False
                    elif job and (state['status'] == 'cancelled' or
                                  ('ready_digest' in job and state['status'] == 'ready')):
                        # Explicit cancellation or review retry settles the remaining queued work.
                        tasks.request_cancel(connection, TASK_KIND, state['job_id'])
                    self._write(ctx, actor, 'state.json', json.dumps(state, ensure_ascii=False).encode())
                    return True
            finally:
                os.close(fd)

    def _lease(self, ctx, actor):
        self.writable(ctx, actor)
        with secure_paths.open_directory(ctx['root'], ctx['output'][:-1], create=True) as parent, secure_paths.lock_directory(parent):
            if ctx['output'][-1] not in os.listdir(parent) and len(os.listdir(parent)) >= 32:
                raise ValueError('此内容包已保留32个视频版本，请明确清理旧成果后继续')
            with secure_paths.open_directory(ctx['root'], ctx['output'], create=True) as directory:
                fd = secure_paths.open_child(directory, 'generation.lock', os.O_RDWR | os.O_CREAT, 0o664)
        try:
            acquired = try_lock_descriptor(fd)
        except BaseException:
            os.close(fd)
            raise
        if not acquired:
            os.close(fd)
            return None
        return fd

    @staticmethod
    def _slot():
        # Two encoding jobs across Web processes in this instance. Locks are
        # ephemeral runtime coordination, never storage for completed results.
        root = portal_path('runtime')
        with secure_paths.open_directory(root, ('explanation-media-slots',), create=True) as directory:
            for number in range(2):
                fd = secure_paths.open_child(directory, f'{number}.lock', os.O_RDWR | os.O_CREAT, 0o600)
                try:
                    acquired = try_lock_descriptor(fd)
                except BaseException:
                    os.close(fd)
                    raise
                if acquired:
                    return fd
                os.close(fd)
        raise RuntimeError('视频生成繁忙，请稍后重试')

    def start(self, address, sha256, actor, quality='medium', previous_review_id=None):
        ctx = self.context(address, sha256, actor, quality)
        self.writable(ctx, actor)
        if previous_review_id is not None and not re.fullmatch('[0-9a-f]{64}', str(previous_review_id)):
            raise ValueError('无效审核ID')
        existing = self._state(ctx, actor)
        if existing and existing['status'] == 'ready':
            return self.response(ctx, existing, actor)
        if existing and existing['status'] in {'awaiting_authoring', 'cancelled'}:
            authoring_id = (existing.get('authoring') or {}).get('id')
            if authoring_id:
                task = review.AuthoringService(resources=self.service).read(authoring_id, actor)
                if task and task['status'] in {'submitted', 'cancelled'}:
                    return self.response(ctx, existing, actor)
        from management_portal.features.home_report.explanations import registered_responsible
        registered_responsible(ctx['ref'], actor)  # Keep registered Report/source authorization.
        authored = existing.get('authoring_proof') if existing and quality != 'low' else None
        try:
            if ctx['plan'] is None:
                raise ValueError('此解释页没有视频生成计划')
            prepare_plan(ctx['plan'], quality)
            if quality != 'low' and not self.require_authored(ctx, existing, actor):
                raise ValueError('尚未完成正式质量分镜创作任务')
        except ValueError:
            if quality == 'low' or authored:
                raise
            binding = review.ReviewService(resources=self.service).package_binding(
                ctx['ref']['address'], ctx['ref']['sha256'], actor)
            authoring = review.AuthoringService(resources=self.service).submit({
                'kind': 'explanation_video', 'ref': ctx['ref']['address'], 'version': ctx['ref']['sha256'],
                'digest': ctx['ref']['sha256'], 'quality': quality, 'author': actor,
                'responsible_resident_id': binding['author'] if binding else '',
                'assets': [ctx['ref']], 'task': '修改此解释页的实际分镜，保存新manifest/plan/audio固定引用后生成视频。'}, actor)
            state = {'status': 'cancelled' if authoring['status'] == 'cancelled' else 'awaiting_authoring',
                     'job_id': authoring['id'], 'generation_actor': actor, 'authoring': authoring}
            self._save(ctx, actor, state)
            return self.response(ctx, state, actor)
        if not ctx['plan'].get('audio'):
            raise ValueError('视频需要固定音轨文件')
        if quality == 'high':
            review.ReviewService(resources=self.service).ensure_reviewers({
                'kind': 'explanation_video', 'author': actor,
                'responsible_resident_id': (authored or {}).get('resident_id', '')}, actor)
        self.read(ctx['plan']['audio'], actor, 64*1024*1024)
        lease = self._lease(ctx, actor)
        if lease is None:
            current = self.status(address, sha256, actor, quality)
            if current:
                return current
            raise RuntimeError('视频生成请求正在登记，请稍后重试')
        try:
            key = job_key(ctx)
            with tasks.database().transaction() as connection:
                job = current_job(key, ctx['root_id'], connection)
                state = job or self._file_state(ctx, actor)
                if state and state['status'] in {'ready', 'cancelled'}:
                    return self.response(ctx, self._state(ctx, actor), actor)
                if job and job['status'] == 'generating':
                    return self.response(ctx, state, actor)
                if state and state.get('status') == 'failed' and time.time()-state.get('updated_at', 0) < 10:
                    raise ValueError('生成刚刚失败，请十秒后重试')
                state = {'status': 'generating', 'job_id': uuid.uuid4().hex, 'updated_at': time.time(),
                         'generation_actor': actor, 'previous_review_id': previous_review_id,
                         'authoring_proof': {k: authored[k] for k in ('id','resident_id','quality','source_digest','plan_digest')
                                             if k in authored} if authored else None}
                task_store.enqueue(connection, kind=TASK_KIND, task_id=state['job_id'],
                                       subject=ctx['root_id'], actor=actor,
                                       payload={'key': key, **ctx['ref'], 'quality': quality,
                                                'previous_review_id': previous_review_id,
                                                'authoring_proof': state['authoring_proof']},
                                       deadline_at=utc_now() + timedelta(hours=2))
            return self.response(ctx, state)
        finally:
            os.close(lease)

    def run(self, task_id, payload):
        attempt = tasks.current_attempt()
        if not attempt or attempt['kind'] != TASK_KIND or attempt['task_id'] != task_id or attempt['payload'] != payload:
            return
        state = current_job(payload['key'], attempt['subject'])
        if not state or state['job_id'] != task_id or state['status'] not in {'generating', 'ready'}:
            return
        actor = state['generation_actor']
        try:
            ctx = self.context(payload['address'], payload['sha256'], actor, payload['quality'])
            if ctx['root_id'] != attempt['subject'] or job_key(ctx) != payload['key']:
                raise ValueError('固定媒体目标已变化')
            self.writable(ctx, actor)
            from .explanations import registered_responsible
            registered_responsible(ctx['ref'], actor)
            if state['status'] == 'ready':
                if state.get('review_error'):
                    return
                saved = self._file_state(ctx, actor)
                if not saved or canonical_json_digest(saved) != state['ready_digest']:
                    raise ValueError('固定媒体状态与任务提交版本不符')
                state = saved
                if (state.get('review') or {}).get('status') != 'pending':
                    return
                self._submit_review(ctx, actor, state)
                return 5 if current_job(payload['key'], attempt['subject']) else None
            if ctx['quality'] != 'low' and not self.require_authored(ctx, state, actor):
                raise ValueError('分镜创作未完成')
            audio = self.read(ctx['plan']['audio'], actor, 64*1024*1024)
            lease = self._lease(ctx, actor)
            if lease is None:
                return 5
            try:
                slot = self._slot()
            except RuntimeError:
                os.close(lease)
                return 5
            except BaseException:
                os.close(lease)
                raise
            self._generate(ctx, actor, state, audio, lease, slot)
        except (ValueError, PermissionError, FileNotFoundError):
            fail_job(task_id, payload, '固定媒体来源或权限已变化')
        # A transient review-write error leaves the trusted ready job for replay.
        current = current_job(payload['key'], attempt['subject'])
        if current and current['job_id'] == task_id and current['status'] == 'ready' and not current.get('review_error'):
            return 5

    def require_authored(self, ctx, state, actor):
        proof = state.get('authoring_proof') if state else None
        if not proof:
            return False
        record = review.AuthoringService(resources=self.service).read(proof['id'], actor)
        if not record or record['status'] != 'submitted' or record['subject']['quality'] != ctx['quality']:
            raise ValueError('分镜创作任务已取消或质量不匹配')
        if (proof.get('resident_id') != record['subject']['responsible_resident_id']
                or proof.get('source_digest') != record['subject']['digest']
                or proof.get('quality') != ctx['quality'] or proof.get('plan_digest') != self.plan_digest(ctx['plan'])):
            raise ValueError('实际计划与作者回填不符')
        return True

    @staticmethod
    def plan_digest(plan):
        # Titles and arbitrary annotations cannot stand in for actual storyboard work.
        value = None if plan is None else {key: plan.get(key) for key in ('nodes', 'audio', 'cues')}
        if value is not None:
            value['scenes'] = [{key: scene.get(key) for key in ('start', 'end', 'speech', 'visual', 'edges', 'values')}
                               for scene in plan['scenes']]
        return canonical_json_digest(value, compact=False)

    def accept_authoring(self, address, sha256, actor, quality, authoring_id):
        ctx = self.context(address, sha256, actor, quality)
        self.writable(ctx, actor)
        service = review.AuthoringService(resources=self.service)
        with service._lock(authoring_id):
            record = service.read(authoring_id, actor)
            if not record or record['status'] != 'submitted':
                raise ValueError('创作任务不存在或已取消')
            subject = record['subject']
            if actor != subject['responsible_resident_id']:
                raise PermissionError('仅正式负责Resident可回填分镜修改')
            if subject['kind'] != 'explanation_video' or subject['quality'] != quality or subject['digest'] == sha256:
                raise ValueError('创作任务与新固定版本或质量不匹配')
            if not ctx['plan']:
                raise ValueError('新固定版本缺少分镜')
            prepare_plan(ctx['plan'], quality)
            source = self.context(subject['ref'], subject['digest'], actor, quality)
            if self.plan_digest(source['plan']) == self.plan_digest(ctx['plan']):
                raise ValueError('必须修改实际分镜或音画内容，不能只改标题、摘要或质量标签')
            previous = self._state(ctx, actor)
            proof = {'id': authoring_id, 'resident_id': actor, 'quality': quality,
                     'source_digest': subject['digest'], 'plan_digest': self.plan_digest(ctx['plan'])}
            if record.get('result') and record['result'] != ctx['ref']:
                raise ValueError('创作任务已关联另一固定结果，不能替换')
            if previous and previous.get('authoring_proof') != proof:
                raise ValueError('已有视频状态的创作证明不匹配，不能替换')
            if not previous:
                state = {'status': 'authored', 'generation_actor': actor, 'authoring_proof': proof}
                self._save(ctx, actor, state)
            # Idempotent completion also repairs older accepted results. Ready
            # media, job IDs, audio and review records remain byte-for-byte intact.
            record['result'] = ctx['ref']
            service._save(record)
            return {'status': 'authored', 'quality': quality, 'authoring_proof': proof, 'target': ctx['ref']}

    def _generate(self, ctx, actor, state, audio, lease, slot):
        published = False
        try:
            with tempfile.TemporaryDirectory(prefix='portal-explanation-') as stage:
                stage = Path(stage)
                result = self.renderer(prepare_plan(ctx['plan'], ctx['quality']), stage, audio)
                files = {name: stage/name for name in FILES if (stage/name).is_file()}
                if not {'video.mp4', 'captions.vtt', 'transcript.txt'} <= files.keys() or sum(p.stat().st_size for p in files.values()) > MAX_BUNDLE:
                    raise ValueError('生成结果不完整或超过128MiB限制')
                # Reauthorize original sources after expensive work; revoked
                # read/write access cannot publish a completed bundle.
                self.context(ctx['ref']['address'], ctx['ref']['sha256'], actor, ctx['quality'])
                with tasks.database().read() as connection:
                    if not tasks.owned_attempt(connection, tasks.current_attempt()):
                        return
                    current = current_job(job_key(ctx), ctx['root_id'], connection)
                if not current or current['job_id'] != state['job_id'] or current['status'] != 'generating':
                    return
                if ctx['quality'] != 'low' and not self.require_authored(ctx, state, actor):
                    raise ValueError('分镜创作未完成')
                self.read(ctx['plan']['audio'], actor, 64*1024*1024)
                assets = {}
                for name, path in files.items():
                    data = path.read_bytes()
                    assets[name] = {'sha256': hashlib.sha256(data).hexdigest(), 'size': len(data)}
                    self._write(ctx, actor, name, data)
                state = {**state, **result, 'assets': assets, 'status': 'ready', 'updated_at': time.time(),
                         'review': {'status': 'pending' if ctx['quality'] == 'high' else 'not_required', 'requested_by': actor}}
                if not self._save(ctx, actor, state):
                    return
                published = True
                try:
                    self.service.notify_source_changed(resource_id=ctx['root_id'], resource_type='workspace', kind='updated')
                except Exception:
                    _LOG.warning('Workspace media change notification failed after publication.')
                if ctx['quality'] == 'high':
                    self._submit_review(ctx, actor, state)
        except Exception:
            if published:
                raise
            try:
                self._save(ctx, actor, {**state, 'status': 'failed', 'updated_at': time.time(),
                                       'error': '视频生成失败或权限已变化，请检查生成计划、音轨和媒体依赖后重试。'})
            except Exception:
                # Do not expose source paths or bypass revocation to save errors.
                fail_job(state['job_id'], {'key': job_key(ctx)}, '视频生成失败或权限已变化。')
                _LOG.warning('Explanation media generation failed; failure state could not be saved to Workspace.')
        finally:
            os.close(lease)
            os.close(slot)

    def _submit_review(self, ctx, actor, state):
        previous = state.get('review') or {}
        if previous.get('status') == 'submitted':
            return state
        if previous.get('requested_by', actor) != actor or state.get('generation_actor', actor) != actor:
            raise PermissionError('独立检查须由原生成或送检请求者重试')
        pending = {**previous, 'status': 'pending', 'requested_by': actor}
        try:
            ctx = self.context(ctx['ref']['address'], ctx['ref']['sha256'], actor, ctx['quality'])
            self.writable(ctx, actor)
            for name in state['assets']:
                with self.file(**ctx['ref'], name=name, actor=actor, quality=ctx['quality']):
                    pass
            owner = review.ReviewService(resources=self.service)
            if previous.get('id'):
                # A delivery retry must retain the selection already accepted
                # by the review owner, including pre-dependency-contract rounds.
                stored = owner.read(previous['id'], actor)
                if not stored:
                    raise FileNotFoundError('原审核不可确认，不能扩展旧交接')
                subject = stored['subject']
                if (subject['kind'], subject['ref'], subject['version'], subject['author']) != (
                        'explanation_video', ctx['ref']['address'], ctx['ref']['sha256'], state['generation_actor']):
                    raise ValueError('原审核不属于当前固定视频')
                pending = owner.submit(subject, actor, reviewer=stored.get('reviewer', ''))
            else:
                prefix = ctx['root_id'] + '/file/' + '/'.join(ctx['output']) + '/'
                generated = [{'address': prefix+name, 'sha256': entry['sha256']} for name, entry in sorted(state['assets'].items())]
                assets = self.review_assets(ctx, generated)
                digest = canonical_json_digest(assets, ensure_ascii=True, compact=False)
                responsible = ''
                if state.get('authoring_proof'):
                    self.require_authored(ctx, state, actor)
                    responsible = state['authoring_proof']['resident_id']
                pending = owner.submit({
                    'kind': 'explanation_video', 'ref': ctx['ref']['address'], 'version': ctx['ref']['sha256'],
                    'digest': digest, 'quality': 'high', 'author': state['generation_actor'],
                    'responsible_resident_id': responsible, 'assets': assets,
                    'task': ctx['plan']['title'], 'previous_review_id': state.get('previous_review_id')}, actor)
        except review.DELIVERY_FAILURES as error:
            _LOG.warning('Explanation video review was not submitted for job %s (%s).',
                         state.get('job_id', ''), type(error).__name__)
            pending.update(status='submission_failed', error='独立视频检查未提交，请核对检查员、固定依赖清单、摘要与当前权限；补充或修改依赖须提交新固定包，恢复旧审查不会补入新文件。')
        updated = {**state, 'review': pending}
        try:
            self._save(ctx, actor, updated)
        except Exception:
            # Preserve the last ready state when permission is revoked. A stale
            # pending state is exposed as retryable, never as passed.
            _LOG.warning('Explanation media review state could not be saved; persisted media state retained.')
        return updated

    def retry_review(self, address, sha256, actor, quality='medium'):
        ctx = self.context(address, sha256, actor, quality)
        if quality != 'high':
            raise ValueError('独立审核仅用于high；请选择high生成固定视频')
        self.writable(ctx, actor)
        state = self._state(ctx, actor)
        if not state or state.get('status') != 'ready':
            raise ValueError('视频尚未生成，无法提交独立检查')
        lease = self._lease(ctx, actor)
        if lease is None:
            return self.status(address, sha256, actor, quality)
        try:
            state = self._state(ctx, actor)
            return self.response(ctx, self._submit_review(ctx, actor, state), actor)
        finally:
            os.close(lease)

    def cancel(self, address, sha256, actor, quality='medium'):
        ctx = self.context(address, sha256, actor, quality)
        state = self._state(ctx, actor)
        if not state:
            return None
        if state.get('generation_actor') != actor:
            raise PermissionError('仅原请求者可取消生成')
        if state.get('status') == 'generating':
            self._save(ctx, actor, {**state, 'status': 'cancelled'})
        elif state.get('authoring', {}).get('id'):
            review.AuthoringService(resources=self.service).cancel(state['authoring']['id'], actor)
            self._save(ctx, actor, {**state, 'status': 'cancelled'})
        elif state.get('review', {}).get('id'):
            review.ReviewService(resources=self.service).cancel(state['review']['id'], actor)
        return self.status(address, sha256, actor, quality)

    @contextmanager
    def file(self, address, sha256, name, actor, quality='medium'):
        if name not in FILES:
            raise FileNotFoundError('媒体文件不存在')
        ctx = self.context(address, sha256, actor, quality)
        state = self._state(ctx, actor)
        if not state or state['status'] != 'ready' or name not in state.get('assets', {}):
            raise FileNotFoundError('视频尚未生成')
        output_address = ctx['root_id'] + '/file/' + '/'.join((*ctx['output'], name))
        self.service.resolve(output_address, actor=actor)
        with secure_paths.open_target(ctx['root'], (*ctx['output'], name)) as (fd, info):
            if not stat.S_ISREG(info.st_mode) or info.st_size != state['assets'][name]['size']:
                raise ValueError('媒体文件已变化')
            # Pin and verify the inode we serve, including range requests.
            with os.fdopen(os.dup(fd), 'rb') as stream:
                verify_stream(stream, info, state['assets'][name]['sha256'])
                stream.seek(0)
                yield stream, info, FILES[name]
