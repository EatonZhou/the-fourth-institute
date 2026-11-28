import os
from management_common.disk_accounting import workspace_usage, shared_usage


def test_quota_and_shared_accounting_use_same_link_contract(tmp_path):
    left, right = tmp_path / 'left', tmp_path / 'right'
    left.mkdir(); right.mkdir()
    (left / 'private').write_bytes(b'123')
    (left / 'shared').write_bytes(b'12345')
    os.link(left / 'shared', right / 'shared')
    (left / 'escape').symlink_to(right, target_is_directory=True)
    (left / 'private-alias').symlink_to('private')
    (left / 'data').mkdir()
    (left / 'data' / 'second-alias').symlink_to('../private')
    assert workspace_usage(left)['bytes'] == 3
    assert workspace_usage(right)['bytes'] == 0
    report = shared_usage([left, right, tmp_path])
    assert report['status'] == 'ok'
    assert report['devices'][0]['bytes'] == 5


def test_hdd_registry_is_dependency_and_target_is_not_counted(tmp_path):
    root = tmp_path / 'workspace'; root.mkdir()
    outside = tmp_path / 'weights'; outside.mkdir()
    (outside / 'weight').write_bytes(b'x' * 1000)
    hdd = root / 'HDD'; hdd.mkdir()
    (hdd / 'weight').symlink_to(outside, target_is_directory=True)
    index = hdd / 'INDEX.md'; index.write_text('| 入口 | 目标 | 版本 | 维护人 |\n| --- | --- | --- | --- |\n| weight | host | v1 | maintainer |\n')
    usage = workspace_usage(root)
    assert usage['bytes'] == index.stat().st_size
    assert len(usage['hdd_dependencies']) == 1


def test_missing_scan_scope_is_explicit_error(tmp_path):
    assert workspace_usage(tmp_path / 'missing')['errors']
    assert shared_usage([tmp_path / 'missing'])['status'] == 'unavailable'


def test_shared_warning_on_first_sample_and_recovery_at_five_percent():
    from management_portal.capacity_alerts import advance, policy_with
    def snapshot(minute, percent):
        return {'schema': 'tfi.runtime-capacity.v1', 'observed_at': f'2026-11-28T00:{minute}:00Z',
                'database': {'status': 'unavailable'}, 'execution_queue': {'status': 'unavailable'},
                'disks': {'status': 'ok', 'filesystems': [dict(key='device:1', path='volume', used_percent=30, free_bytes=1)],
                          'shared_dependencies': {'status': 'ok', 'devices': [dict(device=1, percent=percent, bytes=42,
                                              warning=percent > 5, directories=[])], 'errors': []}}}
    dimensions = dict(lineage_id='lineage_test', recipients=['admin'], policy=policy_with())
    state = advance(None, snapshot('01', 5.01), **dimensions)
    assert state['metrics']['shared:1']['level'] == 'warning'
    assert state['outbox'][0]['severity'] == 'warning'
    state = advance(state, snapshot('02', 5), **dimensions)
    assert state['metrics']['shared:1']['level'] == 'normal'
    assert state['outbox'][-1]['severity'] == 'success'


def test_cross_workspace_links_violate_policy_unless_registered_as_hdd(tmp_path):
    left, right = tmp_path / 'left', tmp_path / 'right'
    hdd = left / 'HDD'
    hdd.mkdir(parents=True)
    right.mkdir()
    (left / 'local').write_text('local')
    (right / 'remote').write_text('remote')
    (left / 'any-internal-use').symlink_to('local')
    (left / 'foreign').symlink_to('../right/remote')
    (hdd / 'registered').symlink_to(right / 'remote')
    (hdd / 'not-registered').symlink_to(right / 'remote')
    (hdd / 'wrong-target').symlink_to(right / 'remote')
    (hdd / 'INDEX.md').write_text(
        f'| 链接名 | 类别 | 目标 | 版本 |\n| --- | --- | --- | --- |\n'
        f'| `registered` | 数据 | `{right / "remote"}` | v1 |\n'
        f'| `wrong-target` | 数据 | `{left / "local"}` | v1 |\n')
    report = workspace_usage(left, workspace_roots=[left, right])
    assert {os.path.basename(issue['path']): issue['reason'] for issue in report['link_violations']} == {
        'foreign': 'cross_workspace', 'not-registered': 'cross_workspace', 'wrong-target': 'cross_workspace'}
    assert len(report['hdd_dependencies']) == 2
    assert report['bytes'] == (left / 'local').stat().st_size + (hdd / 'INDEX.md').stat().st_size
