"""Portal access and proxy settings use isolated configuration files.

:module: platform.core
"""
from tests.support.security_http_support import session_request
import importlib
import json
from pathlib import Path
import socket
import subprocess
from types import SimpleNamespace

import pytest


@pytest.fixture
def network(tmp_path, monkeypatch):
    module = importlib.import_module('management_common.portal.network')
    for key in module.PROXY_KEYS:
        monkeypatch.delenv(key, raising=False)
    from tests.support.instance_test_support import write_instance
    root = write_instance(tmp_path / 'instance')
    monkeypatch.setenv('PORTAL_INSTANCE_ROOT', str(root))
    private = root / 'secrets/host'
    private.mkdir(parents=True)
    (private / 'provider-egress.env').write_text('HTTPS_PROXY="http://host-egress.invalid:3128"\nNO_PROXY="example.invalid"\n')
    document = json.loads((root / 'instance.json').read_text())
    document['network']['entry_port'] = 18084
    document['deployments']['release']['web_port'] = 18084
    (root / 'instance.json').write_text(json.dumps(document))
    return module


def configure(network, **entries):
    """Write the network file as the installation's target configuration does."""
    network.config_path().write_text("".join(f'{key}="{value}"\n' for key, value in entries.items()))


def configure_proxy(network, *, http="", https="", all="", no_proxy=""):
    """A saved proxy: the effective variables, with each protocol falling back to ALL_PROXY, and the fields as set."""
    fields = {"HTTP_PROXY": http, "HTTPS_PROXY": https, "ALL_PROXY": all, "NO_PROXY": no_proxy}
    effective = {key: value or (all if key in {"HTTP_PROXY", "HTTPS_PROXY"} else "") for key, value in fields.items()}
    configure(network, **effective, **{key.lower(): value for key, value in effective.items()},
              **{"PORTAL_NETWORK_" + key: value for key, value in fields.items()})


def configure_listener(network, *, bind='127.0.0.1', port=18084):
    path = network.load().root / 'instance.json'
    document = json.loads(path.read_text())
    document['network'].update(bind=bind, entry_port=port)
    document['deployments']['release']['web_port'] = port
    path.write_text(json.dumps(document))


def test_selected_instance_is_local_and_host_egress_is_used(network):
    assert not network.config_path().exists()
    state = network.read_settings()
    assert state['access'] == {'mode': 'local', 'port': 18084, 'urls': ['http://127.0.0.1:18084']}
    assert network.inherited_proxy_environment()['HTTPS_PROXY'] == 'http://host-egress.invalid:3128'
    assert set(network.allowed_networks()) == set(network.LOOPBACK_NETWORKS)


@pytest.mark.parametrize('entries', [{'bind': 'invalid'}, {'port': 1}, {'port': 70000}])
def test_invalid_manifest_network_is_an_error(network, entries):
    configure_listener(network, **entries)
    with pytest.raises(ValueError):
        network.read_settings()


def test_saved_proxy_is_read_back_with_its_source(network):
    configure_proxy(network, http="http://user:p%24ss@proxy.invalid:8080", https="https://[::1]:8443",
                    all="http://fallback.invalid", no_proxy="example.invalid,10.0.0.0/8")
    settings = network.read_settings()
    assert settings["proxy_source"] == "saved"
    assert settings["proxy"] == {"http": "http://user:p%24ss@proxy.invalid:8080", "https": "https://[::1]:8443",
                                 "all": "http://fallback.invalid", "no_proxy": "example.invalid,10.0.0.0/8"}
    assert set(settings) == {"access", "proxy", "proxy_source", "revision"}
    configure_proxy(network)
    env = network.saved_proxy_environment()
    assert env["HTTPS_PROXY"] == env["https_proxy"] == ""
    assert env["HTTP_PROXY"] == env["ALL_PROXY"] == ""


def test_router_applies_manifest_policy_and_invalid_policy_fails_closed(network):
    from management_portal.runtime.portal_deployment_router import PortalRouterServer
    configure_listener(network, bind='0.0.0.0')
    network.initialize_allowed_networks(['10.0.0.0/8'])
    server = PortalRouterServer(('127.0.0.1', 0), None, {}, [], 1, instance_root=network.load().root)
    try:
        assert server.verify_request(None, ('10.1.2.3', 123))
        assert not server.verify_request(None, ('192.168.1.1', 123))
        network.initialize_allowed_networks(['0.0.0.0/0'])
        assert server.verify_request(None, ('192.168.1.1', 123))
        configure_listener(network, bind='127.0.0.1')
        assert not server.verify_request(None, ('192.168.1.1', 123))
        assert server.verify_request(None, ('127.0.0.1', 123))
        (network.load().root / 'instance.json').write_text('{')
        assert not server.verify_request(None, ('192.168.1.1', 123))
        assert server.verify_request(None, ('127.0.0.1', 123))
    finally:
        server.server_close()


