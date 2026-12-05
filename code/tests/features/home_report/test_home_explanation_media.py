"""Direct media-owner checks; fixture actors do not stand for User/TAU evidence.

:module: platform.core

:feature-defaults: core
"""
from tests.support.home_explanation_media_test_support import RID, done, fake_render, plan, setup, visual_plan
import hashlib
import io
import json
import os
from pathlib import Path
import threading
import wave

import pytest

from management_portal.features.home_report.home_explanation_media import Media, pointer
from management_portal.features.home_report.home_explanation_plan import validate
from management_portal.features.home_report.home_explanation_http import _file
















def test_read_is_side_effect_free_and_write_requires_permission(setup):
    service, ref, _ = setup
    media = Media(service, fake_render)
    assert media.status(**ref, actor='reader') is None
    assert not (service.root/'explanation-media').exists()
    service.writes = False
    with pytest.raises(PermissionError):
        media.start(**ref, actor='reader')
    assert not (service.root/'explanation-media').exists()
    with pytest.raises(PermissionError):
        media.status(**ref, actor='other')


def test_concurrent_generation_reopen_and_revocation(setup, monkeypatch):
    service, ref, _ = setup
    entered, release = threading.Event(), threading.Event()
    calls = []
    def render(plan, stage, audio):
        calls.append(1)
        entered.set()
        release.wait()
        return fake_render(plan, stage, audio)
    media = Media(service, render)
    first = media.start(**ref, actor='reader')
    try:
        assert entered.wait(1)
        second = Media(service, render).start(**ref, actor='reader')
        assert second['job_id'] == first['job_id']
        assert media.status(**ref, actor='reader')['status'] == 'generating'
    finally:
        release.set()
    assert done(media, ref)['status'] == 'ready'
    reopened = Media(service, render)
    assert reopened.start(**ref, actor='reader')['job_id'] == first['job_id']
    assert calls == [1]
    with reopened.file(**ref, name='video.mp4', actor='reader') as (stream, info, mime):
        assert stream.read() == b'movie-content'
        assert mime == 'video/mp4'
    service.denied.add(f'{RID}/file/plan.json')
    with pytest.raises(PermissionError):
        reopened.status(**ref, actor='reader')
    with pytest.raises(PermissionError):
        with reopened.file(**ref, name='video.mp4', actor='reader'):
            pass


def test_hash_change_symlink_and_offline_workspace(setup, tmp_path):
    service, ref, put = setup
    media = Media(service, fake_render)
    (service.root/'plan.json').write_text('{}')
    with pytest.raises(ValueError, match='内容已变化'):
        media.start(**ref, actor='reader')
    put('plan.json', plan())
    outside = tmp_path/'outside'
    outside.mkdir()
    (service.root/'explanation-media').symlink_to(outside, target_is_directory=True)
    with pytest.raises(ValueError):
        media.start(**ref, actor='reader')
    assert not list(outside.iterdir())
    (service.root/'explanation-media').unlink()
    (service.root/'page.json').unlink()
    (service.root/'plan.json').unlink()
    (service.root/'voice.wav').unlink()
    service.root.rmdir()
    with pytest.raises(FileNotFoundError):
        media.start(**ref, actor='reader')
    assert not service.root.exists()


def test_failures_retry_and_worker_lease_release(setup):
    service, ref, _ = setup
    def broken(*args):
        raise RuntimeError('private path must not leak')
    media = Media(service, broken)
    media.start(**ref, actor='reader')
    assert done(media, ref)['status'] == 'failed'
    with pytest.raises(ValueError, match='十秒'):
        media.start(**ref, actor='reader')
    path = service.root/'explanation-media'/ref['sha256']/'state.json'
    state = json.loads(path.read_text())
    assert 'private' not in state['error']
    state['updated_at'] = 0
    path.write_text(json.dumps(state))
    media.renderer = fake_render
    media.start(**ref, actor='reader')
    assert done(media, ref)['status'] == 'ready'


