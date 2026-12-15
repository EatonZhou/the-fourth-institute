"""Alert transitions, retries and parallel observations without live notices.

:module: platform.core
"""
from copy import deepcopy
from datetime import datetime, timedelta, timezone

import pytest

from management_portal.society_service.shared import capacity_alerts as alerts
from tests.support.lineage_primitives_test_support import primitive_store


def snapshot(seconds=0, database=10, disk=20, queue=0):
    observed = (datetime(2026, 10, 15, tzinfo=timezone.utc) + timedelta(seconds=seconds)).isoformat()
    return {"schema": "tfi.runtime-capacity", "observed_at": observed,
        "database": {"status": "ok", "used_percent": database, "connections": database,
                     "usable_connections": 100},
        "disks": {"status": "ok", "filesystems": [{"key": "device:1", "path": "/share",
                  "used_percent": disk, "total_bytes": 1000, "free_bytes": 100}]},
        "execution_queue": {"status": "ok", "queued_count": queue,
                            "active_count": 2, "max_concurrency": 10}}


def advance(state, sample):
    return alerts.advance(state, sample, lineage_id="lineage_test", recipients=["sample_admin"],
                          policy=alerts.policy_with())


def test_capacity_observation_and_outbox_reuse_state_across_labels():
    state = advance(None, snapshot(database=95))
    sample = snapshot(seconds=300, database=95)
    sample.pop("schema")
    state["schema"] = "archive.capacity-alerts.v9"
    result = advance(state, sample)
    assert result["sequence"] == state["sequence"] == 1
    assert result["outbox"] == state["outbox"]
    assert result["metrics"]["database"]["level"] == "critical"
    with pytest.raises(ValueError, match="alert state"):
        advance({**state, "outbox": {}}, sample)
    with pytest.raises(ValueError, match="capacity snapshot"):
        advance(state, {**sample, "database": []})


@pytest.mark.parametrize("source,key,values", [
    ("database", "database", (80, 90, 75, 70)),
    ("disk", "disk:device:1", (85, 95, 82, 80)),
])
def test_capacity_sustained_warning_critical_hysteresis_recovery_and_new_incident(source, key, values):
    """容量持续超限后预警升级并经滞回恢复且区分新事件"""
    warning, critical, middle, recovered = values
    state = advance(None, snapshot(**{source: warning}))
    assert state["outbox"] == []
    state = advance(state, snapshot(299, **{source: warning}))
    assert state["outbox"] == []
    state = advance(state, snapshot(300, **{source: warning}))
    assert state["metrics"][key]["level"] == "warning"
    assert len(state["outbox"]) == 1
    state = advance(state, snapshot(301, **{source: critical}))
    assert state["metrics"][key]["level"] == "critical"
    assert len(state["outbox"]) == 2
    state = advance(state, snapshot(600, **{source: middle}))
    assert state["metrics"][key]["level"] == "critical"
    state = advance(state, snapshot(900, **{source: recovered}))
    assert len(state["outbox"]) == 2
    state = advance(state, snapshot(1200, **{source: recovered}))
    assert state["metrics"][key]["level"] == "normal"
    assert [n["severity"] for n in state["outbox"]] == ["warning", "error", "success"]
    state = advance(state, snapshot(1201, **{source: critical}))
    assert len({n["notification_id"] for n in state["outbox"]}) == 4


def test_queue_burst_and_critical_still_require_duration_and_eligible_count_is_preferred():
    """队列告警要求持续超限并优先使用可调度队列数"""
    state = advance(None, snapshot(queue=100))
    assert state["outbox"] == []
    state = advance(state, snapshot(300, queue=0))
    assert state["outbox"] == []
    sample = snapshot(600, queue=100)
    sample["execution_queue"]["eligible_queued_count"] = 0
    state = advance(state, sample)
    assert state["metrics"]["queue"]["value"] == 0
    state = advance(state, snapshot(900, queue=50))
    state = advance(state, snapshot(1800, queue=50))
    assert state["metrics"]["queue"]["level"] == "critical"
    assert "包含主动暂停和额度等待" in state["outbox"][0]["message"]


def test_unknown_is_not_recovery_and_interrupts_sustained_samples():
    """观测不可用时保持原告警并打断连续采样"""
    state = advance(None, snapshot(database=99))
    sample = snapshot(300)
    sample["database"] = {"status": "unavailable", "code": "database_unavailable"}
    state = advance(state, sample)
    sample["observed_at"] = snapshot(600)["observed_at"]
    state = advance(state, sample)
    assert state["metrics"]["database"]["level"] == "critical"
    assert state["metrics"]["database"]["available"] is False
    assert state["metrics"]["availability:database"]["level"] == "warning"
    assert all(n["severity"] != "success" for n in state["outbox"])
    state = advance(state, snapshot(900, database=99))
    state = advance(state, snapshot(1200, database=99))
    assert state["metrics"]["database"]["level"] == "critical"
    assert state["outbox"][-1]["title"] == "运行容量恢复：数据库连接采集"
    assert len(state["outbox"]) == 3


