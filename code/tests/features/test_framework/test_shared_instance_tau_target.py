"""TAU targets the selected shared-code instance without old deployment paths.

:module: platform.core
"""
from dataclasses import replace
import json
import subprocess
from types import SimpleNamespace

import pytest

from management_common import service_launch_environment
from management_common.instance import manifest as instance_manifest
from management_portal.features.test_framework import dev_target
from management_portal.features.test_framework.dev_target import DevTargetError, DevTargetVerifier, resolve_test_target
from management_portal.runtime.portal_deployment_registry import PortalDeployment
from tests.support.instance_test_support import select_instance


@pytest.fixture
def development_source(tmp_path, monkeypatch):
    def git(*args):
        return subprocess.check_output(['git', *args], cwd=tmp_path, text=True).strip()

    git('init', '-q', '-b', 'main')
    git('config', 'user.name', 'Test')
    git('config', 'user.email', 'test@example.invalid')
    git('config', 'remote.origin.fetch', '+refs/heads/*:refs/remotes/origin/*')
    git('config', 'branch.main.remote', 'origin')
    git('config', 'branch.main.merge', 'refs/heads/main')
    git('commit', '-qm', 'Web startup source', '--allow-empty')
    launched = git('rev-parse', 'HEAD')
    git('switch', '-qc', 'dev')
    git('commit', '-qm', 'Publication without activation', '--allow-empty')
    git('update-ref', 'refs/remotes/origin/main', 'HEAD')
    code = tmp_path / 'code'
    code.mkdir()
    instance = SimpleNamespace(code_root=lambda deployment: code)
    monkeypatch.setattr(instance_manifest, 'load', lambda: instance)
    monkeypatch.setattr(service_launch_environment, 'active_dev_web_commit', lambda selected: launched)
    target = PortalDeployment.from_payload({
        'id': 'dev', 'kind': 'dev', 'label': 'Dev', 'origin': 'http://127.0.0.1:28401',
        'build_id': 'development',
    })
    return target, code, launched, git


def test_development_uses_local_web_start_despite_later_publication(development_source):
    target, code, launched, git = development_source
    assert git('rev-parse', 'HEAD') != launched
    assert dev_target.expected_build_id(target, code) == 'dev-' + launched[:12]


def test_development_rejects_unpublished_head_and_other_source(development_source):
    target, code, launched, git = development_source
    other = code / 'other'
    other.mkdir()
    with pytest.raises(DevTargetError, match='与实例配置不一致'):
        dev_target.expected_build_id(target, other)
    git('commit', '-qm', 'Local-only Dev work', '--allow-empty')
    with pytest.raises(dev_target.DevBuildMismatch, match='尚未发布') as rejected:
        dev_target.expected_build_id(target, code)
    assert rejected.value.details == {'source_head': git('rev-parse', 'HEAD'),
                                      'published_head': git('rev-parse', 'main@{upstream}')}
    pinned = replace(target, build_id='candidate-123')
    assert dev_target.expected_build_id(pinned, other) == 'candidate-123'
    git('update-ref', 'refs/remotes/origin/main', 'HEAD')
    assert dev_target.expected_build_id(target, code) == 'dev-' + launched[:12]


@pytest.mark.parametrize('active,error', [('', '本机启动版本'), ('a' * 40, '已发布的源码版本')])
def test_development_requires_a_proven_launch(development_source, monkeypatch, active, error):
    target, code, _, _ = development_source
    monkeypatch.setattr(service_launch_environment, 'active_dev_web_commit', lambda instance: active)
    with pytest.raises(DevTargetError, match=error):
        dev_target.expected_build_id(target, code)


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