def test_revoked_write_during_render_does_not_publish(setup, caplog):
    service, ref, _ = setup
    def revoke(plan, stage, audio):
        service.writes = False
        return fake_render(plan, stage, audio)
    media = Media(service, revoke)
    media.start(**ref, actor='reader')
    assert done(media, ref)['status'] == 'failed'
    assert not list((service.root/'explanation-media').rglob('video.mp4'))
    assert 'failure state could not be saved' in caplog.text
    assert str(service.root) not in caplog.text
    assert ref['address'] not in caplog.text


def test_audio_permission_checked_on_reopen_and_audio_hash_checked_on_start(setup):
    service, _, put = setup
    data = visual_plan()
    audio = put('voice.wav', b'fixed-audio')
    data.update(audio=audio, cues=[{'start': 0, 'end': 2, 'text': '测试'}])
    data['scenes'][0].update(start=0, end=2)
    ref = put('page.json', {'schema': 'portal-explanation/v1', 'video_plan': put('plan.json', data)})
    media = Media(service, fake_render)
    service.denied.add(audio['address'])
    with pytest.raises(PermissionError):
        media.status(**ref, actor='reader')
    service.denied.clear()
    (service.root/'voice.wav').write_bytes(b'changed')
    with pytest.raises(ValueError, match='内容已变化'):
        media.start(**ref, actor='reader')


def test_generation_does_not_copy_private_external_package_into_output(setup):
    service, _, put = setup
    private_plan = put('private/plan.json', plan())
    ref = put('page.json', {'schema': 'portal-explanation/v1', 'video_plan': private_plan})
    media = Media(service, fake_render)
    with pytest.raises(ValueError, match='同一Workspace内容包目录'):
        media.start(**ref, actor='reader')
    assert not (service.root/'explanation-media').exists()
    data = plan()
    data.update(audio=put('private/voice.wav', b'voice'), cues=[{'start': 0, 'end': 2, 'text': '测试'}])
    data['scenes'][0].update(start=0, end=2)
    ref = put('page.json', {'schema': 'portal-explanation/v1', 'video_plan': put('plan.json', data)})
    with pytest.raises(ValueError, match='视频音轨须'):
        media.start(**ref, actor='reader')


def test_integrity_cache_invalidates_modified_media(setup):
    service, ref, _ = setup
    media = Media(service, fake_render)
    media.start(**ref, actor='reader')
    done(media, ref)
    with media.file(**ref, name='video.mp4', actor='reader') as (stream, _, _):
        assert stream.read() == b'movie-content'
    target = service.root/'explanation-media'/ref['sha256']/'video.mp4'
    target.write_bytes(b'other-content')
    with pytest.raises(ValueError, match='媒体文件已变化'):
        with media.file(**ref, name='video.mp4', actor='reader'):
            pass


def test_cross_instance_slot_cap_and_abandoned_job_retry(setup):
    service, ref, _ = setup
    media = Media(service, fake_render)
    first, second = media._slot(), Media(service)._slot()
    try:
        with pytest.raises(RuntimeError, match='繁忙'):
            Media(service)._slot()
    finally:
        os.close(first)
        os.close(second)
    ctx = media.context(**ref, actor='reader')
    media._save(ctx, 'reader', {'status': 'generating', 'job_id': 'abandoned'})
    from management_portal.features.home_report.media_migration import explanation_media
    assert media.status(**ref, actor='reader')['status'] == 'generating'
    assert explanation_media(media, **ref, actor='reader', quality='medium')
    assert explanation_media(media, **ref, actor='reader', quality='medium', apply=True)
    assert not explanation_media(media, **ref, actor='reader', quality='medium')
    media.start(**ref, actor='reader')
    assert done(media, ref)['status'] == 'ready'