def test_router_listener_uses_manifest_port_and_bind(network):
    from management_portal.runtime.portal_deployment_router import _listener_settings
    binds, port, networks = _listener_settings()
    assert binds == ['127.0.0.1'] and port == 18084
    configure_listener(network, bind='0.0.0.0', port=19084)
    binds, port, networks = _listener_settings()
    assert binds == ['0.0.0.0'] and port == 19084
    assert {'0.0.0.0/0', '::/0'} <= {str(item) for item in networks}


def test_admin_http_shows_network_settings_to_administrators_only(network, monkeypatch):
    from management_portal.web import http_admin
    actor = None
    monkeypatch.setattr('management_portal.web.http_responses._serve_json', lambda request, status, value: (status, value))
    monkeypatch.setattr('management_portal.web.http_request_body._read_request_json', lambda _: {})
    monkeypatch.setattr('management_portal.web.web_accounts._PORTAL_ACCESS.user', lambda a: {"category": "portal_admin" if a == 'admin' else "member"})
    admin = http_admin.AdminHttp()
    assert admin.network_get(session_request(actor), None, "admin")[0] == 403
    actor = "ordinary"
    assert admin.network_get(session_request(actor), None, "admin")[0] == 403
    actor = "admin"
    assert admin.network_get(session_request(actor), None, None) == (200, network.read_settings())
    assert any(route.path == "/api/admin/network" and route.method == "POST" for route in admin.routes())


def test_proxy_save_direct_and_restore_preserve_listener_and_other_settings(network):
    path = network.config_path()
    path.write_text('# existing configuration\nUNRELATED="keep"\n')
    access = network.read_settings()['access']
    original_manifest = (network.load().root / 'instance.json').read_bytes()
    proxy = dict(http='http://user:p%24ss@proxy.invalid:8080', https='', all='socks5h://[::1]:1080', no_proxy='localhost,10.0.0.0/8')
    saved = network.update_proxy(proxy, expected_revision=network.read_settings()['revision'])
    assert saved['proxy'] == proxy and saved['proxy_source'] == 'saved'
    assert saved['access'] == access
    assert network.saved_proxy_environment()['HTTPS_PROXY'] == proxy['all']
    assert network._parse(path.read_bytes())['UNRELATED'] == 'keep'
    assert '# existing configuration' in path.read_text()
    assert path.stat().st_mode & 0o777 == 0o600
    direct = network.update_proxy(dict.fromkeys(network.PROXY_FIELDS, ''), expected_revision=saved['revision'])
    assert all(v == '' for v in network.saved_proxy_environment().values())
    inherited = network.update_proxy(None, expected_revision=direct['revision'])
    assert inherited['proxy_source'] == 'environment'
    assert inherited['proxy']['https'] == 'http://host-egress.invalid:3128'
    assert network.saved_proxy_environment() is None
    assert (network.load().root / 'instance.json').read_bytes() == original_manifest


@pytest.mark.parametrize('bad', ['file:///etc/passwd', 'http://', 'http://proxy:99999', 'http://proxy:0',
                                 'http://proxy/path', 'http://proxy?secret', 'http://proxy\nEVIL=1', 3])
def test_invalid_proxy_never_changes_configuration(network, bad):
    before = network.read_settings()
    with pytest.raises(ValueError):
        network.update_proxy(dict(http=bad, https='', all='', no_proxy=''), expected_revision=before['revision'])
    assert network.read_settings() == before
    assert not network.config_path().exists()


def test_proxy_stale_revision_and_failed_replace_keep_previous_values(network, monkeypatch):
    initial = network.read_settings()
    proxy = dict(http='http://new.invalid:8080', https='', all='', no_proxy='')
    saved = network.update_proxy(proxy, expected_revision=initial['revision'])
    with pytest.raises(network.ProxyConflict):
        network.update_proxy(None, expected_revision=initial['revision'])
    def fail(*args):
        raise OSError('disk failed')
    monkeypatch.setattr(network.os, 'replace', fail)
    with pytest.raises(OSError):
        network.update_proxy(None, expected_revision=saved['revision'])
    assert network.read_settings() == saved
    assert not list(network.config_path().parent.glob('.network-*'))


