"""Fixed Report registration proves medium storyboard responsibility.

:module: resource.service
:design: decision_b12782e7f490, decision_e3ced6d30f6b
"""
import hashlib
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlparse

import pytest

from management_portal.features.home_report import home_explanation_http as http
from management_portal.features.home_report import home_explanation_review as review
from management_portal.features.home_report import explanations
from management_portal import permission_system, resources
from management_portal.features.home_report.home_explanation_media import Media
from management_portal.features.home_report.explanations import ExplanationReports, fields
from management_portal.features.home_report.store import ReportStore
from management_portal.society_service.resident import protocol as resident_protocol, intake_domain as resident_intake_domain
from tests.support.permission_test_support import enable
from tests.support.workspace_rename_test_support import workspace  # noqa: F401
from tests.support.resident_creation_test_support import future_creation_store  # noqa: F401
from tests.support.family_familize_test_support import charters  # noqa: F401
from tests.support.personal_assistant_test_support import personal  # noqa: F401

REAL_DELIVER_INPUT = resident_protocol.deliver_resident_input
REAL_INTAKE = resident_intake_domain.deliver_resident_message_content


@pytest.fixture
def authoring_case(personal, workspace, monkeypatch, tmp_path):
    from management_portal.permission_system import personal_ama
    from management_portal.features.home_report import resource_provider as provider
    from management_portal.society_service.resident import catalog as resident_catalog; from management_portal.society_service.lineage import reads as lineage_reads; from management_portal.society_service import resource_client
    from management_portal.society_service.resident import reporting as resident_reporting

    ama, _assistant = personal
    # Provisioning fixtures suppress charters; restore actual isolated intake
    # for the user-triggered authoring delivery exercised here.
    monkeypatch.setattr(resident_protocol, 'deliver_resident_input', REAL_DELIVER_INPUT)
    monkeypatch.setattr(resident_intake_domain, 'deliver_resident_message_content', REAL_INTAKE)
    author = ama['resident_id']
    record = resident_catalog.get_catalog().get(author)
    graph = lineage_reads.get_lineage(ama['lineage_id'], 'newcomer')
    descriptor = resource_client._resident_resource_projection(record)['descriptor']
    monkeypatch.setattr(personal_ama, '_DESCRIPTORS', SimpleNamespace(get=lambda rid: descriptor if rid == author else None))
    monkeypatch.setattr(personal_ama, '_OWNERS', {})
    permissions = enable(monkeypatch)
    permissions.users('newcomer', 'outsider')
    for kind, item in [('lineage', resource_client._lineage_resource_projection(graph)['descriptor']), ('resident', descriptor)]:
        permission_system.sync_resource(item, resource_type=kind)
    store = ReportStore(root=tmp_path / 'reports')
    monkeypatch.setattr(provider, 'ReportStore', lambda: store)
    reader = explanations.ReportReader(registry=store.registry, root=store.root)
    monkeypatch.setattr(explanations, 'ReportReader', lambda: reader)
    monkeypatch.setattr(resources, 'get_resource_service', lambda: workspace.service)
    workspace.service._index().project_registered = lambda *a, **kw: None
    root = Path(record['owned_workspace']['path'])
    text = b'Synthetic page content'
    (root / 'content.md').write_bytes(text)
    supplement = {'address': record['owned_workspace_id'] + '/file/content.md',
                  'sha256': hashlib.sha256(text).hexdigest()}

    def package(name='manifest.json', **values):
        data = json.dumps({'schema': 'portal-explanation/v1', 'title': 'Synthetic fixed page',
                           'quality': 'medium', 'revision': 1, 'supplement': supplement, **values}).encode()
        (root / name).write_bytes(data)
        return {'address': record['owned_workspace_id'] + '/file/' + name,
                'sha256': hashlib.sha256(data).hexdigest()}

    calls, provisions = [], []

    def set_policy(initiative):
        resident_reporting.update(author, 'newcomer', {'initiative': initiative, 'quality': 'medium'})

    set_policy('off')

    def dispatch(actor, name, args, key=''):
        try:
            result = review.invoke(actor, name, args, key)
        except Exception as exc:
            pytest.fail(f'formal fixture delivery: {type(exc).__name__}: {exc}')
        calls.append((actor, name, args, key, result))
        return result

    def ensure(resident, actor, **kwargs):
        provisions.append((resident, actor, kwargs))
        raise PermissionError('synthetic reviewer provisioning refused')

    reviews = review.ReviewService(root=tmp_path / 'reviews', resources=workspace.service)
    authoring = review.AuthoringService(root=tmp_path / 'authoring', resources=workspace.service,
                                       call=dispatch, ensure=ensure)
    monkeypatch.setattr(review, 'ReviewService', lambda **kwargs: reviews)
    monkeypatch.setattr(review, 'AuthoringService', lambda **kwargs: authoring)
    media = Media(workspace.service, renderer=lambda *a: pytest.fail('authoring must not encode'))
    monkeypatch.setattr(http, 'Media', lambda: media)

    def post(ref, actor='newcomer', quality='medium', **extra):
        with monkeypatch.context() as transport:
            transport.setattr(http.http_responses, '_serve_json', lambda request, status, body: (status, body))
            transport.setattr(http.http_request_body, '_read_bounded_json_object', lambda *a, **kw: {**ref, 'quality': quality, **extra})
            return http._media(SimpleNamespace(command='POST'), urlparse('/api/home-explanation/media'), actor)

    return SimpleNamespace(author=author, store=store, api=ExplanationReports(store), package=package,
                           permissions=permissions, root=root, source=record['owned_workspace_id'],
                           authoring=authoring, reviews=reviews, media=media, post=post, calls=calls,
                           provisions=provisions, workspace=workspace, set_policy=set_policy)