@pytest.mark.parametrize('edit', [
    lambda p: p['nodes'][0].update(x=float('nan')),
    lambda p: p['scenes'][0]['edges'][0].update(to='missing'),
    lambda p: p['scenes'][0].update(speech='a'*501)])
def test_plan_rejects_executable_unknown_unbounded_data(edit):
    data = plan()
    edit(data)
    with pytest.raises(ValueError):
        validate(data)


def test_http_byte_range_uses_authorized_pinned_file(setup, monkeypatch):
    from urllib.parse import urlparse
    from management_portal.features.home_report import home_explanation_http
    service, ref, _ = setup
    media = Media(service, fake_render)
    media.start(**ref, actor='reader')
    done(media, ref)
    monkeypatch.setattr(home_explanation_http, 'Media', lambda: media)
    class Request:
        path = '/api/home-explanation/media/file?address='+ref['address']+'&sha256='+ref['sha256']+'&file=video.mp4'
        headers = {'Range': 'bytes=1-4'}
        wfile = io.BytesIO()
        response_headers = {}
        def send_response(self, value): self.status = value
        def send_header(self, key, value): self.response_headers[key] = value
        def end_headers(self): pass
    request = Request()
    _file(request, urlparse(request.path), 'reader')
    assert request.status == 206
    assert request.wfile.getvalue() == b'ovie'
    assert request.response_headers['Content-Range'] == 'bytes 1-4/13'


def test_real_renderer_with_fixed_audio(tmp_path, monkeypatch):
    """Real encoder, bounded two-second animation; no model/User request."""
    from management_portal.features.home_report.home_explanation_render import render, frame
    from management_portal.features.home_report import home_explanation_render as rendering
    from management_portal.resources.media_tools import capabilities
    tools = capabilities()
    if not tools.get('ffmpeg') or not Path(tools['font']).is_file():
        pytest.skip('local ffmpeg/font unavailable')
    data = plan()
    data.update(audio={'address': RID+'/file/narration.wav', 'sha256': '0'*64},
                cues=[{'start': 0, 'end': 2, 'text': '信息流动'}])
    data['scenes'][0].update(start=0, end=2)
    data = validate(data)
    buf = io.BytesIO()
    with wave.open(buf, 'wb') as wav:
        wav.setparams((1, 2, 16000, 0, 'NONE', 'not compressed'))
        wav.writeframes(b'\0'*64000)
    painted_stages = []
    prepare = rendering.prepare_frame
    def counted_prepare(*args):
        painted_stages.append(args[1]['title'])
        return prepare(*args)
    monkeypatch.setattr(rendering, 'prepare_frame', counted_prepare)
    result = render(data, tmp_path, buf.getvalue())
    assert painted_stages == [data['scenes'][0]['title']]
    assert result['duration'] == 2
    assert (tmp_path/'video.mp4').stat().st_size > 1000
    assert '信息流动' in (tmp_path/'captions.vtt').read_text()
    from PIL import ImageFont
    fonts = {size: ImageFont.truetype(tools['font'], size) for size in (16, 20, 24)}
    assert frame(data, data['scenes'][0], .1, .2, fonts).tobytes() != frame(data, data['scenes'][0], .8, 1.6, fonts).tobytes()
    # Masked edges must not carry an animated parcel, even as the clock advances.
    for edge in data['scenes'][0]['edges']:
        edge['weight'] = 0
    assert frame(data, data['scenes'][0], .5, .2, fonts).tobytes() == frame(data, data['scenes'][0], .5, 1.4, fonts).tobytes()


def test_producer_annotations_do_not_gate_audio_or_ready_media(setup):
    service, _, put = setup
    data = visual_plan()
    data['producer_metadata'] = {'evidence': {'address': 'private/nonexistent', 'sha256': '0'*64}}
    data['script'] = 'raise Exception("must never execute")'
    clean = validate(data)
    assert not {'producer_metadata', 'script'} & clean.keys()
    ref = put('page.json', {'schema': 'portal-explanation/v1', 'video_plan': put('plan.json', data)})
    media = Media(service, fake_render)
    media.start(**ref, actor='reader')
    assert done(media, ref)['status'] == 'ready'
    service.writes = False
    with media.file(**ref, name='video.mp4', actor='reader') as (stream, _, _):
        assert stream.read() == b'movie-content'
    service.denied.add(data['audio']['address'])
    with pytest.raises(PermissionError):
        media.status(**ref, actor='reader')


