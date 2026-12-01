"""TAU targets the selected shared-code instance without old deployment paths.

:module: platform.core
"""
import json

import pytest

from management_portal.features.test_framework import dev_target
from tests.support.instance_test_support import select_instance


def test_development_target_uses_local_source_identity_without_trusting_health(monkeypatch,tmp_path):
    from management_portal.runtime.portal_deployment_registry import PortalDeployment
    target=PortalDeployment.from_payload({'id':'dev','kind':'dev','label':'Dev','origin':'http://127.0.0.1:28401','build_id':'development'})
    monkeypatch.setattr(dev_target.subprocess,'check_output',lambda *a,**kw:'a'*40)
    assert dev_target.expected_build_id(target,tmp_path)=='dev-'+'a'*12
    from dataclasses import replace
    pinned=replace(target,build_id='candidate-123')
    assert dev_target.expected_build_id(pinned,tmp_path)=='candidate-123'


def test_development_static_successor_uses_verified_activation_but_backend_successor_does_not(monkeypatch,tmp_path):
    from types import SimpleNamespace
    from management_common.instance import manifest as instance_manifest
    from management_portal.runtime.portal_deployment_registry import PortalDeployment
    root=tmp_path/'instance';(root/'runtime').mkdir(parents=True)
    activated='a'*40;head='b'*40
    (root/'runtime/development-activation.json').write_text(json.dumps({'ok':True,'commit':activated,'components':['dev-web']}))
    monkeypatch.setattr(instance_manifest,'load',lambda:SimpleNamespace(root=root,code_root=lambda _:tmp_path/'code'))
    changes=['code/management_portal/static/template_workshop.css']
    def git(arguments,**options):
        if arguments[1]=='rev-parse':return head
        if arguments[1]=='merge-base':return b''
        return '\0'.join(changes)+'\0'
    monkeypatch.setattr(dev_target.subprocess,'check_output',git)
    target=PortalDeployment.from_payload({'id':'dev','kind':'dev','label':'Dev','origin':'http://127.0.0.1:28401','build_id':'development'})
    assert dev_target.expected_build_id(target,tmp_path)=='dev-'+activated[:12]
    changes[:]=['code/management_portal/society_service/family/tasks.py']
    assert dev_target.expected_build_id(target,tmp_path)=='dev-'+head[:12]

def test_current_published_successor_keeps_last_dev_web_build(monkeypatch, tmp_path):
    """发布未重启 Dev Web 时沿用其已证版本，未发布或失败时拒绝这一回退。"""
    from types import SimpleNamespace
    from management_common.instance import manifest as instance_manifest
    from management_portal.runtime.portal_deployment_registry import PortalDeployment

    root = tmp_path / 'instance'
    runtime = root / 'runtime'
    runtime.mkdir(parents=True)
    code = tmp_path / 'code'
    head, web, later = 'b' * 40, 'a' * 40, 'c' * 40
    monkeypatch.setattr(instance_manifest, 'load', lambda: SimpleNamespace(root=root, code_root=lambda _: code))
    monkeypatch.setattr(dev_target.subprocess, 'check_output',
                        lambda argv, **_: head if argv[1] == 'rev-parse' else b'')
    target = PortalDeployment.from_payload({'id': 'dev', 'kind': 'dev', 'label': 'Dev',
                                            'origin': 'http://127.0.0.1:28401', 'build_id': 'development'})

    def receipt(digit, commit, components, ok=True):
        import os
        path = runtime / f'tfi-pair-publish-{digit * 32}-result.json'
        path.write_text(json.dumps({'ok': ok, 'commit': commit, 'components': components,
                                    'health': {'dev': {'ok': ok}}}))
        os.utime(path, (int(digit), int(digit)))

    receipt('1', web, ['dev-web'])
    assert dev_target.expected_build_id(target, code) == 'dev-' + head[:12]
    receipt('2', head, ['society'])
    assert dev_target.expected_build_id(target, code) == 'dev-' + web[:12]
    receipt('3', later, ['dev-web'], ok=False)
    assert dev_target.expected_build_id(target, code) == 'dev-' + head[:12]


from management_portal.features.test_framework.dev_target import DevTargetError, DevTargetVerifier, resolve_test_target


