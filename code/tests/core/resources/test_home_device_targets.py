""":module: security.device-credentials"""
from pathlib import Path
from types import SimpleNamespace
import importlib.util
import subprocess

import pytest

from management_common.instance.manifest import absolute_path

from management_portal.web.views import agent_status_backend as status, disk_capacity_report


@pytest.mark.parametrize("kind", [None, "empty", "local", "ssh"])
@pytest.mark.parametrize("drive", ["absent", "private", "visible", "offline"])
def test_home_binds_only_configured_storage(monkeypatch, kind, drive):
    from management_portal.resources import google_cloud_devices
    from management_portal.resources.access import ResourceAccessPolicy
    from management_portal.web import http_portal_pages as pages

    dependencies = {}
    if kind:
        target = dict(resource_id="disk1", display_name="Disk", kind=kind, paths=["/disk-fixture"])
        if kind == "ssh":
            target.update(ssh_host="remote", ssh_config="/test/ssh")
        dependencies["disk_resources"] = [] if kind == "empty" else [target]
    monkeypatch.setattr(status, "load", lambda: SimpleNamespace(
        document={"dependencies": dependencies}, resolve=absolute_path))
    monkeypatch.setattr(google_cloud_devices, "settings",
                        lambda: {} if drive == "absent" else {"drive_device_id": "drive1"})
    reads = []

    def allowed(self, ids, *, actor):
        reads.append((ids, actor))
        if drive == "offline":
            raise TimeoutError()
        return set(ids) if drive == "visible" else set()

    monkeypatch.setattr(ResourceAccessPolicy, "readable_ids", allowed)
    monkeypatch.setattr(status, "_collect_disk_status", lambda *a, **k: pytest.fail("unexpected disk probe"))
    template = (pages.frontend_assets.ROOT / "web/templates/index.html").read_bytes()
    result = pages._home_storage(template, "viewer")
    has_disk = kind in ("local", "ssh")
    assert (b'storage-resources' in result) == (has_disk or drive == "visible")
    assert (b'data-home-drive' in result) == (drive == "visible")
    assert (b'data-home-disks' in result) == has_disk
    assert (b'homeDiskWarning' in result) == (kind == "local")
    assert b'/disk-fixture' not in result and b'drive1' not in result
    assert reads == ([] if drive == "absent" else [(["drive1"], "viewer")])
    if not has_disk:
        assert status.get_local_disk_capacity() == {"devices": []}
        assert status.get_disk_resource_status()["resources"] == []


def test_local_home_capacity_matches_df_warning_boundary(monkeypatch):
    targets = [{"kind": "ssh", "resource_id": "remote"}, {"kind": "local", "resource_id": "local"}]
    monkeypatch.setattr(status, "disk_resources", lambda: targets)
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
    status.disk_resources()[0]["paths"].append("/tmp")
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
        status.disk_resources()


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
    monkeypatch.setattr(drive, "settings", lambda: {"drive_device_id": "drive"})
    monkeypatch.setattr(ResourceAccessPolicy, "readable_ids", lambda self, ids, actor: set(ids))
    monkeypatch.setattr(permission_system, "allows_roles", lambda caller, roles: admin and roles == [("@admin", "drive")])
    monkeypatch.setattr(drive, "active_drive_transfers", lambda: None)

    def collect(*, force_refresh, device_id, include_transfers):
        assert force_refresh and include_transfers and device_id == "drive"
        return [{"device_id": device_id, "stale": stale, "status": "warning" if stale else "online"}]

    monkeypatch.setattr(status, "get_google_device_status", collect)
    request = SimpleNamespace(caller=actor, argument={"kind": "drive_storage", "refresh": True}.get)
    device, = web_isa.get_device_status(request)["devices"]
    assert ("login_command" in device) == show_login
    if show_login:
        assert shlex.split(device["login_command"]) == [
            "sudo", "-H", "/usr/bin/flock", "-w", "120", str(config_path.with_name("access-token.lock")),
            "/usr/bin/rclone", "--config", str(config_path), "config", "reconnect", "colab_drive:",
        ]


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


