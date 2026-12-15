"""Capacity alert policy and durable notification delivery over public ISA.

Collection belongs to GetRuntimeCapacity. Lineage owns the schedule and switches;
this workflow owns only observations, hysteresis and its notification outbox.
"""
from __future__ import annotations

from management_common.disk_accounting import SHARED_WARNING_PERCENT

from copy import deepcopy
from datetime import datetime
from hashlib import sha256
from zoneinfo import ZoneInfo
import math


DISK_SCAN_SECONDS = 300
STATE_KEY = "runtime_capacity_alerts"
DISK_THRESHOLDS = {"SSD": 85, "HDD": 95}
REMINDER_TZ = ZoneInfo("Asia/Hong_Kong")
SCHEMA = "tfi.capacity-alerts"
DEFAULT_POLICY = {
    "database": {"warning": 80, "critical": 90, "recovery": 70},
    "disk": {"warning": 85, "critical": 95, "recovery": 80},
    "queue": {"warning": 20, "critical": 50, "recovery": 5},
    "confirmation_seconds": 300,
    "queue_confirmation_seconds": 900,
    "max_sample_gap_seconds": 900,
}
LEVELS = {"normal": 0, "warning": 1, "critical": 2}


def workflow_operations(script_path, recipients):
    """An explicit install plan; the caller submits it once to the chosen Lineage."""
    import json
    from management_portal.society_service.lineage.effect_script import literal_argument

    arguments = json.dumps({"recipients": recipients, "policy": DEFAULT_POLICY}, ensure_ascii=False, separators=(",", ":"))
    script = (f"run=$(RunScript {literal_argument('path', str(script_path))} runtime=python "
              f"timeout_seconds:=540 exclusive_key=runtime-capacity-alerts arguments:={arguments})\n"
              'output script_run_id="${run.script_run_id}" status="${run.status}"')
    components = [
        ("timer", "event_source", "容量检查（每 5 分钟）", {
            "event_type": "time.reached", "schedule_mode": "recurring", "recurrence_kind": "interval",
            "interval_seconds": 300, "jitter_seconds": 0, "misfire_policy": "coalesce_latest",
            "overlap_policy": "drop", "max_fires": None,
        }),
        ("manual", "event_source", "立即检查运行容量", {"event_type": "manual.triggered", "max_fires": None}),
        ("effect", "effect", "检查容量并通知", {"script": script, "endpoints": [], "failure_recipients": recipients}),
    ]
    operations = [{"op": "create", "kind": "component", "ref": role, "value": {
        "kind": kind, "title": title, "client_key": f"system:capacity-alerts:{role}", "config": config,
    }} for role, kind, title, config in components]
    operations.extend({"op": "create", "kind": "wire", "value": {
        "kind": "route", "source": "$ref:" + role, "source_port": "output",
        "target": "$ref:effect", "target_port": "invoke", "client_key": f"system:capacity-alerts:{role}:invoke",
        "config": {"unavailable_policy": "drop", "expires_after_seconds": 0},
    }} for role in ("timer", "manual"))
    return operations


def policy_with(overrides=None):
    policy = deepcopy(DEFAULT_POLICY)
    for key, value in (overrides or {}).items():
        if key not in policy:
            raise ValueError(f"Unknown capacity policy field: {key}")
        if isinstance(policy[key], dict):
            if not isinstance(value, dict) or set(value) - set(policy[key]):
                raise ValueError("Invalid capacity thresholds")
            policy[key].update(value)
        else:
            policy[key] = value
    for kind in ("database", "disk", "queue"):
        values = policy[kind]
        for value in values.values():
            _number(value)
        if not 0 <= values["recovery"] < values["warning"] < values["critical"]:
            raise ValueError("Capacity thresholds must satisfy recovery < warning < critical")
    if not 1 <= _number(policy["confirmation_seconds"]) < _number(policy["max_sample_gap_seconds"]):
        raise ValueError("Invalid confirmation and sampling intervals")
    if _number(policy["queue_confirmation_seconds"]) < policy["confirmation_seconds"]:
        raise ValueError("Queue confirmation must be at least the capacity confirmation interval")
    return policy


def _number(value):
    if isinstance(value, bool) or not isinstance(value, (float, int)) or not math.isfinite(value) or value < 0:
        raise ValueError("Capacity observations must be finite nonnegative numbers")
    return value


def _timestamp(value):
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("Capacity observation timestamp must include timezone")
    return parsed.timestamp()