@pytest.mark.parametrize("label", [{}, {"schema": "different-format-label"}])
def test_media_uses_manifest_and_plan_fields_independently_of_format_label(setup, label):
    service, _, put = setup
    data = visual_plan()
    del data["schema"]
    data.update(label)
    ref = put("page.json", {**label, "video_plan": put("plan.json", data)})
    context = Media(service, fake_render).context(**ref, actor="reader")
    assert context["plan"]["title"] == data["title"]
    assert context["plan"]["audio"] == data["audio"]
    assert "schema" not in context["plan"]


def test_missing_fixed_audio_rejected_before_job_creation(setup):
    service, _, put = setup
    data = plan()
    data.pop('audio'); data.pop('cues')
    ref = put('page.json', {'schema': 'portal-explanation/v1', 'video_plan': put('plan.json', data)})
    with pytest.raises(ValueError, match='固定音轨'):
        Media(service, fake_render).start(**ref, actor='reader', quality='low')
    assert not (service.root/'explanation-media').exists()


def test_renderer_requires_fixed_audio(tmp_path, monkeypatch):
    from management_portal.features.home_report import home_explanation_render as module
    monkeypatch.setattr(module, 'capabilities', lambda: pytest.fail('No media tool may run before audio exists'))
    output = tmp_path/'render'
    output.mkdir()
    with pytest.raises(ValueError, match='固定音轨文件'):
        module.render(validate(plan()), output)
    assert list(output.iterdir()) == []


def test_auto_review_failure_retry_and_delivery_dedup(setup, monkeypatch):
    from management_portal.features.home_report import home_explanation_media as module
    service, ref, _ = setup
    calls = []
    def submission(self, subject, actor):
        calls.append((actor, subject['ref'], subject['digest']))
        if len(calls) == 1:
            raise PermissionError('private permission details')
        return {'status': 'submitted', 'requested_by': actor, 'message_id': 'msg_review_committed'}
    monkeypatch.setattr(module.review.ReviewService, 'submit', submission)
    media = Media(service, fake_render)
    media.start(**ref, actor='reader', quality='high')
    state = done(media, ref, quality='high')
    assert state['status'] == 'ready' and state['review']['status'] == 'unavailable'
    assert state['quality_met'] is False
    assert not any(state['review']['capabilities'].values())
    # This stub exercises media delivery retries, not the review owner's store.
    # A cached receipt without a canonical review ID must never confer a verdict.
    ctx = media.context(ref['address'], ref['sha256'], 'reader', 'high')
    cached = media._state(ctx, 'reader')['review']
    assert cached['status'] == 'submission_failed'
    assert 'private' not in cached['error']
    assert cached['requested_by'] == 'reader'
    receipt = media.retry_review(**ref, actor='reader', quality='high')
    assert receipt['status'] == 'ready' and receipt['review']['status'] == 'unavailable'
    cached = media._state(ctx, 'reader')['review']
    assert cached['status'] == 'submitted'
    assert cached['message_id'] == 'msg_review_committed'
    assert calls[0] == calls[1]
    media.retry_review(**ref, actor='reader', quality='high')
    assert len(calls) == 2
    assert 'passed' not in receipt['review'].values()