def test_network_save_requires_session_admin_and_rejects_other_settings(network, monkeypatch):
    from management_portal.web.http_admin import AdminHttp
    actor = None
    payload = {'proxy': dict.fromkeys(network.PROXY_FIELDS, ''), 'expected_revision': network.read_settings()['revision']}
    monkeypatch.setattr('management_portal.web.http_responses._serve_json', lambda request, status, value: (status, value))
    monkeypatch.setattr('management_portal.web.http_request_body._read_request_json', lambda _: payload)
    monkeypatch.setattr('management_portal.web.web_accounts._PORTAL_ACCESS.user', lambda a: {"category": "portal_admin" if a == 'admin' else "member"})
    admin = AdminHttp()
    assert admin.network_post(session_request(actor), None, 'admin')[0] == 403
    actor = 'ordinary'
    assert admin.network_post(session_request(actor), None, 'admin')[0] == 403
    actor = 'admin'
    assert admin.network_post(session_request(actor), None, None)[0] == 200
    assert admin.network_post(session_request(actor), None, None)[0] == 409
    payload = {'access': {'mode': 'remote'}}
    assert admin.network_post(session_request(actor), None, None)[0] == 400
    payload = {'proxy': dict(http='http://private:password@', https='', all='', no_proxy=''),
               'expected_revision': network.read_settings()['revision']}
    status, error = admin.network_post(session_request(actor), None, None)
    assert status == 400 and 'password' not in error['error']


def test_changed_port_is_used_by_runtime_registry(network, monkeypatch):
    from management_common.site import registry as site_registry
    with socket.socket() as free:
        free.bind(("127.0.0.1", 0))
        port = free.getsockname()[1]
    configure_listener(network, port=port)
    assert site_registry.get_runtime_config()["portal"]["port"] == port
    assert all(item["entry_port"] == port for item in site_registry.get_module_registry())



def test_native_and_login_use_explicit_proxy_or_direct_without_leaking_credentials(network, monkeypatch, tmp_path):
    from management_portal.execution.accounts import login as account_login
    monkeypatch.setattr(account_login, "account_home", lambda *a: tmp_path / "account")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "do-not-inherit")
    monkeypatch.setenv("HTTPS_PROXY", "http://untrusted.invalid")
    for fields in (None, {"all": "http://new.invalid:8080"}, {}):
        if fields is not None:
            configure_proxy(network, **fields)
        env = account_login.login_environment("codex", "test")
        assert env["CODEX_HOME"] == str(tmp_path / "account")
        assert not network.PROXY_KEYS.intersection(env)
        assert "ANTHROPIC_API_KEY" not in env

    configure_proxy(network, all="http://new.invalid:8080")
    assert network.saved_proxy_environment()["HTTPS_PROXY"] == "http://new.invalid:8080"
    assert network.read_settings()["proxy"]["https"] == "", "the ALL_PROXY fallback is not shown as the HTTPS field"


def test_new_resident_process_uses_saved_proxy_without_changing_identity(network, monkeypatch):
    from management_portal.execution.resident.shell_environment import resident_process_environment
    monkeypatch.setenv("HTTPS_PROXY", "http://old.invalid")
    identity = {"PORTAL_RESIDENT_ID": "resident_123456789abc", "PORTAL_LINEAGE_ID": "lineage_123456789abc"}
    configure_proxy(network, https="http://new.invalid")
    env, actual_identity = resident_process_environment({"resident_environment": identity})
    assert network.saved_proxy_environment()["HTTPS_PROXY"] == "http://new.invalid"
    assert not network.PROXY_KEYS.intersection(env)
    assert actual_identity == identity
    assert all(env[key] == value for key, value in identity.items())
    configure_proxy(network)
    assert not network.PROXY_KEYS.intersection(resident_process_environment({})[0])


def test_management_page_edits_proxy_settings():
    """Portal Management 代理编辑、保存、失败保留与离开保护。

    :module: platform.core
    """
    result = subprocess.run(
        ["node", "--experimental-vm-modules", "--test",
         str(Path(__file__).resolve().parents[1] / "javascript/portal_management_network.cjs")],
        capture_output=True, text=True, timeout=120,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_runtime_readers_share_manifest_but_observe_site_edits(network, monkeypatch):
    from management_common.instance import manifest
    from management_common.site.config import read_site_config
    from management_portal.features.telepus.runtime import setting

    root = manifest.current_instance().root
    site = root / "site.json"
    monkeypatch.delenv(network.PROVIDER_EGRESS_ENV, raising=False)

    def unexpected_validation(*args, **kwargs):
        pytest.fail("Unchanged instance manifest was validated again")

    monkeypatch.setattr(manifest, "validate_core", unexpected_validation)
    for name, mode in [("first", "disabled"), ("second", "inherited")]:
        site.write_text(json.dumps({"site_name": name, "deployment": {
            "proxy_environment": mode, "telepus": {"fixture": name},
        }}))
        assert read_site_config()["site_name"] == name
        assert setting("fixture") == name
        assert network.proxy_environment_disabled() == (mode == "disabled")
