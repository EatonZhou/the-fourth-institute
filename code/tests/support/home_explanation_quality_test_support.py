"""Shared test fixtures for home explanation quality."""

import hashlib
import json
import time
import pytest
from management_portal.features.home_report.home_explanation_review import ReviewService, AuthoringService
from management_portal.features.home_report.home_explanation_media import Media


AUTHOR = 'resident_111111111111'


CHECKER = 'resident_222222222222'


RID = 'workspace_0123456789ab'


sha = lambda value: hashlib.sha256(value).hexdigest()


class Resources:
    def __init__(self, root):
        self.root, self.denied = root, set()

    def get(self, address, *, actor):
        if actor in self.denied:
            raise PermissionError('denied')
        return {'attributes': {'path': str(self.root), 'directory': {'owner_id': AUTHOR}}}

    def resolve(self, address, *, actor):
        self.get(address, actor=actor)
        self.path(address).stat()
        return {}

    def path(self, address):
        assert address.startswith(RID + '/file/')
        return self.root / address.split('/file/', 1)[1]

    def read_content(self, address, *, actor, max_bytes):
        self.get(address, actor=actor)
        return self.path(address).read_bytes()[:max_bytes], 'application/json', {}

    def notify_source_changed(self, **kw):
        pass


@pytest.fixture
def rig(tmp_path, monkeypatch):
    from management_portal.features.home_report import home_explanation_media as module, home_explanation_http as http
    from management_portal.society_service.lineage import access_policy as lineage_access_policy
    root = tmp_path/'workspace'; root.mkdir()
    runtime = tmp_path/'runtime'; runtime.mkdir()
    resources = Resources(root)
    calls = []
    def isa(actor, name, args, key=''):
        calls.append((actor, name, args, key))
        assert name != 'SearchResidents'
        return {'message_id': 'msg_' + sha(key.encode())[:32]}
    def ensure(resident_id, actor, *, kind, reviewer_id=''):
        return {'family_id': 'fbi_111111111111', 'lineage_id': 'lineage_111111111111',
                'reviewer_id': reviewer_id or CHECKER, 'reviewers': {'page': CHECKER, 'video': CHECKER}}
    reviews = ReviewService(root=tmp_path/'reviews', resources=resources, call=isa, ensure=ensure)
    authoring = AuthoringService(root=tmp_path/'authoring', resources=resources, call=isa, ensure=ensure)
    renders = []
    def render(plan, stage, audio):
        renders.append(plan)
        for name, value in [('video.mp4', b'video:' + plan['title'].encode()), ('captions.vtt', b'WEBVTT'), ('transcript.txt', b'transcript')]:
            (stage/name).write_bytes(value)
        return {'duration': 2}
    media = Media(resources, render)
    monkeypatch.setattr(module, 'portal_path', lambda area: runtime)
    monkeypatch.setattr(module.review, 'ReviewService', lambda **kw: reviews)
    monkeypatch.setattr(module.review, 'AuthoringService', lambda **kw: authoring)
    monkeypatch.setattr(http, 'AuthoringService', lambda **kw: authoring)
    monkeypatch.setattr(http, 'ReviewService', lambda **kw: reviews)
    monkeypatch.setattr(http, 'Media', lambda: media)
    monkeypatch.setattr(lineage_access_policy, 'workspace_reaches', lambda actor, *args, **kwargs: actor == AUTHOR and actor not in resources.denied)
    def put(name, content):
        value = json.dumps(content, ensure_ascii=False).encode() if isinstance(content, dict) else content
        (root/name).write_bytes(value)
        return {'address': RID + '/file/' + name, 'sha256': sha(value)}
    def package(n, visual=True, authored=True, qualities=('medium', 'high')):
        audio = put('voice.wav', b'fixed audio')
        scene = {'title': '信息汇聚', 'speech': '来源的信息进入当前对象', 'start': 0, 'end': 2}
        plan = {'schema': 'portal-explanation-video/v1', 'title': '固定版本'+str(n), 'audio': audio,
                'cues': [{'start': 0, 'end': 2, 'text': '来源的信息进入当前对象'}], 'scenes': [scene]}
        if visual:
            scene['visual'] = {'kind': 'sequence', 'condition': '同一来源',
                'data': {'items': [{'id': 'a', 'label': '来源', 'detail': '解释信息的来源'+str(n)}], 'note': '观察后保留画面'},
                'events': [{'at': .1, 'duration': 0, 'stage': 'focus', 'index': 0, 'cue': 0}]}
        else:
            plan['nodes'] = [{'id': 'a', 'label': '来源', 'x': .1, 'y': .2}, {'id': 'b', 'label': '目标', 'x': .8, 'y': .6}]
            scene['edges'] = [{'from': 'a', 'to': 'b', 'weight': 1}]
        ref = put(f'manifest{n}.json', {'schema': 'portal-explanation/v1', 'quality': 'high', 'title': '固定版',
                                       'video_plan': put(f'plan{n}.json', plan)})
        if visual and authored:
            source = package(-n-100, False, False)
            for quality in qualities:
                task = authoring.submit(dict(kind='explanation_video', ref=source['address'], version=source['sha256'],
                    digest=source['sha256'], author=AUTHOR, quality=quality, assets=[source]), AUTHOR)
                media.accept_authoring(**ref, actor=AUTHOR, quality=quality, authoring_id=task['id'])
        return ref
    def done(ref, quality):
        ctx = media.context(**ref, actor=AUTHOR, quality=quality)
        for _ in range(100):
            if not media.active(ctx):
                state = media.status(**ref, actor=AUTHOR, quality=quality)
                if state and state['status'] != 'generating':
                    return state
            time.sleep(.01)
        pytest.fail('media worker did not finish')
    return resources, reviews, media, calls, renders, put, package, done