def _database_detail(data):
    summary = f"连接 {data['connections']} / 普通连接槽 {data['usable_connections']}"
    # A snapshot with only the original totals still drives the same alert.
    roles, states, locks = data.get("by_role"), data.get("by_state"), data.get("locks")
    for group, keys in (
        (data, ("idle_pool", "idle_read")),
        (roles, ("pool", "read", "listener", "advisory", "other")),
        (states, ("active", "idle", "idle_in_transaction", "other")),
        (locks, ("advisory_holders", "idle_advisory_holders", "waiters", "advisory_waiters")),
    ):
        if not isinstance(group, dict) or any(type(group.get(k)) is not int or group[k] < 0 for k in keys):
            return summary
    return (
        f"{summary}。\n普通池 {roles['pool']}（空闲 {data['idle_pool']}），"
        f"读取池 {roles['read']}（空闲 {data['idle_read']}），监听 {roles['listener']}，"
        f"锁专用连接 {roles['advisory']}，其他 {roles['other']}。\n"
        f"活跃 {states['active']}（含采样），空闲 {states['idle']}，"
        f"事务内空闲 {states['idle_in_transaction']}，其他或不可见 {states['other']}。\n"
        f"{locks['waiters']} 条连接正在等锁（其中 {locks['advisory_waiters']} 条等咨询锁），"
        f"{locks['advisory_holders']} 条连接持有咨询锁（其中 {locks['idle_advisory_holders']} 条空闲）"
    )


def _samples(snapshot):
    """Unavailable sources never manufacture zero capacity or a recovery."""
    samples = {}
    labels = {"database": "数据库连接", "disks": "磁盘空间", "execution_queue": "执行队列"}
    for source, label in labels.items():
        data = snapshot[source]
        if source == "disks" and data.get("status") == "skipped":
            continue
        if data.get("status") not in {"ok", "unavailable"}:
            raise ValueError("Unknown capacity source status")
        available = data["status"] == "ok"
        samples[f"availability:{source}"] = {
            "kind": "availability", "label": label + "采集", "value": 0 if available else 1,
            "unit": "", "detail": "可读取" if available else "暂不可读取，既有容量告警保留",
        }
        if not available:
            continue
        if source == "database":
            samples["database"] = {"kind": "database", "label": label,
                "value": _number(data["used_percent"]), "unit": "%",
                "detail": _database_detail(data)}
        elif source == "disks":
            if not data["filesystems"]:
                raise ValueError("A successful disk observation must contain filesystems")
            for disk in data["filesystems"]:
                key = "disk:" + disk["key"]
                if key in samples:
                    raise ValueError("Duplicate filesystem observation")
                samples[key] = {"kind": "disk", "label": "磁盘 " + disk["path"],
                    "value": _number(disk["used_percent"]), "unit": "%",
                    "detail": f"可用 {disk['free_bytes'] / 1024**3:.1f} GiB"}
        else:
            # Backlog is an observation, not proof of a capacity bottleneck.
            eligible = data.get("eligible_queued_count")
            count = data["queued_count"] if eligible is None else eligible
            samples["queue"] = {"kind": "queue", "label": label + "积压",
                "value": _number(count), "unit": " 项",
                "detail": ("可调度排队" if eligible is not None else "排队总量（包含主动暂停和额度等待）")
                    + f"；运行中 {data['active_count']}，总并发 {data['max_concurrency']}"}
    shared = snapshot.get('disks', {}).get('shared_dependencies', {})
    if shared.get('status') in {'ok', 'unavailable'}:
        errors = len(shared.get('errors', []))
        samples['availability:shared_dependencies'] = {
            'kind': 'availability', 'label': '硬链接共享依赖采集',
            'value': int(shared['status'] == 'unavailable'), 'unit': '',
            'detail': f'{errors} 个位置无法读取' if errors else '可读取'}
    for device in shared.get('devices', []):
        if shared.get('status') == 'ok' or device['warning']:
            samples['shared:' + str(device['device'])] = {
                'kind': 'shared', 'label': '硬链接共享依赖 ' + str(device['device']),
                'value': _number(device['percent']), 'unit': '%',
                'detail': f"同一 inode 只计一次；占用 {device['bytes']} 字节；主要目录 "
                          + ', '.join(item['path'] for item in device['directories'][:5])}
    return samples