def test_blocked_cloud_collection_returns_loading_and_keeps_transfer_details_scoped(monkeypatch):
    from threading import Event
    from management_portal.resources import google_cloud_devices

    started, release, ready = Event(), Event(), Event()
    calls = []

    def collect(config, kind):
        calls.append(kind)
        started.set()
        assert release.wait(2)
        return {"storage_free_bytes": 123}

    cache = status.ProjectionCache(60, on_ready=lambda key: ready.set())
    monkeypatch.setattr(status, "_CLOUD_STATUS", cache)
    monkeypatch.setattr(google_cloud_devices, "settings", lambda: {"drive_device_id": "drive"})
    monkeypatch.setattr(google_cloud_devices, "read_status", collect)
    monkeypatch.setattr(google_cloud_devices, "active_drive_transfers", lambda: [{"name": "private"}])
    try:
        assert status.get_google_device_status(include_transfers=True)[0]["status"] == "loading"
        assert started.wait(1)
        assert status.get_google_device_status(include_transfers=True, force_refresh=True)[0]["refreshing"]
    finally:
        release.set()
    assert ready.wait(1)
    assert status.get_google_device_status(include_transfers=True)[0]["transfers"] == [{"name": "private"}]
    assert calls == ["google_drive"]
    ready.clear()
    assert "transfers" not in status.get_google_device_status()[0]
    assert ready.wait(1)
    assert "transfers" not in status.get_google_device_status()[0]


def test_gpu_refresh_returns_published_status_before_probe_finishes(monkeypatch):
    from threading import Event

    release, published = Event(), Event()
    server = {"device_id": "server"}
    old = {"status": "ok", "available_gpu_count": 1, "updated_at": status.utc_now_iso()}
    new = {"status": "ok", "available_gpu_count": 2}

    def probe(*args, **kwargs):
        assert release.wait(2)
        return new

    stored = []
    monkeypatch.setattr(status.device_identity_backend, "cached_gpu_server_status", lambda key: old)
    monkeypatch.setattr(status.device_identity_backend, "store_gpu_server_status", lambda key, data: stored.append(data))
    monkeypatch.setattr(status, "_normalize_gpu_observation", lambda payload, *a, **kw: payload)
    monkeypatch.setattr(status, "_read_gpu_status_direct", probe)
    monkeypatch.setattr(status, "_notify_home_snapshot", lambda kind: published.set())
    try:
        for force in (True, False):
            current = status._collect_gpu_status(server, force=force, records=[])
            assert current["refreshing"] and current["available_gpu_count"] == 1
            assert current["updated_at"] == old["updated_at"]
    finally:
        release.set()
    assert published.wait(1)
    assert stored == [new]


def test_physical_disk_capacity_returns_loading_then_filters_published_host_sample(monkeypatch, tmp_path):
    from threading import Event
    release, published = Event(), Event()
    target = {"resource_id": "nas", "display_name": "NAS", "kind": "ssh"}
    calls = []

    def probe(resource):
        calls.append(resource)
        assert release.wait(3)
        return {"resource_id": "nas", "status": "ok", "filesystems": [{"medium": "SSD"}, {"medium": "HDD"}]}

    monkeypatch.setattr(status, "STATUS_CACHE_PATH", tmp_path / "status.json")
    monkeypatch.setattr(status, "disk_resources", lambda: [target])
    monkeypatch.setattr(status, "_probe_physical_capacity", probe)
    monkeypatch.setattr(status, "_notify_home_snapshot", lambda kind: published.set())
    try:
        assert status.get_physical_disk_capacity()["devices"][0]["status"] == "loading"
        assert status.get_physical_disk_capacity(ssd_only=True)["devices"][0]["filesystems"] == []
    finally:
        release.set()
    assert published.wait(3)
    assert status.get_physical_disk_capacity(ssd_only=True)["devices"][0]["filesystems"] == [{"medium": "SSD"}]
    assert len(status.get_physical_disk_capacity()["devices"][0]["filesystems"]) == 2
    assert calls == [target]