def test_responsibility_read_checks_the_fixed_source_without_dispatch(authoring_case):
    e = authoring_case
    ref = e.package()
    assert explanations.registered_responsible(ref, e.author) == ''
    e.api.register(ref, e.author)
    assert explanations.registered_responsible(ref, e.author) == e.author
    (e.root / 'manifest.json').write_text('{}')
    from management_portal.resources.errors import ResourceVersionConflict
    with pytest.raises(ResourceVersionConflict):
        explanations.registered_responsible(ref, e.author)
    assert not e.calls


def test_medium_user_request_uses_authenticated_fixed_report_creator_once(authoring_case):
    from management_portal.society_service.resident import conversation_stream as resident_conversation_stream
    e = authoring_case
    ref = e.package()
    saved = e.api.register(ref, e.author)
    assert e.store.record(saved['report_id'])['created_by'] == e.author
    assert e.reviews.package_binding(ref['address'], ref['sha256'], 'newcomer') is None
    status, body = e.post(ref)
    assert status == 200
    task = body['media']['authoring']
    assert task['status'] == 'submitted', task
    assert task['subject']['author'] == 'newcomer'
    assert task['subject']['responsible_resident_id'] == e.author
    assert e.provisions == []
    assert len(e.calls) == 1
    actor, name, args, key, receipt = e.calls[0]
    assert (actor, name, args['resident_id']) == ('newcomer', 'DeliverMessage', e.author)
    assert args['business_ref'] == ref['address']
    assert key == 'quality-authoring:' + task['id']
    message = resident_conversation_stream.get_repository().message(e.author, receipt['message_id'])
    payload = json.loads(message['content_parts'][0]['text'])
    assert payload['subject']['quality'] == 'medium'
    assert payload['subject']['ref'] == ref['address']
    assert 'digest' not in payload['subject'] and 'assets' not in payload['subject']
    assert task['subject']['digest'] == ref['sha256']
    assert e.post(ref)[1]['media']['authoring']['id'] == task['id']
    assert len(e.calls) == 1


@pytest.mark.parametrize('registered', [False, True])
def test_package_and_request_claims_cannot_nominate_an_author(authoring_case, registered):
    e = authoring_case
    ref = e.package(author=e.author, responsible_resident_id=e.author,
                    authoring_proof={'resident_id': e.author})
    if registered:
        saved = e.api.register(ref, 'newcomer')
        assert e.store.record(saved['report_id'])['created_by'] == 'newcomer'
    status, body = e.post(ref, responsible_resident_id=e.author, author=e.author)
    assert status == 200
    assert body['media']['authoring']['status'] == 'awaiting_author'
    assert e.calls == [] and e.provisions == []


@pytest.mark.parametrize('bound', [False, True])
def test_report_acl_remains_required_for_responsibility(authoring_case, bound):
    e = authoring_case
    ref = e.package()
    saved = e.api.register(ref, e.author)
    if bound:
        e.api.register(ref, 'newcomer')
    e.permissions.deny('newcomer', saved['report_id'])
    if bound:
        with pytest.raises(PermissionError):
            e.media.start(**ref, actor='newcomer')
    else:
        assert e.media.start(**ref, actor='newcomer')['authoring']['status'] == 'awaiting_author'
    assert e.calls == []


