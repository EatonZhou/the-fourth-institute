"""RunDeviceCommand is judged by the permission scheme (decision_600ae27b0538, decision_d397f2d99f89).

The default scheme lets every principal use every device through the "使用设备"
A node, so the check stays silent until a deny entry withdraws a device.  A
Resident's own ``ssh`` asks the same question through AuthorizeSshHost;
saving or deleting the device's SSH credential still needs its admin.


:module: security.device-credentials
"""
from unittest.mock import Mock

import pytest

from management_portal.resources import device_identity_backend as backend; from management_portal import permission_system
from management_portal.resources.service import ResourceService
from tests.support.permission_test_support import permissions, Fact  # noqa: F401

DEVICE = 'device_0123456789ab'
OTHER_DEVICE = 'device_ba9876543210'
ACTOR = 'resident_0123456789ab'
LINEAGE = 'lineage_0123456789ab'


@pytest.fixture
def run(monkeypatch, permissions):
    permissions.place(Fact('project', 'Other'), Fact('lineage', LINEAGE, {'project': 'Other'}),
                      Fact('resident', ACTOR, {'lineage': LINEAGE}), Fact('device', DEVICE), Fact('device', OTHER_DEVICE))
    monkeypatch.setattr(backend, 'effective_ssh_access', lambda rid: {'via_resource_id': rid})
    run = Mock(return_value={'exit_code': 0, 'output': '', 'truncated': False})
    monkeypatch.setattr(backend, 'run_device_ssh', run)
    return run


def test_scheme_declares_use_device_for_everyone(permissions):
    """默认方案用设备分类的完整授权覆盖使用动作；AuthorizeSshHost 免检，凭据增删仍要设备 admin"""
    from management_portal.permission_system.scheme.repository import builtin_documents

    document = builtin_documents()['default']
    nodes = {node['id']: node for node in document['trees']['A']['nodes']}
    assert nodes['@use']['parent'] == '@full'
    assert document['instructions']['RunDeviceCommand'] == {'a': '@use'}
    assert document['instructions']['AuthorizeSshHost'] == {'a': '@free', 'r': '@portal'}
    assert document['instructions']['UpdateDeviceSshCredential'] == {'a': '@manage'}
    rule = next(entry for entry in document['entries'] if entry['id'] == 'manage_devices')
    assert (rule['effect'], rule['p'], rule['r'], rule['a']) == ('permit', '@principals', '@devices', '@full')


def test_every_principal_uses_every_device_until_denied(permissions, run):
    """Resident 与一般用户默认都能在任一设备上执行命令；deny 收回一台设备"""
    permissions.users('member_user')
    service = ResourceService()
    for actor in (ACTOR, 'member_user'):
        for device in (DEVICE, OTHER_DEVICE):
            assert service.run_device_command(device, 'true', actor=actor)['exit_code'] == 0
    assert run.call_count == 4
    permissions.deny(ACTOR, DEVICE, '@use')
    with pytest.raises(PermissionError):
        service.run_device_command(DEVICE, 'true', actor=ACTOR)
    permissions.deny(ACTOR, DEVICE, '@manage')
    for instruction in ('UpdateDeviceSshCredential', 'DeleteDeviceSshCredential'):
        assert not permission_system.allows(ACTOR, instruction, {'resource_id': DEVICE})


def test_ssh_host_is_judged_by_the_device_it_names(permissions, run, monkeypatch):
    """AuthorizeSshHost 按 ssh 别名或其解析出的主机名找到设备再判定；未登记的目标放行"""
    from management_portal.resources.providers.device import authorize_ssh_host

    monkeypatch.setattr(backend, 'load_device_records', lambda: [
        {'device_id': DEVICE, 'access_methods': {'ssh': {'host': 'gpu-a', 'config_path': ''}}},
        {'device_id': OTHER_DEVICE, 'access_methods': {}},
    ])
    monkeypatch.setattr(backend, '_resolved_ssh_endpoint', lambda alias, config: ('10.0.0.5', 22))
    assert authorize_ssh_host('gpu-a', '10.0.0.5', actor=ACTOR) == {'allowed': True, 'device_id': DEVICE}
    assert authorize_ssh_host('user@x', '10.0.0.5', actor=ACTOR)['device_id'] == DEVICE
    assert authorize_ssh_host('elsewhere', 'example.org', actor=ACTOR) == {'allowed': True, 'device_id': ''}
    permissions.deny(ACTOR, DEVICE, '@use')
    assert authorize_ssh_host('GPU-A', '', actor=ACTOR) == {'allowed': False, 'device_id': DEVICE}
    assert authorize_ssh_host('elsewhere', '', actor=ACTOR)['allowed']