def test_review_revocation_does_not_fail_ready_media(setup, monkeypatch, caplog):
    from management_portal.features.home_report import home_explanation_media as module
    service, ref, _ = setup
    def revoked(*args):
        service.writes = False
        raise PermissionError('private-review-detail')
    monkeypatch.setattr(module.review.ReviewService, 'submit', revoked)
    media = Media(service, fake_render)
    media.start(**ref, actor='reader', quality='high')
    state = done(media, ref, quality='high')
    assert state['status'] == 'ready'
    assert service.writes is False  # delivery reached the revoking owner
    assert state['review']['status'] == 'unavailable'
    assert state['quality_met'] is False
    assert not any(state['review']['capabilities'].values())
    assert 'review state could not be saved' in caplog.text
    assert 'private-review-detail' not in caplog.text
    assert str(service.root) not in caplog.text
    with pytest.raises(PermissionError):
        media.retry_review(**ref, actor='reader', quality='high')
    with media.file(**ref, name='video.mp4', actor='reader', quality='high') as (stream, _, _):
        assert stream.read() == b'movie-content'


def test_review_family_service_and_instruction_use_actual_actor(tmp_path, monkeypatch):
    from management_portal.features.home_report import home_explanation_review as helper
    from management_portal.hatg import routing
    from management_portal import society_service
    from types import SimpleNamespace
    calls = []
    ensured = []
    def ensure(resident_id, actor, *, kind, reviewer_id=''):
        ensured.append((resident_id, actor, kind, reviewer_id))
        return {'family_id': 'fbi_111111111111', 'lineage_id': 'lineage_111111111111',
                'reviewer_id': 'resident_aaaaaaaaaaaa',
                'reviewers': {'page': 'resident_bbbbbbbbbbbb', 'video': 'resident_aaaaaaaaaaaa'}}
    monkeypatch.setattr(society_service, 'get_society_service',
                        lambda: SimpleNamespace(resident=SimpleNamespace(ensure_family_reviewers=ensure)))
    def execute(call, context):
        calls.append((call, context))
        assert call.instruction == 'DeliverMessage'
        return {'message_id': 'msg_review'}
    monkeypatch.setattr(routing, 'execute_or_raise', execute)
    for actor in ('weihao', 'resident_0123456789ab'):
        content = b'fixed review video bytes'
        checksum = hashlib.sha256(content).hexdigest()
        service = helper.ReviewService(root=tmp_path/actor,
            resources=SimpleNamespace(resolve=lambda address, **kwargs: {},
                read_content=lambda address, **kwargs: (content, 'video/mp4', {})))
        subject = {'kind': 'explanation_video', 'ref': RID+'/file/page.json', 'version': 'a'*64,
                   'digest': checksum, 'quality': 'high', 'author': actor,
                   'responsible_resident_id': 'resident_0123456789ab',
                   'assets': [{'address': RID+'/file/video.mp4', 'sha256': checksum}]}
        assert service.submit(subject, actor)['message_id'] == 'msg_review'
        assert ensured[-1] == ('resident_0123456789ab', actor, 'video', '')
        count = len(calls)
        ensure_count = len(ensured)
        service.submit(subject, actor)
        assert len(calls) == count and len(ensured) == ensure_count
        assert calls[-1][1].caller == actor and calls[-1][1].entry == 'web'
        assert 'temporary_credentials' not in calls[-1][0].arguments
        payload = json.loads(calls[-1][0].arguments['message']['content_parts'][0]['text'])
        assert payload['subject']['assets'][0]['sha256'] == checksum
        assert payload['subject']['author'] == actor


def test_http_review_endpoint_passes_authenticated_actor(monkeypatch):
    from management_portal.features.home_report import home_explanation_http as http
    calls = []
    class Backend:
        def retry_review(self, address, sha256, actor, quality):
            calls.append((address, sha256, actor, quality))
            return {'status': 'ready', 'review': {'status': 'submission_failed'}}
    monkeypatch.setattr(http, 'Media', Backend)
    monkeypatch.setattr(http.http_request_body, '_read_bounded_json_object',
                        lambda *a, **kw: {'address': 'fixed', 'sha256': 'hash', 'actor': 'forged'})
    monkeypatch.setattr(http.http_responses, '_serve_json', lambda request, code, value: (code, value))
    code, body = http._review(object(), None, 'resident_0123456789ab')
    assert calls == [('fixed', 'hash', 'resident_0123456789ab', 'medium')]
    assert code == 200 and body['media']['review']['status'] == 'submission_failed'