def _disk_alerts(state, report, admins, lineage_id):
    """Queue an edge warning and at most one scheduled reminder per local date."""
    observed = datetime.fromtimestamp(_timestamp(report["observed_at"]), REMINDER_TZ)
    today = observed.date().isoformat()
    episodes = state.setdefault("disk_episodes", {})
    disks = {}
    for device in report["devices"]:
        if device["status"] != "ok":
            continue
        for volume in device["filesystems"]:
            # One episode per physical disk; a volume without disk IDs keeps
            # its own resource and volume key.
            ids = volume.get("disk_ids")
            key = (f"disk:{device['host_id']}:{','.join(ids)}" if ids
                   else f"{device['resource_id']}:{volume['key']}")
            disk = disks.setdefault(key, {"host": device["host"], "medium": volume["medium"], "volumes": {}})
            disk["volumes"].setdefault(volume["key"], volume)
    for key, disk in disks.items():
        volumes = list(disk["volumes"].values())
        first = volumes[0]
        label = ", ".join(first.get("disk_names") or [first["filesystem"]])
        mounts = ", ".join(v["mount"] for v in volumes)
        available = sum(v["available_bytes"] for v in volumes)
        percent = _number(first["used_percent"])
        if len(volumes) > 1:
            used = sum(v["used_bytes"] for v in volumes)
            total = used + available
            percent = (100 * used + total - 1) // total if total else 0
        medium = disk["medium"]
        limit = DISK_THRESHOLDS[medium]
        if percent <= limit:
            episodes.pop(key, None)
            continue
        previous = episodes.get(key, {})
        daily = bool(previous and previous["date"] < today and observed.hour >= 9)
        informed = set() if daily else set(previous.get("recipients", []))
        remaining = sorted(set(admins) - informed)
        for start in range(0, len(remaining), 200):
            batch = remaining[start:start + 200]
            state["sequence"] += 1
            digest = sha256(f"{lineage_id}:{state['sequence']}:{key}".encode()).hexdigest()[:32]
            state["outbox"].append({
                "notification_id": "disk_" + digest, "lineage_id": lineage_id,
                "recipients": batch, "severity": "warning",
                "title": f"{medium} 容量{'每日提醒' if daily else '预警'}：{disk['host']} {label} 已用 {percent:g}%",
                "message": (f"{disk['host']} 的 {medium} {label}（{mounts}）"
                            f"使用率 {percent:g}%，超过 {limit}%。可用空间 "
                            f"{available / 1024**3:.1f} GiB。"
                            f"\n采集时间 {report['observed_at']}"),
            })
        episodes[key] = {"date": today if daily or not previous else previous["date"],
                         "recipients": sorted(informed.union(remaining))}
    state["disk_observation"] = report


def advance(previous, snapshot, *, lineage_id, recipients, policy, disk_report=None, admins=()):
    if (not isinstance(snapshot, dict) or not isinstance(snapshot.get("observed_at"), str)
            or any(not isinstance(snapshot.get(key), dict) for key in ("database", "disks", "execution_queue"))):
        raise ValueError("Invalid runtime capacity snapshot")
    if previous is not None and (not isinstance(previous, dict) or (previous and (
        type(previous.get("sequence")) is not int or previous["sequence"] < 0
        or not isinstance(previous.get("metrics"), dict) or not isinstance(previous.get("outbox"), list)
    ))):
        raise ValueError("Invalid capacity alert state")
    observed = snapshot["observed_at"]
    now = _timestamp(observed)
    state = deepcopy(previous) if previous else {"schema": SCHEMA, "sequence": 0, "metrics": {}, "outbox": []}
    if state.get("observed_at") and now <= _timestamp(state["observed_at"]):
        return state
    samples = _samples(snapshot)
    if disk_report is not None:
        _disk_alerts(state, disk_report, admins, lineage_id)
        for disk in snapshot["disks"].get("filesystems", []):
            samples.pop("disk:" + disk["key"], None)
            state["metrics"].pop("disk:" + disk["key"], None)
    for key, record in state["metrics"].items():
        if snapshot["disks"]["status"] == "skipped" and (
            key.startswith(("disk:", "shared:")) or key in ("availability:disks", "availability:shared_dependencies")
        ):
            continue
        if key not in samples:
            record["pending"] = None
            record["available"] = False
    for key, sample in samples.items():
        value, kind = sample["value"], sample["kind"]
        record = state["metrics"].setdefault(key, {"level": "normal", "pending": None})
        level = record["level"]
        if kind == "shared":
            thresholds = {"warning": SHARED_WARNING_PERCENT, "critical": 100, "recovery": SHARED_WARNING_PERCENT}
            candidate = "warning" if value > SHARED_WARNING_PERCENT else "normal"
        else:
            thresholds = {"warning": 1, "critical": 2, "recovery": 0} if kind == "availability" else policy[kind]
            candidate = ("critical" if value >= thresholds["critical"] else
                         "warning" if value >= thresholds["warning"] else "normal")
        # A current alert stays at its highest level until the recovery boundary.
        if LEVELS[candidate] < LEVELS[level] and value > thresholds["recovery"]:
            candidate = level
        pending = record.get("pending")
        max_gap = policy["max_sample_gap_seconds"]
        if record.get("observed_at") and now - _timestamp(record["observed_at"]) > max_gap:
            pending = None
        if candidate == level:
            pending = None
        elif not pending or pending["level"] != candidate:
            pending = {"level": candidate, "since": observed}
        immediate = kind == "shared" or key == "availability:shared_dependencies" or (candidate == "critical" and kind in {"database", "disk"})
        duration = policy["queue_confirmation_seconds"] if kind == "queue" and candidate != "normal" else policy["confirmation_seconds"]
        threshold_detail = (f"（告警线 {SHARED_WARNING_PERCENT:g}%）" if kind == "shared" else
                            f"（预警 {thresholds['warning']:g}，紧急 {thresholds['critical']:g}，恢复 ≤{thresholds['recovery']:g}）")
        if pending and (immediate or now - _timestamp(pending["since"]) >= duration):
            record["level"] = candidate
            pending = None
            state["sequence"] += 1
            notification_id = "capacity_" + sha256(f"{lineage_id}:{state['sequence']}:{key}".encode()).hexdigest()[:32]
            recovered = candidate == "normal"
            title = ("运行容量恢复：" if recovered else "运行容量预警：") + sample["label"]
            state["outbox"].append({
                "notification_id": notification_id, "lineage_id": lineage_id,
                "recipients": list(recipients), "title": title,
                "severity": "success" if recovered else "error" if candidate == "critical" else "warning",
                "message": (f"{sample['label']}：{value:g}{sample['unit']}。{sample['detail']}。\n"
                    f"{'已回到恢复阈值内' if recovered else '已达到告警阈值'}"
                    f"{threshold_detail}。"
                    f"观察时间 {observed}。\n"
                    f"Portal System：/lineage?lineage={lineage_id}"),
            })
        record.update(sample, observed_at=observed, pending=pending, available=True)
    state.update(observed_at=observed, snapshot=deepcopy(snapshot), policy=deepcopy(policy))
    return state