def test_long_gap_repeated_or_older_sample_cannot_confirm_warning():
    """重复过期或间隔过长的观测不能直接确认预警"""
    state = advance(None, snapshot(database=85))
    assert advance(state, snapshot(database=85)) == state
    assert advance(state, snapshot(-300, database=85)) == state
    state = advance(state, snapshot(1800, database=85))
    assert state["outbox"] == []
    state = advance(state, snapshot(2100, database=85))
    assert len(state["outbox"]) == 1


@pytest.mark.parametrize("invalid", [float("nan"), float("inf"), -1, True, "80"])
def test_bad_values_do_not_become_good_observations(invalid):
    """容量观测拒绝非数值或无效数值"""
    with pytest.raises(ValueError):
        advance(None, snapshot(database=invalid))


def test_policy_validation_and_missing_filesystem_does_not_resolve_alert():
    """容量策略拒绝无效字段且文件系统缺失不解除预警"""
    with pytest.raises(ValueError):
        alerts.policy_with({"disk": {"recovery": 99}})
    with pytest.raises(ValueError):
        alerts.policy_with({"typo": 1})
    state = advance(None, snapshot(disk=99))
    changed = snapshot(300)
    changed["disks"]["filesystems"][0]["key"] = "device:2"
    state = advance(state, changed)
    assert state["metrics"]["disk:device:1"]["level"] == "critical"
    assert state["metrics"]["disk:device:1"]["available"] is False


class FakeISA:
    """Imitates atomic shared-state CAS and notification deduplication only."""
    def __init__(self):
        self.state = None
        self.sample = snapshot(database=99)
        self.notices = {}
        self.calls = []
        self.lose_ack = False
        self.conflict_once = False

    def __call__(self, instruction, **args):
        self.calls.append(instruction)
        if instruction == "GetRuntimeCapacity":
            return {"capacity": deepcopy(self.sample)}
        if instruction == "GetSharedState":
            return {"value": deepcopy(self.state)}
        if instruction == "UpdateSharedState":
            if self.conflict_once:
                # A competing run commits the identical observation first.
                self.conflict_once = False
                self.state = deepcopy(args["value"])
                return {"matched": False}
            matched = self.state == args["expected_value"]
            if matched:
                self.state = deepcopy(args["value"])
            return {"matched": matched}
        if instruction == "CreateNotification":
            assert self.state["outbox"], "notice must be durable before delivery"
            created = args["notification_id"] not in self.notices
            self.notices.setdefault(args["notification_id"], deepcopy(args))
            if self.lose_ack:
                self.lose_ack = False
                raise RuntimeError("reply lost after successful delivery")
            return {"created": created, "notification_id": args["notification_id"]}
        raise AssertionError(instruction)


def run(isa):
    return alerts.run_once(isa, lineage_id="lineage_test", recipients=["sample_admin"])


def test_database_notice_explains_occupancy_and_contention_without_changing_policy():
    """新快照在原通知内解释用途、事务和锁，旧快照仍可开始计时和完成恢复。"""
    isa = FakeISA()
    isa.sample = snapshot(database=80)
    run(isa)
    assert not isa.notices
    isa.sample = snapshot(300, database=85)
    isa.sample["database"].update(
        by_role={"pool": 45, "read": 10, "listener": 5, "advisory": 22, "other": 3},
        by_state={"active": 6, "idle": 76, "idle_in_transaction": 2, "other": 1},
        idle_pool=38, idle_read=9,
        locks={"advisory_holders": 19, "idle_advisory_holders": 16,
               "waiters": 4, "advisory_waiters": 3},
    )
    run(isa)
    notice, = isa.notices.values()
    assert notice["severity"] == "warning"
    for detail in ("连接 85 / 普通连接槽 100", "普通池 45（空闲 38）", "读取池 10（空闲 9）",
                   "监听 5", "锁专用连接 22", "事务内空闲 2", "4 条连接正在等锁",
                   "3 条等咨询锁", "19 条连接持有咨询锁", "16 条空闲"):
        assert detail in notice["message"]
    isa.sample = snapshot(600, database=90)
    isa.sample["database"]["by_role"] = {"pool": "private-client"}
    run(isa)
    critical = list(isa.notices.values())[-1]
    assert critical["severity"] == "error"
    assert "连接 90 / 普通连接槽 100" in critical["message"]
    assert "private-client" not in critical["message"] and "普通池" not in critical["message"]
    for seconds in (900, 1200):
        isa.sample = snapshot(seconds, database=70)
        run(isa)
    assert [n["severity"] for n in isa.notices.values()] == ["warning", "error", "success"]