@pytest.mark.parametrize('failure', ['outsider', 'revoked_source', 'changed_bytes', 'deleted_report'])
def test_fixed_sources_and_current_permissions_are_not_bypassed(authoring_case, failure):
    e = authoring_case
    ref = e.package()
    saved = e.api.register(ref, e.author)
    actor = 'newcomer'
    error = PermissionError
    if failure == 'outsider':
        actor = 'outsider'
    elif failure == 'revoked_source':
        e.permissions.deny(actor, e.source)
    elif failure == 'changed_bytes':
        (e.root / 'manifest.json').write_text('{}')
        error = ValueError
    else:
        e.workspace.call('UnregisterResource', {'resource_id': saved['report_id']}, actor=actor).raise_for_error()
        assert e.media.start(**ref, actor=actor)['authoring']['status'] == 'awaiting_author'
        assert not e.calls
        return
    with pytest.raises(error):
        e.media.start(**ref, actor=actor)
    assert not e.calls


def test_candidate_for_another_fixed_package_is_rejected(authoring_case):
    from management_portal.features.home_report.store import EXPLANATIONS
    e = authoring_case
    requested = e.package()
    other = e.package('other.json', title='Different source')
    saved = e.api.register(other, e.author)
    # Model an inconsistent index, not client-authorized provenance. The
    # canonical Report snapshot must still match both address and digest.
    with e.store.writer(saved['report_id']) as writer:
        writer.put(EXPLANATIONS, fields(requested)['origin_key'],
                   {'bindings': [{'report_id': saved['report_id'], 'revision': 1}]})
    with pytest.raises(ValueError, match='固定来源不一致'):
        e.media.start(**requested, actor='newcomer')
    assert not e.calls


def test_authoring_subject_cannot_impersonate_authenticated_requester(authoring_case):
    e = authoring_case
    ref = e.package()
    with pytest.raises(PermissionError, match='当前认证主体'):
        e.authoring.submit({'kind': 'explanation_video', 'ref': ref['address'],
            'version': ref['sha256'], 'digest': ref['sha256'], 'quality': 'medium',
            'author': e.author, 'assets': [ref]}, 'newcomer')
    assert not e.calls


@pytest.mark.parametrize('cancelled', [False, True])
def test_late_registration_preserves_request_identity_and_cancellation(authoring_case, cancelled):
    e = authoring_case
    ref = e.package()
    waiting = e.media.start(**ref, actor='newcomer')['authoring']
    assert waiting['status'] == 'awaiting_author'
    if cancelled:
        e.authoring.cancel(waiting['id'], 'newcomer')
    e.api.register(ref, e.author)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: e.media.start(**ref, actor='newcomer')['authoring'], range(2)))
    assert {result['id'] for result in results} == {waiting['id']}
    assert {result['status'] for result in results} == ({'cancelled'} if cancelled else {'submitted'})
    assert len(e.calls) == (0 if cancelled else 1)


def test_high_still_requires_formal_independent_review_roles(authoring_case):
    e = authoring_case
    ref = e.package()
    e.api.register(ref, e.author)
    with pytest.raises(PermissionError, match='reviewer provisioning refused'):
        e.media.start(**ref, actor='newcomer', quality='high')
    assert e.provisions == [(e.author, 'newcomer', {'kind': 'video', 'reviewer_id': ''})]
    assert e.calls == []


def test_registered_report_rechecks_dependency_acl_before_delivery(authoring_case):
    from management_portal.permission_system.facts import Fact
    from tests.support.workspace_rename_test_support import WID
    e = authoring_case
    data = b'<p>Synthetic dependency</p>'
    (e.workspace.root / 'page.html').write_bytes(data)
    e.permissions.place(Fact('workspace', WID))
    for actor in ('newcomer', e.author):
        e.permissions.grant(actor, WID, '@read')
    ref = e.package(interaction={'address': WID + '/file/page.html',
                                'sha256': hashlib.sha256(data).hexdigest()})
    e.api.register(ref, e.author)
    e.permissions.deny('newcomer', WID)
    with pytest.raises(PermissionError):
        e.media.start(**ref, actor='newcomer')
    assert e.calls == []


