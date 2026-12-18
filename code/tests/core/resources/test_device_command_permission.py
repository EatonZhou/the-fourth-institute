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
    """默认方案恢复“使用设备”节点，全员对“共享”放行；AuthorizeSshHost 免检，凭据增删仍要设备 admin"""
    from management_portal.permission_system.scheme.repository import builtin_documents

    document = builtin_documents()['default']
    nodes = {node['id']: node for node in document['trees']['A']['nodes']}
    assert nodes['@use_device']['parent'] == '@contributor'
    assert document['instructions']['RunDeviceCommand'] == {'a': '@use_device'}
    assert document['instructions']['AuthorizeSshHost'] == {'a': '@free', 'r': '@portal'}
    assert document['instructions']['UpdateDeviceSshCredential'] == {'a': '@admin'}
    rule = next(entry for entry in document['entries'] if entry['a'] == '@use_device')
    assert (rule['effect'], rule['p'], rule['r']) == ('permit', '@principals', '@shared')


def test_every_principal_uses_every_device_until_denied(permissions, run):
    """Resident 与一般用户默认都能在任一设备上执行命令；deny 收回一台设备"""
    permissions.users('member_user')
    service = ResourceService()
    for actor in (ACTOR, 'member_user'):
        for device in (DEVICE, OTHER_DEVICE):
            assert service.run_device_command(device, 'true', actor=actor)['exit_code'] == 0
    assert run.call_count == 4
    permissions.deny(ACTOR, DEVICE, '@use_device')
    with pytest.raises(PermissionError):
        service.run_device_command(DEVICE, 'true', actor=ACTOR)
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
    permissions.deny(ACTOR, DEVICE, '@use_device')
    assert authorize_ssh_host('GPU-A', '', actor=ACTOR) == {'allowed': False, 'device_id': DEVICE}
    assert authorize_ssh_host('elsewhere', '', actor=ACTOR)['allowed']


def test_personal_device_requires_both_owner_and_live_initiator(permissions, run, monkeypatch):
    from management_portal.permission_system import personal_ama, runtime_ports
    from management_common.execution.association import execution_scope
    from management_portal.resources.providers import device
    from management_portal.web import local_terminal_backend as terminal

    permissions.users('alice', 'bob', category='portal_admin')
    records = {DEVICE: {'device_id': DEVICE, 'scope_owner': 'alice', 'use_scope': {'mode': 'personal'},
                        'access_methods': {'ssh': {'host': 'fst', 'port': 23173}}},
               OTHER_DEVICE: {'device_id': OTHER_DEVICE, 'parent_device_id': DEVICE}}
    monkeypatch.setattr(backend.device_store, 'get', records.get)
    monkeypatch.setattr(backend, 'load_device_records', lambda: list(records.values()))
    monkeypatch.setattr(backend, '_resolved_ssh_endpoint', lambda *a: ('127.0.0.1', 22))
    monkeypatch.setattr(personal_ama, 'owner_of', lambda actor: 'alice' if actor == ACTOR else '')
    monkeypatch.setattr(runtime_ports, 'society_facts', lambda: Mock(
        execution_initiator=lambda actor, execution: {'own': 'alice', 'other': 'bob'}.get(execution, '')))
    service = ResourceService()
    second = 'device_cccccccccccc'
    permissions.place(Fact('device', second))
    records[second] = {'device_id': second, 'scope_owner': 'bob', 'use_scope': {'mode': 'personal'},
                       'access_methods': {'ssh': {'host': 'lab-b', 'port': 23001}}}
    for user in ['alice', 'bob']:
        assert device.authorize_ssh_host('127.0.0.1', port=23001, actor=user)['allowed'] is (user == 'bob')
        assert device.authorize_ssh_host('127.0.0.1', port=23173, actor=user)['allowed'] is (user == 'alice')
    for execution in ('other', '', 'expired', 'own'):
        with execution_scope(execution):
            if execution == 'own':
                assert service.run_device_command(DEVICE, 'true', actor=ACTOR)['exit_code'] == 0
            else:
                with pytest.raises(PermissionError):
                    service.run_device_command(DEVICE, 'true', actor=ACTOR)
    with pytest.raises(PermissionError):
        terminal.open_terminal('bob', device_id=DEVICE)
    with pytest.raises(PermissionError):
        service.check_device_ssh(OTHER_DEVICE, actor='bob')
    with pytest.raises(PermissionError):
        service.delete_device_ssh_credential(OTHER_DEVICE, actor='bob')
    records[DEVICE]['use_scope'] = {'mode': 'selected', 'principals': ['bob']}
    service.run_device_command(DEVICE, 'true', actor='bob')
    monkeypatch.setattr(personal_ama, 'owner_of', lambda actor: '')
    with execution_scope('own'):
        assert not device.authorize_ssh_host('fst', actor=ACTOR)['allowed']
        records[DEVICE]['use_scope']['principals'].append(ACTOR)
        assert device.authorize_ssh_host('fst', actor=ACTOR)['allowed']
    with execution_scope('expired'):
        assert not device.authorize_ssh_host('fst', actor=ACTOR)['allowed']
    permissions.deny('bob', DEVICE, '@use_device')
    with pytest.raises(PermissionError):
        service.run_device_command(DEVICE, 'true', actor='bob')
    assert run.call_count == 2


def test_device_scope_write_and_change(permissions):
    from management_portal.resources.providers.device import install_mutation_provider

    permissions.users('alice', 'bob', category='portal_admin')
    permissions.users('member')
    service = ResourceService(index_provider=Mock())
    install_mutation_provider(service)
    registered = service.register('device', {'name': 'private', 'use_scope': {'mode': 'personal'}}, actor='alice')
    rid = registered['resource_id']

    def change(actor, scope):
        return service.update(rid, {'use_scope': scope}, actor=actor)
    assert backend.resolve_device_address(rid, actor='alice')['can_manage_scope']
    assert not backend.resolve_device_address(rid, actor='bob')['in_use_scope']
    for other in ('member', 'bob'):
        with pytest.raises(PermissionError):
            change(other, {'mode': 'all'})
    with pytest.raises(ValueError):
        change('alice', {'mode': 'selected', 'principals': []})
    with pytest.raises(ValueError):
        change('alice', {'mode': 'personal', 'owner': 'bob'})
    with pytest.raises(ValueError):
        change('alice', {'mode': 'selected', 'principals': ['not-a-real-user']})
    assert change('alice', {'mode': 'selected', 'principals': ['member', 'member']})['scope_owner'] == 'alice'
    assert backend.resolve_device_address(rid, actor='member')['in_use_scope']
    assert not backend.resolve_device_address(rid, actor='member')['can_manage_scope']
    change('alice', {'mode': 'all'})
    assert backend.resolve_device_address(rid, actor='bob')['in_use_scope']
    with pytest.raises(PermissionError):
        change('member', {'mode': 'personal'})
