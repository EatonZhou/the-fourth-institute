""":module: security.device-credentials"""
from pathlib import Path
from types import SimpleNamespace
import importlib.util
import subprocess

import pytest

from management_common.instance.manifest import absolute_path

from management_portal.web.views import agent_status_backend as status, disk_capacity_report


def test_local_home_capacity_matches_df_warning_boundary(monkeypatch):
    targets = [{"kind": "ssh", "resource_id": "remote"}, {"kind": "local", "resource_id": "local"}]
    monkeypatch.setattr(status, "_disk_resources", lambda: targets)
    monkeypatch.setattr(disk_capacity_report, "DISK_WARN_USED_PERCENT", 85)
    rows = disk_capacity_report.parse_df_output(
        "/dev/a ext4 1000 840 160 84% /data\n/dev/b ext4 2000 1615 285 85% /\n"
    )
    def collect(target, *, force):
        assert target == targets[1] and not force
        return {**target, "filesystems": rows, "stale": True, "triage": {}}
    monkeypatch.setattr(status, "_collect_disk_status", collect)
    device, = status.get_local_disk_capacity()["devices"]
    assert device["stale"] and "triage" not in device
    assert [(r["mount"], r["status"]) for r in device["filesystems"]] == [("/data", "ok"), ("/", "warn")]
    assert [rows[1][k] for k in ("size_bytes", "used_bytes", "available_bytes")] == [2000, 1615, 285]


def test_configured_disk_targets_used_by_list_and_lookup(monkeypatch):
    target = {"resource_id": "remote_disk", "display_name": "Remote",
              "kind": "ssh", "ssh_host": "test-host", "ssh_config": "/test/ssh",
              "paths": ["/", "/home"]}
    configuration = {"dependencies": {"disk_resources": [target]}}
    monkeypatch.setattr(status, "load", lambda: SimpleNamespace(document=configuration, resolve=absolute_path))
    monkeypatch.setattr(status, "_collect_disk_status", lambda resource, **kwargs: {**resource, "status": "ok"})
    assert status.get_disk_resource_status()["resources"][0]["resource_id"] == "remote_disk"
    assert status.get_disk_resource_status(resource_id="remote_disk")["display_name"] == "Remote"
    status._disk_resources()[0]["paths"].append("/tmp")
    assert target["paths"] == ["/", "/home"]
    configuration["dependencies"]["disk_resources"] = []
    assert status.get_disk_resource_status()["resources"] == []


@pytest.mark.parametrize("targets", [
    {}, [{"resource_id": "one", "kind": "local", "paths": ["relative"]}],
    [{"resource_id": "one", "kind": "ssh", "paths": ["/"], "ssh_host": "-oProxyCommand=bad", "ssh_config": "/ssh"}],
    [{"resource_id": "one", "kind": "local", "paths": ["/"]}] * 2,
])
def test_invalid_disk_targets_rejected(monkeypatch, targets):
    configuration = {"dependencies": {"disk_resources": targets}}
    monkeypatch.setattr(status, "load", lambda: SimpleNamespace(document=configuration, resolve=absolute_path))
    with pytest.raises(ValueError):
        status._disk_resources()


def test_remote_disk_missing_config_does_not_use_another_host_config(monkeypatch):
    monkeypatch.setattr(status.subprocess, "run", lambda *a, **k: pytest.fail("must not connect"))
    with pytest.raises(ValueError, match="SSH config not found"):
        status._run_disk_script({"kind": "ssh", "ssh_host": "test", "ssh_config": "/missing/ssh"}, "df", [])


def test_local_gpu_script_needs_no_ssh_config(monkeypatch, capsys):
    path = (Path(__file__).resolve().parents[3] / 'scripts/thor_gpu_status.py')
    spec = importlib.util.spec_from_file_location("gpu_status_script", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, "parse_args", lambda: SimpleNamespace(
        local=True, ssh_config="/missing/ssh", host="unused", identity_file="", timeout=5, pretty=False))
    calls = []
    def run(command, **kwargs):
        calls.append((command, kwargs))
        return subprocess.CompletedProcess(command, 0, '{"status":"ok","gpu_count":1}', '')
    monkeypatch.setattr(module.subprocess, "run", run)
    assert module.main() == 0
    assert calls[0][0] == [module.sys.executable, "-"]
    assert calls[0][1]["input"] == module.REMOTE_SCRIPT
    assert '"gpu_count": 1' in capsys.readouterr().out


