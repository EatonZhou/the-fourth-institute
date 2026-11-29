"""RunDeviceCommand is judged by the permission scheme (decision_600ae27b0538, decision_d397f2d99f89).

SSH to a device is not a permission operation: the default scheme exempts
RunDeviceCommand, so every Resident and User runs commands on every device;
saving or deleting the device's SSH credential still needs its admin.


:module: security.device-credentials
"""
from unittest.mock import Mock

import pytest

from management_portal import device_identity_backend as backend, permission_system
from management_portal.resources.service import ResourceService
from tests.cases.permission_test_support import permissions, Fact  # noqa: F401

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


def test_scheme_exempts_device_commands(permissions):
    """默认方案中 RunDeviceCommand 免检，不再有“使用设备”节点；凭据增删仍要设备 admin"""
    from management_portal.permission_system.scheme.repository import builtin_documents

    document = builtin_documents()['default']
    assert '@use_device' not in {node['id'] for node in document['trees']['A']['nodes']}
    assert document['instructions']['RunDeviceCommand'] == {'a': '@free'}
    assert document['instructions']['CheckDeviceSsh'] == {'a': '@viewer'}
    assert document['instructions']['UpdateDeviceSshCredential'] == {'a': '@admin'}
    assert document['instructions']['DeleteDeviceSshCredential'] == {'a': '@admin'}


def test_every_principal_uses_every_device(permissions, run):
    """Resident 与一般用户都能在任一设备上执行命令，但不能保存或删除 SSH 凭据"""
    permissions.users('member_user')
    service = ResourceService()
    for actor in (ACTOR, 'member_user'):
        for device in (DEVICE, OTHER_DEVICE):
            assert service.run_device_command(device, 'true', actor=actor)['exit_code'] == 0
            assert permission_system.allows(actor, 'RunDeviceCommand', {'resource_id': device})
    assert run.call_count == 4
    for instruction in ('UpdateDeviceSshCredential', 'DeleteDeviceSshCredential'):
        assert not permission_system.allows(ACTOR, instruction, {'resource_id': DEVICE})