@pytest.mark.parametrize("initial", ["expired", "missing", "no_time", "invalid_time", "changed_device"])
def test_gpu_read_refreshes_only_due_servers_and_never_advertises_old_idle_cards(monkeypatch, initial):
    """过期、缺失及设备变化触发单次采集。读数到达前旧卡不计入可用数。"""
    from threading import Event

    a, b = ("device_" + c * 12 for c in "ab")
    servers = [{"device_id": sid, "device_kind": "gpu_server", "monitor": {"expected_gpu_count": 1}}
               for sid in (a, b)]
    cards = [{"device_id": "device_" + c * 12, "device_kind": "gpu",
              "parent_device_id": sid, "gpu_index": 0, "gpu_uuid": c}
             for c, sid in zip("cd", (a, b))]
    now = "2026-12-16T04:50:00Z"
    before = "2026-12-16T01:03:18Z"
    def sample(uuid, when, util):
        return dict(status="ok", updated_at=when, gpus=[dict(index=0, uuid=uuid, gpu_util_percent=util,
                                                            memory_total_mb=80000, memory_used_mb=13, compute_processes=[])])
    cache = {a: sample("c", before, 0), b: sample("d", now, 0)}
    if initial == "missing":
        del cache[a]
    elif initial == "no_time":
        del cache[a]["updated_at"]
    elif initial == "invalid_time":
        cache[a]["updated_at"] = "bad"
    elif initial == "changed_device":
        cache[a] = sample("other-card", now, 0)
    calls = []
    release, done = Event(), Event()
    monkeypatch.setattr(status, "_gpu_devices", lambda: servers + cards)
    monkeypatch.setattr(status, "GPU_STATUS_CACHE_SECONDS", 60)
    monkeypatch.setattr(status, "_now_ts", lambda: status.datetime.fromisoformat(now).timestamp() + 12)
    monkeypatch.setattr(status.device_identity_backend, "cached_gpu_server_status", cache.get)
    monkeypatch.setattr(status.device_identity_backend, "store_gpu_server_status", cache.__setitem__)
    monkeypatch.setattr(status, "_notify_home_snapshot", lambda target: done.set())
    def probe(server, **kw):
        calls.append(server["device_id"])
        assert release.wait(5)
        return sample("c", now, 100)
    monkeypatch.setattr(status, "_read_gpu_status_direct", probe)
    try:
        for _ in range(2):
            result = status.get_gpu_device_status()
            assert result["refreshing"] and result["status"] == "partial"
            assert (result["available_gpu_count"], result["unknown_gpu_count"]) == (1, 1)
            assert result["servers"][0]["available_gpu_count"] == 0
        if initial == "no_time":
            assert not result["servers"][0]["updated_at"]
        if initial == "expired":
            single = status.get_gpu_device_status(device_id=cards[0]["device_id"])
            assert single["status"] == "unknown" and single["stale"]
            assert single["updated_at"] == before
    finally:
        release.set()
        assert done.wait(3)
    result = status.get_gpu_device_status()
    assert (result["busy_gpu_count"], result["available_gpu_count"]) == (1, 1)
    assert not result["refreshing"] and result["refresh_after_seconds"] == 48
    assert calls == [a]


def test_gpu_probe_error_does_not_forge_freshness_or_loop_on_notification(monkeypatch):
    """采集失败后保留原始时间，后续普通读取按重试时间恢复。"""
    from threading import Event
    server = {"device_id": "device_aaaaaaaaaaaa"}
    now = [status._now_ts()]
    old = "2020-07-10T07:30:00Z"
    cache = {server["device_id"]: dict(status="ok", updated_at=old, gpu_count=1, available_gpu_count=1,
                                       gpus=[dict(index=0, state="empty")])}
    monkeypatch.setattr(status, "_now_ts", lambda: now[0])
    monkeypatch.setattr(status, "GPU_STATUS_CACHE_SECONDS", 60)
    monkeypatch.setattr(status, "_normalize_gpu_observation", lambda payload, *a, **kw: payload)
    monkeypatch.setattr(status.device_identity_backend, "cached_gpu_server_status", cache.get)
    monkeypatch.setattr(status.device_identity_backend, "store_gpu_server_status", cache.__setitem__)
    calls, done = [], Event()
    def probe(*args, **kw):
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("offline")
        return dict(status="ok", updated_at=status.utc_now_iso(), gpu_count=1, available_gpu_count=0)
    monkeypatch.setattr(status, "_read_gpu_status_direct", probe)
    monkeypatch.setattr(status, "_notify_home_snapshot", lambda target: done.set())
    status._collect_gpu_status(server)
    assert done.wait(3)
    now[0] = status.datetime.fromisoformat(cache[server["device_id"]]["last_attempt_at"]).timestamp() + 1
    failed = status._collect_gpu_status(server)
    assert failed["updated_at"] == old and failed["refresh_error"] and failed["stale"]
    assert failed["available_gpu_count"] == 0 and not failed["refreshing"]
    assert len(calls) == 1
    done.clear()
    now[0] += 60
    assert status._collect_gpu_status(server)["refreshing"]
    assert done.wait(3)
    assert not cache[server["device_id"]].get("stale") and len(calls) == 2