@pytest.mark.parametrize("execution", ["", "mailbox", "autonomous"])
def test_device_permission_independent_of_initiator(permissions, run, monkeypatch, execution):
    from management_common.execution.association import execution_scope
    from management_portal.resources.providers.device import authorize_ssh_host

    monkeypatch.setattr(permission_system, "on_behalf_of", lambda *_: pytest.fail("unexpected origin check"))
    monkeypatch.setattr(backend, "devices_for_ssh_names", lambda *_: [DEVICE])
    monkeypatch.setattr(backend, "test_ssh_connection", lambda *a, **kw: {"reachable": True})
    service = ResourceService()
    with execution_scope(execution):
        assert authorize_ssh_host("lab", actor=ACTOR)["allowed"]
        assert service.run_device_command(DEVICE, "true", actor=ACTOR)["exit_code"] == 0
        assert service.check_device_ssh(DEVICE, actor=ACTOR)["ok"]
        permissions.deny(ACTOR, DEVICE, "@use")
        assert not authorize_ssh_host("lab", actor=ACTOR)["allowed"]
        with pytest.raises(PermissionError):
            service.run_device_command(DEVICE, "true", actor=ACTOR)
    run.assert_called_once_with(DEVICE, "true")


def test_legacy_device_metadata_cannot_restrict_or_grant_access(permissions, run, monkeypatch):
    permissions.users("alice", category="portal_admin")
    record = {"schema": backend.REGISTRY_SCHEMA, "device_id": DEVICE, "name": "lab",
              "device_kind": "device", "scope_owner": "unrelated",
              "use_scope": {"mode": "selected", "principals": ["somebody"]},
              "access_methods": {"ssh": {"host": "lab"}}}
    normalized = backend._normalize_record(record, DEVICE)
    assert {"use_scope", "scope_owner"}.isdisjoint(normalized)
    monkeypatch.setattr(backend, "load_device_records", lambda: [normalized])
    permissions.deny(ACTOR, DEVICE, "@manage")
    result = backend.resolve_device_address(DEVICE, actor=ACTOR)
    assert {"in_use_scope", "can_manage_scope"}.isdisjoint(result)
    assert result["access_methods"]["ssh"]["can_open_terminal"]
    assert not result["access_methods"]["ssh"]["can_manage_credential"]
    assert backend.resolve_device_address(DEVICE, actor="alice")["access_methods"]["ssh"]["can_manage_credential"]
    permissions.deny(ACTOR, DEVICE, "@use")
    assert not backend.resolve_device_address(DEVICE, actor=ACTOR)["access_methods"]["ssh"]["can_open_terminal"]
    with pytest.raises(ValueError):
        backend.register_device({"name": "lab", "use_scope": {"mode": "personal"}})
    with pytest.raises(ValueError):
        backend.update_device(DEVICE, {"use_scope": {"mode": "all"}})


def test_device_terminal_rechecks_requested_target_on_restart(permissions, run, monkeypatch):
    from management_portal.web import local_terminal_backend as terminal

    permissions.users("member")
    monkeypatch.setattr(terminal, "_SESSIONS", {})
    monkeypatch.setattr(backend, "managed_ssh_profile", lambda *_: None)
    monkeypatch.setattr(backend, "effective_ssh_access", lambda *_: {"via_resource_id": OTHER_DEVICE, "host": "lab"})
    monkeypatch.setattr(backend, "read_device_ssh_password", lambda *_: "")
    monkeypatch.setattr(terminal, "_public_state", lambda session: {"session_id": session.session_id})
    monkeypatch.setattr(terminal, "_cleanup_locked", lambda: None)
    monkeypatch.setattr(terminal, "_close_session", lambda _: None)
    spawn = Mock(side_effect=[Mock(session_id=s, actor="member", cwd="/") for s in ("first", "second")])
    monkeypatch.setattr(terminal, "_spawn_process", spawn)
    terminal.open_terminal("member", device_id=DEVICE)
    assert terminal.control_terminal("member", "first", "restart")["session_id"] == "second"
    permissions.deny("member", DEVICE, "@use")
    with pytest.raises(KeyError, match="terminal session not found"):
        terminal.control_terminal("member", "second", "restart")
    with pytest.raises(PermissionError):
        terminal.open_terminal("member", device_id=DEVICE)
    assert "second" in terminal._SESSIONS
    assert spawn.call_count == 2


def test_ssh_matches_port_and_checks_all_matching_devices(permissions, run, monkeypatch):
    from management_portal.resources.providers.device import authorize_ssh_host

    monkeypatch.setattr(backend, "load_device_records", lambda: [
        {"device_id": DEVICE, "access_methods": {"ssh": {"host": "gpu-a", "port": 23173}}},
        {"device_id": OTHER_DEVICE, "access_methods": {"ssh": {"host": "gpu-b", "port": 23001}}},
    ])
    monkeypatch.setattr(backend, "_resolved_ssh_endpoint", lambda *_: ("127.0.0.1", 22))
    permissions.deny(ACTOR, DEVICE, "@use")
    assert authorize_ssh_host("127.0.0.1", actor=ACTOR, port=23001) == {
        "allowed": True, "device_id": OTHER_DEVICE}
    assert not authorize_ssh_host("127.0.0.1", actor=ACTOR, port=23173)["allowed"]
    assert not authorize_ssh_host("127.0.0.1", actor=ACTOR)["allowed"]