@pytest.mark.parametrize('mismatch', ['version', 'assets'])
def test_responsibility_cannot_bind_a_different_source_digest(authoring_case, mismatch):
    e = authoring_case
    ref = e.package()
    e.api.register(ref, e.author)
    other = e.package('other.json', title='Other')
    value = {'kind': 'explanation_video', 'ref': ref['address'], 'version': ref['sha256'],
             'digest': ref['sha256'], 'quality': 'medium', 'author': 'newcomer', 'assets': [ref]}
    value[mismatch] = other['sha256'] if mismatch == 'version' else [other]
    with pytest.raises(ValueError, match='同一固定清单'):
        e.authoring.submit(value, 'newcomer')
    assert not e.calls


def test_authoring_dispatch_still_checks_formal_delivery_permission(authoring_case):
    e = authoring_case
    ref = e.package()
    e.api.register(ref, e.author)
    e.permissions.deny('newcomer', e.author, '@communicate')
    assert not permission_system.allows('newcomer', 'DeliverMessage', {'resident_id': e.author})
    e.authoring.call = review.invoke
    task = e.media.start(**ref, actor='newcomer')['authoring']
    assert task['status'] == 'submission_failed'
    assert 'message_id' not in task
    assert task['attempts'] == 1
    assert not e.provisions


@pytest.mark.parametrize('quality', ['medium', 'high'])
def test_authoring_uses_resource_and_role_permissions_not_prompt_settings(authoring_case, quality):
    e = authoring_case
    ref = e.package()
    e.api.register(ref, e.author)
    # The fixture's off setting covers independence from Prompt configuration;
    # medium delivery and high reviewer provisioning are separate business paths.
    if quality == 'high':
        with pytest.raises(PermissionError, match='synthetic reviewer provisioning refused'):
            e.media.start(**ref, actor='newcomer', quality=quality)
        assert len(e.provisions) == 1 and not e.calls
    else:
        task = e.media.start(**ref, actor='newcomer', quality=quality)['authoring']
        assert task['status'] == 'submitted'
        assert task['subject']['responsible_resident_id'] == e.author
        assert task['requested_by'] == 'newcomer'
        assert len(e.calls) == 1 and not e.provisions


def test_prompt_setting_changes_do_not_mutate_or_replay_existing_authoring(authoring_case):
    e = authoring_case
    ref = e.package()
    e.api.register(ref, e.author)
    task = e.media.start(**ref, actor='newcomer')['authoring']
    path = e.authoring.root / (task['id'] + '.json')
    original = path.read_bytes()
    e.set_policy('high')
    assert e.authoring.read(task['id'], 'newcomer')['id'] == task['id']
    assert e.media.status(**ref, actor='newcomer')['authoring']['id'] == task['id']
    assert e.media.start(**ref, actor='newcomer')['authoring']['id'] == task['id']
    assert path.read_bytes() == original
    assert len(e.calls) == 1 and not e.provisions


def test_retry_preserves_formal_delivery_denial_regardless_of_prompt_setting(authoring_case):
    e = authoring_case
    ref = e.package()
    e.api.register(ref, e.author)
    e.permissions.deny('newcomer', e.author, '@communicate')
    attempted = []
    def dispatch(actor, name, args, key=''):
        attempted.append((actor, name, args['resident_id'], key))
        return review.invoke(actor, name, args, key)
    e.authoring.call = dispatch
    status, body = e.post(ref, message_id='msg_untrusted_body_selector')
    assert status == 200
    task = body['media']['authoring']
    assert task['status'] == 'submission_failed' and task['attempts'] == 1
    again = e.media.start(**ref, actor='newcomer')['authoring']
    assert again['id'] == task['id'] and again['status'] == 'submission_failed'
    assert again['attempts'] == 2 and 'message_id' not in again
    assert attempted == [('newcomer', 'DeliverMessage', e.author, 'quality-authoring:' + task['id'])] * 2
    assert not e.provisions


@pytest.mark.parametrize('denied', ['source', 'report'])
def test_source_and_registered_report_authorization_still_precede_authoring(authoring_case, denied):
    e = authoring_case
    ref = e.package()
    saved = e.api.register(ref, e.author)
    e.api.register(ref, 'newcomer')
    e.permissions.deny('newcomer', e.source if denied == 'source' else saved['report_id'])
    with pytest.raises(PermissionError):
        e.media.start(**ref, actor='newcomer')
    assert not e.authoring.root.exists()
    assert not e.calls and not e.provisions