@pytest.mark.parametrize("lost_process_list", [False, True])
def test_gpu_load_bands_are_independent_of_compute_processes(monkeypatch, tmp_path, lost_process_list):
    """采集、缓存、单卡及汇总都按遥测分档，进程列表只用于展示。"""
    import json
    import os
    import sys

    # Simulate the observed A100, a paused job, a free card and a high-utilization card without a compute context.
    smi = tmp_path / "nvidia-smi"
    smi.write_text("""#!/bin/sh
case "$1" in
  --query-gpu=*)
    echo '0,A100,GPU-a,81920,33022,48898,39,0,40,80,400'
    echo '1,A100,GPU-b,81920,512,81408,0,0,40,80,400'
    echo '2,A100,GPU-c,81920,13,81907,0,0,40,80,400'
    echo '3,A100,GPU-d,81920,12000,69920,51,0,40,80,400'
    ;;
  --query-compute-apps=*)
    [ "$LOST" = 1 ] && exit 1
    echo 'GPU-a,8000001,compute,33000'
    echo 'GPU-b,8000002,compute,N/A'
    ;;
esac
""", encoding="utf-8")
    smi.chmod(0o700)
    env = dict(os.environ, PATH=str(tmp_path) + os.pathsep + os.environ["PATH"],
               LOST=str(int(lost_process_list)))
    result = subprocess.run([sys.executable, str(status.GPU_STATUS_SCRIPT), "--local"],
                            env=env, capture_output=True, text=True, check=True, timeout=15)
    payload = json.loads(result.stdout)
    expected = ["idle", "empty", "empty", "busy"]
    assert payload["gpus"][0]["compute_processes_known"] is not lost_process_list
    assert [gpu["state"] for gpu in payload["gpus"]] == expected
    assert payload["available_gpu_count"] == 3
    assert payload["busy_gpu_indexes"] == [3]

    sid = "device_aaaaaaaaaaaa"
    server = {"device_id": sid, "device_kind": "gpu_server", "monitor": {"expected_gpu_count": 4}}
    cards = [{"device_id": "device_" + c * 12, "device_kind": "gpu", "parent_device_id": sid,
              "gpu_index": i, "gpu_uuid": "GPU-" + uuid} for i, (c, uuid) in enumerate(zip("bcde", "abcd"))]
    # A release may encounter cached totals and states written by the previous version.
    payload["available_gpu_count"] = 0
    for card in payload["gpus"]:
        card.update(state="busy", busy=True)
    monkeypatch.setattr(status, "_gpu_devices", lambda: [server, *cards])
    monkeypatch.setattr(status.device_identity_backend, "cached_gpu_server_status", lambda _: payload)
    group = status.get_gpu_device_status()
    assert [gpu["state"] for gpu in group["gpus"]] == expected
    for summary in (group, group["servers"][0]):
        assert summary["available_gpu_count"] == 3
        assert summary["empty_gpu_count"] == 2 and summary["idle_gpu_count"] == 1
        assert summary["busy_gpu_count"] == expected.count("busy")
        assert summary["unknown_gpu_count"] == expected.count("unknown")
    assert status.get_gpu_device_status(device_id=cards[0]["device_id"])["status"] == expected[0]


def test_gpu_memory_bandwidth_does_not_prove_memory_is_free():
    sample = dict(gpu_util_percent=0, memory_util_percent=0, memory_total_mb=81920, compute_processes=[])
    assert status._gpu_state(sample) == "unknown"
    assert status._gpu_state(dict(sample, memory_used_mb="N/A")) == "unknown"
    assert status._gpu_state(dict(sample, memory_used_mb=13, compute_processes=None)) == "empty"
    assert status._gpu_state(dict(sample, memory_used_mb=13, gpu_util_percent=None)) == "unknown"
    assert status._gpu_state(dict(sample, memory_total_mb=None, unified_memory_used_percent=1)) == "empty"


@pytest.mark.parametrize("util,used,expected", [
    (4, 4, "empty"), (5, 0, "idle"), (0, 5, "idle"),
    (50, 50, "idle"), (51, 0, "busy"), (0, 51, "busy"),
])
def test_gpu_load_threshold_boundaries(util, used, expected):
    for processes in ([], [{"pid": 1234}]):
        assert status._gpu_state(dict(gpu_util_percent=util, memory_used_mb=used, memory_total_mb=100,
                                      compute_processes=processes)) == expected