def test_home_drive_checks_resource_visibility_before_collection(monkeypatch):
    from management_portal.resources import google_cloud_devices; from management_portal.web import web_isa
    from management_portal.resources.access import ResourceAccessPolicy

    monkeypatch.setattr(google_cloud_devices, "settings", lambda: {"drive_device_id": "drive"})
    monkeypatch.setattr(ResourceAccessPolicy, "readable_ids", lambda self, ids, actor: set())
    monkeypatch.setattr(status, "get_google_device_status", lambda **kw: pytest.fail("unauthorized quota"))
    monkeypatch.setattr(google_cloud_devices, "active_drive_transfers", lambda: pytest.fail("unauthorized transfers"))
    request = SimpleNamespace(caller="viewer", argument={"kind": "drive_storage"}.get)
    assert web_isa.get_device_status(request) == {"devices": []}


@pytest.mark.parametrize(("actor", "admin", "stale", "show_login"), [
    ("operator", True, True, True), ("viewer", False, True, False),
    ("resident_111111111111", True, True, False), ("operator", True, False, False),
])
def test_home_drive_login_uses_live_permission_and_status(monkeypatch, tmp_path, actor, admin, stale, show_login):
    import shlex
    from management_common.instance import manifest
    from management_portal import permission_system
    from management_portal.resources import google_cloud_devices as drive
    from management_portal.resources.access import ResourceAccessPolicy
    from management_portal.web import web_isa

    config_path = tmp_path / "live login.conf"
    monkeypatch.setattr(manifest, "load", lambda: SimpleNamespace(
        document={"dependencies": {"drive_login_config": str(config_path)}}, resolve=Path))
    monkeypatch.setattr(drive, "settings", lambda: {"drive_device_id": "drive", "drive_login_ssh_host": "ops@storage"})
    monkeypatch.setattr(ResourceAccessPolicy, "readable_ids", lambda self, ids, actor: set(ids))
    monkeypatch.setattr(permission_system, "allows_roles", lambda caller, roles: admin and roles == [("@admin", "drive")])
    monkeypatch.setattr(drive, "active_drive_transfers", lambda: None)

    def collect(*, force_refresh, device_id):
        assert force_refresh and device_id == "drive"
        return [{"device_id": device_id, "stale": stale, "status": "warning" if stale else "online"}]

    monkeypatch.setattr(status, "get_google_device_status", collect)
    request = SimpleNamespace(caller=actor, argument={"kind": "drive_storage", "refresh": True}.get)
    device, = web_isa.get_device_status(request)["devices"]
    assert ("login_command" in device) == show_login
    if show_login:
        ssh = shlex.split(device["login_command"])
        assert ssh[-2] == "ops@storage" and "127.0.0.1:53682:127.0.0.1:53682" in ssh
        assert shlex.split(ssh[-1])[-5:] == ["--config", str(config_path), "config", "reconnect", "colab_drive:"]


def test_disk_triage_reports_registered_hdd_link_into_workspace_below_size_threshold(tmp_path, monkeypatch):
    from management_portal.resources.workspace import store as workspace_store

    area = tmp_path / 'projects'
    a, b = area / 'a' / 'workspace', area / 'b' / 'workspace'
    a.mkdir(parents=True)
    b.mkdir(parents=True)
    (b / 'data').write_text('data')
    hdd = a / 'HDD'
    hdd.mkdir()
    (hdd / 'cross-link').symlink_to(b / 'data')
    (hdd / 'INDEX.md').write_text(f'| 入口 | 目标 |\n| --- | --- |\n| cross-link | {b / "data"} |\n')
    stores = {str(path): {'attributes': {'path': str(path)}, 'status': 'active'} for path in (a, b)}
    monkeypatch.setattr(workspace_store, 'get_workspace_store', lambda: SimpleNamespace(descriptors=lambda: stores))
    result, error = status._disk_triage_large_files({'kind': 'local'}, [str(area)])
    assert not error and result['severity'] == 'warning'
    assert result['items'] == [] and result['link_violation_count'] == 1
    assert result['link_violations'][0]['reason'] == 'hdd_workspace_target'


def test_drive_transfer_rows_keep_only_reported_progress(monkeypatch):
    from management_portal.resources import google_cloud_devices as drive

    monkeypatch.setattr(drive, "_executable", lambda key: "gateway")
    monkeypatch.setattr(drive.subprocess, "run", lambda *args, **kwargs: SimpleNamespace(
        stdout=b'{"transfers":[{"name":"part","direction":"upload","size":-1,"bytes":0,"speed":0},'
               b'{"name":"other","percentage":42}]}'))
    assert drive.active_drive_transfers() == [
        {"name": "part", "bytes": 0, "speed": 0}, {"name": "other", "percentage": 42}]