def _read(isa, lineage_id):
    return isa("GetSharedState", lineage_id=lineage_id, key=STATE_KEY)["value"]


def _cas(isa, lineage_id, old, new):
    return isa("UpdateSharedState", lineage_id=lineage_id, key=STATE_KEY,
               expected_value=old, value=new)["matched"]


def drain(isa, lineage_id):
    """Commit the outbox before send; a lost acknowledgement reuses the notice ID."""
    delivered = []
    for _ in range(100):
        state = _read(isa, lineage_id)
        if not state or not state["outbox"]:
            return delivered
        notice = state["outbox"][0]
        isa("CreateNotification", **notice)
        updated = deepcopy(state)
        updated["outbox"].pop(0)
        if _cas(isa, lineage_id, state, updated):
            delivered.append(notice["notification_id"])
    raise RuntimeError("Capacity notification outbox did not converge")


def run_once(isa, *, lineage_id, recipients, overrides=None, monitor_media=False):
    if not lineage_id or not recipients or any(not isinstance(x, str) or not x.strip() for x in recipients):
        raise ValueError("Capacity monitoring requires lineage and explicit human recipients")
    policy = policy_with(overrides)
    delivered = drain(isa, lineage_id)
    disk_report = None
    admins = []
    collect_disks = True
    if monitor_media:
        saved = _read(isa, lineage_id) or {}
        last = (saved.get("disk_observation") or {}).get("observed_at")
        # Both scheduled and manual runs share the same five-minute collection slot.
        collect_disks = not last or datetime.now(REMINDER_TZ).timestamp() // DISK_SCAN_SECONDS > _timestamp(last) // DISK_SCAN_SECONDS
    if monitor_media and collect_disks:
        from management_portal.permission_system.administrators import ADMINISTRATOR
        disk_report = isa("GetDeviceStatus", kind="physical_disk_capacity")
        admins = [u["username"] for u in isa("ListUsers", status="active")["users"]
                  if u["category"] == ADMINISTRATOR]
        if not admins:
            raise RuntimeError("Capacity monitor could not resolve active Portal administrators")
    snapshot = isa("GetRuntimeCapacity", include_disks=collect_disks)["capacity"]
    for _ in range(8):
        previous = _read(isa, lineage_id)
        updated = advance(previous, snapshot, lineage_id=lineage_id, recipients=recipients, policy=policy,
                          disk_report=disk_report, admins=admins)
        if previous == updated or _cas(isa, lineage_id, previous, updated):
            break
    else:
        raise RuntimeError("Concurrent capacity observations did not converge")
    delivered.extend(drain(isa, lineage_id))
    final = _read(isa, lineage_id)
    return {"observed_at": final["observed_at"], "snapshot": final["snapshot"],
        "alerts": {key: value["level"] for key, value in final["metrics"].items() if value["level"] != "normal"},
        "notifications": delivered, "pending_notifications": len(final["outbox"])}