@pytest.mark.parametrize("schema_label", [{}, {"schema": "different-format-label"}])
def test_explicit_release_target_verifies_identity_build_and_actor(tmp_path, monkeypatch, schema_label):
    select_instance(monkeypatch, tmp_path / 'instance')
    target_file = dev_target.test_target_file()
    target_file.parent.mkdir(parents=True, exist_ok=True)
    target = {**schema_label, 'deployment': {
        'id': 'release', 'kind': 'release', 'label': 'Test instance',
        'origin': 'http://127.0.0.1:28399', 'build_id': 'candidate-123',
    }}
    target_file.write_text(json.dumps(target))
    assert resolve_test_target().deployment_id == 'release'
    storage = tmp_path / 'storage.json'
    storage.write_text(json.dumps({'cookies': [{'name': 'session', 'value': 'test-only', 'domain': '127.0.0.1'}]}))
    replies = {
        '/api/health': {'deployment': 'release', 'build_id': 'candidate-123'},
        '/development?view=test': {},
        '/development/native-views?view=test': {'html': '<section id="wallTestView" data-test-workbench-version="observed-label"></section>'},
        '/api/me': {'username': 'test-actor', 'portal_deployment': 'release', 'build_id': 'candidate-123'},
    }
    def get(url, headers):
        path = '/' + url.split('/', 3)[-1]
        if path != '/api/health':
            assert headers['Cookie'] == 'session=test-only'
        return json.dumps(replies[path]).encode()
    verifier = DevTargetVerifier(http_get=get)
    verified = verifier.verify(storage)
    assert verified.actual_build_id == 'candidate-123'
    assert verified.page_fingerprint == 'observed-label'
    replies['/development/native-views?view=test'] = {'html': '<section id="wallTestView"></section>'}
    assert verifier.verify(storage).page_fingerprint == ''
    replies['/api/health']['deployment'] = 'other'
    with pytest.raises(DevTargetError):
        verifier.verify(storage)
    replies['/api/health']['deployment'] = 'release'
    replies['/api/me']['username'] = 'unrelated-user'
    with pytest.raises(DevTargetError):
        verifier.verify(storage)


@pytest.mark.parametrize('deployment', [
    {},
    {'id': 'release', 'kind': 'release', 'label': 'Test', 'origin': 'http://127.0.0.1:28399'},
    {'id': 'release', 'kind': 'release', 'label': 'Test', 'origin': 'http://192.0.2.1:28399', 'build_id': 'candidate'},
])
def test_incomplete_or_nonlocal_target_is_rejected(tmp_path, deployment):
    path = tmp_path / 'target.json'
    path.write_text(json.dumps({'schema': 'tfi.portal-test-target.v1', 'deployment': deployment}))
    with pytest.raises(DevTargetError):
        resolve_test_target(path)


def test_absent_target_does_not_fall_back_to_old_dev(tmp_path, monkeypatch):
    select_instance(monkeypatch, tmp_path / 'instance')
    with pytest.raises(DevTargetError) as caught:
        DevTargetVerifier().verify(tmp_path / 'absent-storage.json')
    assert caught.value.details['target_file'] == str(dev_target.test_target_file())


def test_tau_executor_retains_instance_browser_installation(monkeypatch, tmp_path):
    """TAU 子进程使用实例的浏览器目录，普通隔离测试不继承这些运行态设置"""
    from management_portal.features.test_framework.executor import unit_environment
    monkeypatch.setenv('HOME', str(tmp_path / 'instance-home'))
    monkeypatch.setenv('PLAYWRIGHT_BROWSERS_PATH', str(tmp_path / 'browsers'))
    monkeypatch.setenv('SECRET_TOKEN', 'never-forward')
    tau = unit_environment(tau=True)
    assert tau['HOME'] == str(tmp_path / 'instance-home')
    assert tau['PLAYWRIGHT_BROWSERS_PATH'] == str(tmp_path / 'browsers')
    assert 'SECRET_TOKEN' not in tau
    local = unit_environment(tau=False)
    assert 'HOME' not in local
    assert local['PLAYWRIGHT_BROWSERS_PATH'] == str(tmp_path / 'browsers')


@pytest.mark.parametrize('origin,valid', [
    ('http://127.0.0.1:28399', True), ('http://[::1]:28399', True),
    ('http://127.example.invalid:28399', False), ('http://user:secret@127.0.0.1:28399', False),
    ('http://192.0.2.1:28399', False), ('http://127.0.0.1:28399/path', False),
])
def test_python_and_browser_target_reject_nonlocal_or_credential_urls(tmp_path, origin, valid):
    """Python 与浏览器目标均拒绝伪回环主机、凭据 URL 和非根路径"""
    import os
    import subprocess
    from pathlib import Path
    path = tmp_path / 'target.json'
    path.write_text(json.dumps({'schema': 'tfi.portal-test-target.v1', 'deployment': {
        'id':'release', 'kind':'release', 'label':'Target', 'origin':origin, 'build_id':'candidate'}}))
    if valid:
        assert resolve_test_target(path).deployment_id == 'release'
    else:
        with pytest.raises(DevTargetError):
            resolve_test_target(path)
    module = (Path(__file__).resolve().parents[3] / 'management_portal/features/test_framework/dev_target.js')
    result = subprocess.run(['node', '-e', "require(process.argv[1]).resolveTestTarget()", str(module)],
        env={**os.environ, 'PORTAL_TEST_TARGET_FILE': str(path)}, capture_output=True, text=True)
    assert (result.returncode == 0) is valid, result.stderr