def test_signed_browser_generates_for_bound_author_and_replays_once(authoring_case, monkeypatch, tmp_path):
    import os
    import re
    import socket
    import threading
    import time
    import uvicorn
    from playwright.sync_api import sync_playwright
    from management_portal.identity.portal_session_auth import PortalSessionAuthority
    from management_portal.web import asgi, web_accounts

    e = authoring_case
    notes = b"Fixed explanation notes."
    (e.root / "notes.md").write_bytes(notes)
    ref = e.package(revision=1, supplement={"address": e.source + "/file/notes.md",
                                           "sha256": hashlib.sha256(notes).hexdigest()})
    report = e.api.register(ref, e.author)
    signing_key = tmp_path / "test-signing-key"
    signing_key.write_bytes(os.urandom(32))
    authority = PortalSessionAuthority(signing_key)
    monkeypatch.setattr(web_accounts, "_session_authority", lambda: authority)

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        origin = f"http://127.0.0.1:{sock.getsockname()[1]}"
        server = uvicorn.Server(uvicorn.Config(asgi.app, lifespan="off", log_level="error", access_log=False))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        try:
            deadline = time.monotonic() + 8
            while not server.started:
                assert time.monotonic() < deadline
                time.sleep(.02)
            with sync_playwright() as playwright, playwright.chromium.launch() as browser:
                context = browser.new_context(locale="zh-CN")
                # Keep the browser on the fixture origin without intercepting every local module and asset.
                external = re.compile(r"^(?!" + re.escape(origin + "/") + r")")
                context.route(external, lambda route: route.abort())
                context.add_cookies([{"url": origin, "name": authority.cookie_name,
                                      "value": authority.issue("newcomer", max_age=600)}])
                page = context.new_page()
                page.set_default_timeout(8000)
                errors, legacy = [], []
                page.on("pageerror", lambda error: errors.append(str(error)))
                page.on("request", lambda request: legacy.append(request.url)
                        if "/api/home-explanation/" in request.url and "/file?" not in request.url else None)
                # The generate action is ready when its signed report has rendered.
                page.goto(f"{origin}/home-report?kind=report&id={report['report_id']}", wait_until="commit")
                generate = page.get_by_role("button", name="生成讲解视频", exact=True)
                try:
                    generate.wait_for(timeout=15000)
                except Exception as error:
                    raise AssertionError((page.url, page.locator("body").inner_text()[:500], errors)) from error
                assert not e.calls
                endpoint = origin + "/api/instructions/execute"
                # The owner commits before the first response is lost in transit.
                # The browser must resolve that call with its original key.
                committed = []
                def lose_first_response(route):
                    body = route.request.post_data_json
                    if body["instruction"] == "StartExplanationMedia" and not committed:
                        response = route.fetch()
                        assert response.ok
                        committed.append((body, response.json()))
                        route.fulfill(status=503, json={"status": "failed", "error": {
                            "code": "instruction.owner_unavailable", "message": "Receipt unavailable",
                            "commit_state": "unknown", "retryable": True}})
                    else:
                        route.continue_()

                page.route(endpoint, lose_first_response)
                with page.expect_response(lambda r: r.url == endpoint and r.status == 200 and
                        r.request.post_data_json["instruction"] == "StartExplanationMedia") as response:
                    generate.click()
                result = response.value.json()
                assert result["status"] == "committed", result
                task = result["result"]["media"]["authoring"]
                assert task["subject"]["author"] == "newcomer"
                assert task["subject"]["responsible_resident_id"] == e.author
                envelope = response.value.request.post_data_json
                assert envelope["arguments"] == {**ref, "quality": "medium"}
                assert envelope["idempotency_key"] and committed[0][0] == envelope
                assert result["replayed"] and not committed[0][1]["replayed"]
                assert result["instruction_id"] == committed[0][1]["instruction_id"]
                assert result["result"] == committed[0][1]["result"]

                def issue(body, *, origin_header=origin):
                    return context.request.post(endpoint, data=body, headers={"Origin": origin_header})

                replay = issue(envelope).json()
                assert replay["replayed"] and replay["result"] == result["result"]
                assert len(e.calls) == 1
                assert issue({**envelope, "arguments": {**ref, "quality": "high"}}).status == 409
                assert issue({**envelope, "arguments": {**ref, "actor": e.author}}).status == 400
                assert issue(envelope, origin_header="http://different.invalid").status == 403
                page.get_by_role("button", name="取消生成", exact=True).click()
                page.get_by_text("视频生成已取消。", exact=True).wait_for()
                assert not errors and not legacy
                e.permissions.deny("newcomer", e.source)
                assert issue(envelope).status == 403
                assert issue({"instruction": "GetExplanationMedia", "arguments": ref}).status == 404
                context.clear_cookies()
                assert issue(envelope).status == 401
        finally:
            server.should_exit = True
            thread.join(8)