def test_media_monitor_scans_once_per_five_minutes(monkeypatch):
    """同一五分钟窗口只采集一次磁盘。"""
    fake = FakeISA()
    disk_reads = []
    clock = datetime(2026, 10, 15, tzinfo=timezone.utc)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return clock.astimezone(tz)

    monkeypatch.setattr(alerts, "datetime", Clock)

    def isa(name, **args):
        if name == "GetDeviceStatus":
            disk_reads.append(clock)
            return {"observed_at": clock.isoformat(), "devices": []}
        if name == "ListUsers":
            return {"users": [{"category": "portal_admin", "username": "admin"}]}
        if name == "GetRuntimeCapacity":
            sample = snapshot()
            sample["observed_at"] = clock.isoformat()
            if not args["include_disks"]:
                sample["disks"] = {"status": "skipped"}
            return {"capacity": sample}
        return fake(name, **args)

    for minute, expected_reads in [(0, 1), (4, 1), (5, 2), (9, 2), (10, 3)]:
        clock = datetime(2026, 10, 15, tzinfo=timezone.utc) + timedelta(minutes=minute)
        alerts.run_once(isa, lineage_id="lin", recipients=["admin"], monitor_media=True)
        assert len(disk_reads) == expected_reads
        assert fake.state["metrics"]["database"]["observed_at"] == clock.isoformat()
        assert fake.state["metrics"]["availability:disks"]["available"]


def test_ssd_alarm_df_boundary_admin_membership_and_rearming():
    """SSD 首次超过 85% 即投递；失联不重置，新增管理员补收，恢复后可再次触发。"""
    admins = ["admin1", "admin2"]
    device = {"resource_id": "local", "host": "server", "local": True, "status": "ok"}
    volume = {"mount": "/share", "medium": "SSD", "key": "uuid", "filesystem": "/dev/test", "available_bytes": 100}
    device["filesystems"] = [volume]
    state = None
    for n, (percent, status, new_recipients) in enumerate([
        (84, "ok", []), (85, "ok", []), (86, "ok", admins[:]), (87, "ok", []),
        (0, "unavailable", []), (87, "ok", ["admin3"]), (85, "ok", []),
        (90, "ok", ["admin1", "admin2", "admin3"]),
    ]):
        if n == 5:
            admins.append("admin3")
        volume["used_percent"] = percent
        device["status"] = status
        report = {"observed_at": snapshot(n)["observed_at"], "devices": [device]}
        state = alerts.advance(state, snapshot(n), lineage_id="lin", recipients=["legacy"],
                               policy=alerts.policy_with(), disk_report=deepcopy(report), admins=admins)
        assert [u for notice in state["outbox"] for u in notice["recipients"]] == new_recipients
        state["outbox"].clear()


@pytest.mark.parametrize("medium,limit", [("SSD", 85), ("HDD", 95)])
def test_disk_daily_reminder_and_edge(medium, limit):
    volume = {"mount": "/", "medium": medium, "key": "v", "filesystem": "dev", "available_bytes": 100}
    device = {"host": "lab", "resource_id": "lab", "status": "ok", "filesystems": [volume]}
    state = None
    for seconds, percent, label in [
        (0, limit, None), (60, limit+1, "预警"), (3600, limit+1, None),
        (86400, limit+1, None), (90000, limit+1, "每日提醒"), (90300, limit+1, None),
        (90600, limit, None), (90900, limit+2, "预警"),
    ]:
        sample = snapshot(seconds)
        volume["used_percent"] = percent
        state = alerts.advance(state, sample, lineage_id="lab", recipients=["legacy"], admins=["a"],
                               policy=alerts.policy_with(), disk_report={"devices": [device], "observed_at": sample["observed_at"]})
        notices = state["outbox"]
        assert len(notices) == int(label is not None)
        if label:
            assert label in notices[0]["title"] and notices[0]["recipients"] == ["a"]
        notices.clear()


def test_notification_ack_loss_retries_exact_notice_and_subsequent_observation_does_not_repeat():
    """通知确认丢失后重试同一通知且后续观测不重复发送"""
    isa = FakeISA()
    isa.lose_ack = True
    with pytest.raises(RuntimeError, match="reply lost"):
        run(isa)
    assert len(isa.state["outbox"]) == len(isa.notices) == 1
    result = run(isa)
    assert result["pending_notifications"] == 0
    assert len(isa.notices) == 1
    isa.sample = snapshot(300, database=99)
    run(isa)
    assert len(isa.notices) == 1
    isa.sample = snapshot(600)
    run(isa)
    isa.sample = snapshot(900)
    run(isa)
    assert len(isa.notices) == 2
    assert list(isa.notices.values())[-1]["severity"] == "success"