def test_expiry_before_explanation_worker_restart(setup, explanation_workers):
    from management_portal.features.home_report.home_explanation_media import fail_job, TASK_KIND
    from management_portal.resources.business_tasks_store import database
    service, ref, _ = setup
    media = Media(service, fake_render)
    # Enqueue through the normal domain method, with the isolated scanner stopped.
    submitted = explanation_workers(media, **ref, actor='reader', quality='low')
    task_id = submitted['job_id']
    with database().transaction() as conn:
        row = conn.execute('SELECT payload FROM tasks WHERE kind=%s AND task_id=%s', (TASK_KIND, task_id)).fetchone()
    assert row['payload']['address'] == ref['address']
    assert row['payload']['sha256'] == ref['sha256']
    reopened = Media(service, lambda *args: pytest.fail('expired work must not render'))
    assert reopened.status(**ref, actor='reader', quality='low')['status'] == 'generating'
    from management_common.tasks import store
    from management_common.tasks.attempts import attempt_scope
    with database().transaction() as conn:
        conn.execute("UPDATE tasks SET deadline_at=clock_timestamp()-interval '1 second' WHERE kind=%s AND task_id=%s",
                     (TASK_KIND, task_id))
        job = store.claim_one(conn, 'fixture', TASK_KIND, task_id, owner_service='Web', lease_seconds=60, expired=True)
    with attempt_scope(job):
        fail_job(task_id, row['payload'], '超时')
        fail_job(task_id, row['payload'], '重复回调')
    with database().transaction() as conn:
        store.finish(conn, job, error='超时')
    reopened.run(task_id, row['payload'])
    state = reopened.status(**ref, actor='reader', quality='low')
    assert (state['status'], state['error']) == ('failed', '超时')
    assert not list(service.root.rglob('video.mp4'))


def test_review_replay_checks_committed_workspace_digest(setup, explanation_workers, monkeypatch):
    from management_common.tasks import store
    from management_common.tasks.attempts import attempt_scope
    from management_portal.features.home_report.home_explanation_media import TASK_KIND

    service, ref, _ = setup
    media = Media(service, fake_render)
    admission = explanation_workers(media, **ref, actor="reader", quality="high")
    with store.database().transaction() as conn:
        job = store.claim_one(conn, "fixture", TASK_KIND, admission["job_id"], owner_service="Web", lease_seconds=60)
    # Leave the review pending across a restart after writing the completed bundle.
    monkeypatch.setattr(media, "_submit_review", lambda *args: None)
    with attempt_scope(job):
        assert media.run(job["task_id"], job["payload"]) == 5
    with store.database().read() as conn:
        recorded = store.read_task(conn, TASK_KIND, job["task_id"])
    assert recorded["subject"] == job["subject"] == RID
    assert set(recorded["progress"]) == {"ready_digest"}
    state_file = next(service.root.rglob("state.json"))
    saved = json.loads(state_file.read_bytes())
    saved["generation_actor"] = "another actor"
    state_file.write_text(json.dumps(saved))
    reopened = Media(service, fake_render)
    monkeypatch.setattr(reopened, "_submit_review", lambda *args: pytest.fail("changed state submitted for review"))
    with attempt_scope(job):
        reopened.run(job["task_id"], job["payload"])
    with store.database().read() as conn:
        progress = store.read_task(conn, TASK_KIND, job["task_id"])["progress"]
    assert progress.get("error") and progress["ready_digest"] == recorded["progress"]["ready_digest"]
    with pytest.raises(ValueError, match="固定媒体状态"):
        reopened.status(**ref, actor="reader", quality="high")
