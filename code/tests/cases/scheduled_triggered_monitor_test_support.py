"""Shared test fixtures for scheduled triggered monitor."""

from __future__ import annotations
import copy
from datetime import datetime, timedelta, timezone
from management_portal.hatg.contracts import InstructionError


RESIDENT = "resident_0123456789ab"


LINEAGE = "lineage_0123456789ab"


BROKEN = "lineage_aaaaaaaaaaaa"


NOW = datetime(2026, 9, 29, 12, 0, tzinfo=timezone.utc)


def iso(moment: datetime) -> str:
    return moment.isoformat(timespec="seconds").replace("+00:00", "Z")


def lineage() -> dict:
    return {
        "lineage_id": LINEAGE, "title": "Task Lineage", "revision": 8,
        "nodes": [{"id": RESIDENT, "title": "Worker"}],
        "program": {
            "components": [
                {"id": "event_source_clock", "kind": "event_source", "title": "Daily", "config": {
                    "event_type": "time.reached", "schedule_mode": "recurring", "recurrence_kind": "interval",
                    "interval_seconds": 3600, "jitter_seconds": 10,
                }},
                {"id": "event_source_manual", "kind": "event_source", "title": "Run once",
                 "config": {"event_type": "manual.triggered"}},
                {"id": "event_source_unused", "kind": "event_source", "title": "Unused",
                 "config": {"event_type": "file.changed"}},
            ],
            "wires": [
                {"id": "wire_clock", "kind": "route", "source": "event_source_clock", "target": RESIDENT,
                 "target_port": "invoke",
                 "config": {"invoke_profiles": {"agent": {"arguments": {"prompt": {"value": "Run the daily job."}}}}}},
                {"id": "wire_manual", "kind": "route", "source": "event_source_manual", "target": RESIDENT,
                 "target_port": "invoke"},
            ],
        },
    }


class Reads:
    """ISA reads the monitor performs, answered from fixtures."""

    def __init__(self) -> None:
        self.lineage = lineage()
        self.runtime = {"components": [{"component_id": "event_source_clock", "paused": False,
                                        "next_scheduled_at": "2026-09-29T13:00:00Z"}]}
        self.diagnostics: list[dict] = []
        self.runs = [{"trigger_path_id": "run_2", "status": "completed", "resident_ids": [RESIDENT],
                      "started_at": iso(NOW - timedelta(minutes=30)), "finished_at": iso(NOW - timedelta(minutes=20))}]
        self.state = {"state": {"work_state": "idle", "intake_state": "open"}, "controls": {"can_cancel": False}}
        self.forbidden: set[str] = set()
        self.calls: list[tuple[str, dict]] = []

    def __call__(self, instruction: str, arguments: dict) -> dict:
        self.calls.append((instruction, dict(arguments)))
        if instruction in self.forbidden:
            raise InstructionError("instruction.forbidden", "not allowed")
        if instruction == "GetLineage":
            if arguments["lineage_id"] == BROKEN:
                raise OSError("read failed")
            return {"lineage": copy.deepcopy(self.lineage)}
        if instruction == "GetComponentRuntime":
            return copy.deepcopy(self.runtime)
        if instruction == "GetLineageDiagnostics":
            return {"diagnostics": copy.deepcopy(self.diagnostics)}
        if instruction == "ListTriggerPaths":
            runs = [run for run in self.runs if not arguments.get("resident_id") or arguments["resident_id"] in (run.get("resident_ids") or [])]
            return {"paths": [{**run, "occurred_at": run["started_at"]} for run in copy.deepcopy(runs[:arguments.get("limit", 50)])]}
        if instruction == "GetResident":
            return {"resident": {"resident_id": RESIDENT, "title": "Worker", "provider": "codex"}}
        if instruction == "ListResidentStates":
            assert arguments["resident_ids"] == [RESIDENT]
            return {"states": [copy.deepcopy(self.state)]}
        if instruction == "GetResidentSettings":
            return {"settings": {"model": "fixture"}}
        raise AssertionError(instruction)