def test_competing_cas_does_not_double_count_or_duplicate_notification():
    """并发状态比较交换不重复计数或发送通知"""
    isa = FakeISA()
    isa.conflict_once = True
    run(isa)
    assert isa.state["sequence"] == 1
    assert len(isa.notices) == 1
    assert not isa.state["outbox"]


def test_real_isa_workflow_definition_and_durable_notification_delivery(primitive_store):
    """真实 ISA 工作流通过诊断并持久去重投递告警"""
    from management_portal.hatg.contracts import InstructionCall, InstructionContext
    from management_portal.society_service.isa import build_kernel
    from management_portal.society_service.lineage import human_notifications as lineage_human_notifications
    from tests.support.isa_audit_g4_test_support import make_lineage

    lineage_id = make_lineage()["lineage_id"]
    kernel = build_kernel()

    def isa(name, **arguments):
        if name == "GetRuntimeCapacity":
            return {"capacity": snapshot(database=99)}
        return kernel.execute(InstructionCall.from_payload({"instruction": name, "arguments": arguments}),
                              InstructionContext(caller="sample_admin", entry="web")).raise_for_error()

    isa("ApplyLineageChanges", lineage_id=lineage_id,
        operations=alerts.workflow_operations("/tmp/portal_capacity_alerts.py", ["sample_admin"]))
    diagnostics = isa("GetLineageDiagnostics", lineage_id=lineage_id)
    assert diagnostics["runnable"], diagnostics
    alerts.run_once(isa, lineage_id=lineage_id, recipients=["sample_admin"])
    alerts.run_once(isa, lineage_id=lineage_id, recipients=["sample_admin"])
    state = isa("GetSharedState", lineage_id=lineage_id, key=alerts.STATE_KEY)["value"]
    assert state["sequence"] == 1 and not state["outbox"]
    groups = lineage_human_notifications.list_actor_notifications("sample_admin", [lineage_id])
    notices = [n for group in groups for n in group["notifications"]]
    assert len(notices) == 1
    assert notices[0]["title"] == "运行容量预警：数据库连接"


def test_workflow_script_preserves_unicode_spaces_and_literal_path_through_interpreter(tmp_path):
    """告警工作流通过解释器完整保留含特殊字符的路径"""
    from management_portal.society_service.lineage.primitives import EffectInvocation, make_event
    from tests.support.effect_script_support import lower_effect_call

    path = f'{tmp_path.as_posix()}/示例项目/a folder/$literal "name"/portal_capacity_alerts.py'
    definition = alerts.workflow_operations(path, ["sample_admin"])[2]["value"]["config"]
    invocation = EffectInvocation(id="invoke_test", activation=make_event("manual.triggered"))
    call = lower_effect_call("lineage_test", "effect_test", definition, invocation)
    assert call["instruction"] == "RunScript"
    assert call["arguments"]["path"] == path
    assert call["arguments"]["arguments"] == {"recipients": ["sample_admin"], "policy": alerts.DEFAULT_POLICY}


def test_physical_disk_alerts_across_local_resource_aliases():
    from management_portal.web.views.disk_capacity_report import typed_df_rows
    import json

    inventory = {"blockdevices": [
        {"type": "disk", "name": "/dev/a", "rota": False, "children": [
            {"type": "part", "name": "/dev/a1", "mountpoint": "/"},
            {"type": "part", "name": "/dev/a2", "mountpoint": "/boot"}]},
        {"type": "disk", "name": "/dev/b", "rota": True, "mountpoint": "/data"}]}
    rows = typed_df_rows(json.dumps(inventory), """/dev/a1 ext4 900 810 90 90% /
/dev/a2 ext4 100 50 50 50% /boot
/dev/b ext4 100 96 4 96% /data""")
    devices = [{"resource_id": alias, "host_id": "machine", "host": "lab",
                "status": "ok", "filesystems": rows} for alias in ["local", "data", "data2"]]
    state = {"sequence": 0, "outbox": []}
    alerts._disk_alerts(state, {"devices": devices, "observed_at": snapshot()["observed_at"]}, ["admin"], "lin")
    assert [n["title"] for n in state["outbox"]] == [
        "SSD 容量预警：lab /dev/a 已用 86%", "HDD 容量预警：lab /dev/b 已用 96%"]
