"""Shared test fixtures for home explanation media."""

import hashlib
import json
import os
import threading
import pytest
from management_portal.features.home_report.home_explanation_media import Media


RID = 'workspace_0123456789ab'


def plan():
    return {'schema': 'portal-explanation-video/v1', 'title': '信息汇聚',
            'audio': {'address': RID+'/file/voice.wav', 'sha256': hashlib.sha256(b'fixed-audio').hexdigest()},
            'cues': [{'start': 0, 'end': 2, 'text': '测试'}],
            'nodes': [{'id': 'a', 'label': '来源', 'x': .1, 'y': .2}, {'id': 'b', 'label': '目标', 'x': .8, 'y': .6}],
            'scenes': [{'title': '匹配与汇聚', 'speech': '信息沿连线流向目标。', 'start': 0, 'end': 2, 'edges': [{'from': 'a', 'to': 'b', 'weight': .8}],
                        'values': [{'node': 'b', 'value': 2}]}]}


def visual_plan():
    value = plan()
    value['scenes'] = [{'title': '信息汇聚', 'speech': '测试', 'start': 0, 'end': 2,
        'visual': {'kind': 'sequence', 'condition': '固定音轨',
                   'data': {'items': [{'id': 'a', 'label': '来源', 'detail': '固定输入'}], 'note': '测试'},
                   'events': [{'at': 0, 'stage': 'focus', 'index': 0, 'duration': 0, 'cue': 0}]}}]
    return value


class Resources:
    def __init__(self, root):
        self.root, self.denied, self.writes, self.notifications = root, set(), True, []

    def path(self, address, actor):
        if actor != 'reader' or address in self.denied:
            raise PermissionError('denied')
        root, suffix = address.split('/file/', 1)
        assert root == RID
        return self.root / suffix

    def read_content(self, address, *, actor, max_bytes):
        path = self.path(address, actor)
        # Production ResourceService owns no-follow reads; mirror this fence.
        from management_common import secure_paths
        with secure_paths.open_target(self.root, tuple(path.relative_to(self.root).parts)) as (fd, _):
            with os.fdopen(os.dup(fd), 'rb') as stream:
                return stream.read(max_bytes), 'application/json', {}

    def get(self, root, *, actor):
        if actor != 'reader' or root in self.denied:
            raise PermissionError('denied')
        return {'attributes': {'path': str(self.root)}}

    def resolve(self, address, *, actor):
        path = self.path(address, actor)
        path.stat()
        return {}

    def notify_source_changed(self, **kwargs):
        self.notifications.append(kwargs)


@pytest.fixture
def explanation_workers(monkeypatch):
    """Consume committed tasks with the fixture's isolated sources and renderer."""
    from management_common.tasks import store
    from management_common.tasks.attempts import attempt_scope
    from management_portal.features.home_report.home_explanation_media import TASK_KIND
    start = Media.start
    threads = {}
    def start_and_dispatch(media, *args, **kwargs):
        media.test_workers = threads
        state = start(media, *args, **kwargs)
        if state['status'] == 'generating' and state['job_id'] not in threads:
            def dispatch():
                with store.database().transaction() as conn:
                    job = store.claim_one(conn, 'fixture', TASK_KIND, state['job_id'], owner_service='Web', lease_seconds=60)
                if job:
                    with attempt_scope(job):
                        delay = media.run(job['task_id'], job['payload'])
                    with store.database().transaction() as conn:
                        store.finish(conn, job, delay=delay)
            worker = threading.Thread(target=dispatch)
            threads[state['job_id']] = worker
            worker.start()
        return state
    monkeypatch.setattr(Media, 'start', start_and_dispatch)
    yield start
    for thread in threads.values():
        thread.join(10)
        assert not thread.is_alive()


@pytest.fixture
def setup(tmp_path, monkeypatch, explanation_workers):
    from management_portal.society_service.lineage import access_policy as lineage_access_policy
    import management_portal.features.home_report.home_explanation_media as module
    root = tmp_path / 'workspace'
    root.mkdir()
    runtime = tmp_path / 'runtime'
    runtime.mkdir()
    service = Resources(root)
    monkeypatch.setattr(lineage_access_policy, 'workspace_reaches', lambda actor, *args, **kw: actor == 'reader' and service.writes)
    monkeypatch.setattr(module, 'portal_path', lambda area: runtime)
    # These fixtures isolate byte/lease/permission ownership. The authenticated
    # authoring gate and actual-plan revisions have their own quality contracts.
    monkeypatch.setattr(Media, 'require_authored', lambda *args: True)
    monkeypatch.setattr(module.review.ReviewService, 'ensure_reviewers', lambda *args: {})

    def put(name, value):
        data = json.dumps(value).encode() if isinstance(value, dict) else value
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return {'address': f'{RID}/file/{name}', 'sha256': hashlib.sha256(data).hexdigest()}

    put('voice.wav', b'fixed-audio')
    ref = put('page.json', {'schema': 'portal-explanation/v1', 'video_plan': put('plan.json', visual_plan())})
    return service, ref, put


def fake_render(plan, stage, audio):
    (stage/'video.mp4').write_bytes(b'movie-content')
    (stage/'captions.vtt').write_text('WEBVTT\n\n00:00:00.000 --> 00:00:02.000\n信息流动')
    (stage/'transcript.txt').write_text('信息流动')
    return {'chapters': [{'time': 0, 'title': '信息流动'}], 'duration': 2}


def done(media, ref, quality='medium', actor='reader'):
    state = media.status(**ref, actor=actor, quality=quality)
    worker = getattr(media, 'test_workers', {}).get(state.get('job_id')) if state else None
    if worker:
        worker.join(8)
        assert not worker.is_alive()
    return media.status(**ref, actor=actor, quality=quality)
