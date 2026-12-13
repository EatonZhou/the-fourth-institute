"""Research map reads feed an ordinary, caller-authorized daily script.

:module: workflow.project
:design: decision_9d15ae2053c4
"""
from types import SimpleNamespace
from datetime import datetime, timezone

import pytest

from management_portal.features.projects import map_store as store
from management_portal.features.projects import map_web_isa as web


def test_read_history_supplies_full_notes_and_revision_direction_details(monkeypatch):
    project = "MapScriptHistory"
    first = store.apply(project, 0, [{"op": "add_direction", "title": "Speed", "key": "a",
                                     "proposal_reason": "reduce latency"}], actor="alice", resident=False)
    direction = first["created"]["a"]
    store.apply(project, 1, [{"op": "add_note", "direction_id": direction, "kind": "progress",
                             "text": "measured", "refs": ["experiment_000000000001"]},
                            {"op": "update_direction", "direction_id": direction,
                             "fields": {"conclusion": "confirmed"}}], actor="alice", resident=False)
    monkeypatch.setattr(web, "_project", lambda *_: {})
    monkeypatch.setattr(web, "_resource_page", lambda *_: pytest.fail("replay must not scan the resource index"))
    result = web.list_research_map_changes(SimpleNamespace(caller="alice", argument={"project_id": project}.get))
    note = result["changes"][1]["changes"][0]
    assert (note["text"], note["refs"]) == ("measured", ["experiment_000000000001"])
    assert result["changes"][1]["directions"][0]["conclusion"]["text"] == "confirmed"
    assert result["changes"][0]["directions"][0]["conclusion"] is None
    assert result["changes"][0]["goal"] == "" and result["changes"][0]["relations"] == []
    assert "output_changes" not in result


def test_digest_is_not_an_instruction():
    from management_portal.features.projects.map_instructions import DECLARATIONS

    assert "GetResearchMapDigest" not in web.HANDLERS
    assert "GetResearchMapDigest" not in {item.name for item in DECLARATIONS}


def test_digest_script_uses_installed_target():
    from management_portal.features.projects import map_automation as automation
    from management_portal.society_service.lineage.program_diagnostics import effect_script_analysis

    target = "/installed portal/code/scripts/research_map_digest.py"
    script = automation.digest_script(target)
    analysis = effect_script_analysis({"script": script, "endpoint_names": ["target"],
                                       "endpoints": {"target": "resident_00000000000a"}})
    assert analysis.diagnostics == []
    assert 'exclusive_key="research-map:digest"' in script


def test_effect_interpreter_passes_endpoint_and_lineage_to_runscript():
    from management_portal.features.projects import map_automation as automation
    from management_portal.society_service.lineage.effect_script import CallResult, Interpreter, parse

    calls = []
    def execute(request):
        calls.append(request)
        return CallResult(True, {"script_run_id": "script_run_123", "status": "running"})
    outcome = Interpreter(parse(automation.digest_script("/installed/code/scripts/research_map_digest.py")),
                          {"arguments": {"lineage_id": LINEAGE}, "endpoint": {"target": TARGET}}, execute).run()
    assert outcome.status == "succeeded"
    assert len(calls) == 1 and calls[0].instruction == "RunScript"
    assert calls[0].arguments == {"lineage_id": LINEAGE, "path": "/installed/code/scripts/research_map_digest.py",
                                 "arguments": {"target": TARGET}, "exclusive_key": "research-map:digest"}
    assert outcome.outputs == {"script_run_id": "script_run_123", "status": "running"}


UNTIL = datetime(2026, 11, 26, 12, tzinfo=timezone.utc)
CALLER = "resident_00000000000a"
LINEAGE = "lineage_000000000001"
TARGET = "resident_00000000000b"
DIRECTION = "direction_000000000001"
SINCE = "2026-11-25T12:00:00Z"


class MapCalls:
    def __init__(self, *, quiet=False, refuse="", conflict=False):
        self.calls = []
        self.value = SINCE
        self.refuse = refuse
        self.conflict = conflict
        self.direction = {"direction_id": DIRECTION, "title": "Speed", "stance": "focus", "teams": []}
        self.record = {"revision": 3, "changed_at": "2026-11-26T10:00:00Z",
                       "changed_by": CALLER if quiet else "alice", "directions": [self.direction],
                       "changes": [{"op": "add_note", "direction_id": DIRECTION, "note_id": "n",
                                    "kind": "progress", "text": "measured", "refs": []}]}

    def __call__(self, name, **arguments):
        self.calls.append((name, arguments))
        if name == self.refuse:
            raise PermissionError(name)
        if name == "GetLineage":
            assert arguments == {"lineage_id": LINEAGE}
            return {"lineage": {"project_id": "RenamedProject", "leader_resident_id": TARGET}}
        if name == "GetSharedState":
            return {"value": self.value}
        if name == "GetResearchMap":
            assert arguments["project_id"] == "RenamedProject"
            assert arguments["include_outputs"] is False
            return {"project_id": "RenamedProject", "revision": 3, "directions": [self.direction], "outputs": {}}
        if name == "ListResearchMapChanges":
            if arguments["view"] == "outputs":
                assert (arguments["since"], arguments["until"]) == (SINCE, "2026-11-26T12:00:00Z")
                return {"revision": 3, "scanned": 0, "total": 0, "index_updated_at": "", "output_changes": []}
            assert arguments["through_revision"] == 3
            if arguments.get("cursor"):
                return {"changes": [self.record]}
            return {"changes": [dict(self.record, revision=i, changed_by=CALLER) for i in (1, 2)], "next_cursor": "2"}
        if name == "DeliverMessage":
            assert arguments["resident_id"] == TARGET
            assert "measured" in arguments["message"]["content_parts"][0]["text"]
            return {"message_id": "msg_123", "accepted": True}
        if name == "UpdateSharedState":
            assert arguments["expected_value"] == SINCE
            if not self.conflict:
                self.value = arguments["value"]
            return {"matched": not self.conflict}
        raise AssertionError(name)


def test_daily_script_uses_pages_then_delivery_then_compare_and_set():
    from scripts.research_map_digest import run

    call = MapCalls()
    result = run(call, lineage_id=LINEAGE, caller=CALLER, target=TARGET, until=UNTIL)
    assert result == {"status": "requested", "count": 1, "until": "2026-11-26T12:00:00Z", "message_id": "msg_123"}
    assert [name for name, _ in call.calls][-2:] == ["DeliverMessage", "UpdateSharedState"]
    assert call.value == result["until"]


def test_quiet_script_advances_watermark_without_a_message_or_model():
    from scripts.research_map_digest import run

    call = MapCalls(quiet=True)
    assert run(call, lineage_id=LINEAGE, caller=CALLER, target=TARGET, until=UNTIL)["status"] == "quiet"
    assert "DeliverMessage" not in [name for name, _ in call.calls]
    assert call.value == "2026-11-26T12:00:00Z"


@pytest.mark.parametrize("refuse", ["GetResearchMap", "ListResearchMapChanges", "DeliverMessage"])
def test_failed_read_or_delivery_keeps_watermark(refuse):
    from scripts.research_map_digest import run

    call = MapCalls(refuse=refuse)
    with pytest.raises(PermissionError):
        run(call, lineage_id=LINEAGE, caller=CALLER, target=TARGET, until=UNTIL)
    assert call.value == SINCE
    assert "UpdateSharedState" not in [name for name, _ in call.calls]


def test_watermark_conflict_is_not_overwritten():
    from scripts.research_map_digest import run

    call = MapCalls(conflict=True)
    with pytest.raises(RuntimeError, match="水位冲突"):
        run(call, lineage_id=LINEAGE, caller=CALLER, target=TARGET, until=UNTIL)
    assert call.value == SINCE


def test_manual_watermark_change_during_read_stops_before_delivery():
    from scripts.research_map_digest import run

    base = MapCalls()
    def call(name, **arguments):
        result = base(name, **arguments)
        if name == "GetResearchMap":
            base.value = "2026-11-26T11:00:00Z"
        return result
    with pytest.raises(RuntimeError, match="本次未投递"):
        run(call, lineage_id=LINEAGE, caller=CALLER, target=TARGET, until=UNTIL)
    assert "DeliverMessage" not in [name for name, _ in base.calls]
    assert base.value == "2026-11-26T11:00:00Z"


def test_broken_pagination_stops_without_advancing():
    from scripts.research_map_digest import run

    base = MapCalls()
    def call(name, **arguments):
        if name == "ListResearchMapChanges":
            return {"changes": [], "next_cursor": "2"}
        return base(name, **arguments)
    with pytest.raises(ValueError, match="分页未向前"):
        run(call, lineage_id=LINEAGE, caller=CALLER, target=TARGET, until=UNTIL)
    assert "DeliverMessage" not in [name for name, _ in base.calls]
    assert base.value == SINCE


def test_output_read_preserves_requesting_actor_and_index_author(monkeypatch):
    from management_portal import resources

    calls = []
    def query(**arguments):
        calls.append(arguments)
        return {"total": 1, "resources": [{"resource_id": "experiment_000000000001", "resource_type": "experiment",
                                          "source": {"modified_at": SINCE}, "attributes": {
                                              "version": {"updated_by": {"agent": CALLER, "user": "alice"}},
                                              "relations": [{"kind": "related", "target_id": DIRECTION}, "invalid"]}}]}
    monkeypatch.setattr(resources, "get_resource_service", lambda: SimpleNamespace(query=query))
    result = web._outputs("P", {DIRECTION}, "bob")["outputs"]
    assert calls[0]["actor"] == "bob"
    assert result[DIRECTION][0]["modified_by"] == CALLER
    assert result[DIRECTION][0]["modified_at"] == SINCE


def test_outputs_use_true_time_window_and_author_and_keep_unknown_author():
    from scripts.research_map_digest import build_digest

    def output(identifier, date, author="alice"):
        return {"direction_ids": [DIRECTION], "resource_id": identifier, "resource_type": "experiment", "title": "result",
                "modified_at": date, "modified_by": author}
    current = {"project_id": "P", "revision": 0, "directions": [MapCalls().direction]}
    outputs = [
        output("old", "2026-11-25T12:00:00Z"), output("future", "2026-11-26T12:00:01Z"),
        output("mine", "2026-11-26T10:00:00Z", CALLER),
        output("other", "2026-11-26T11:00:00+01:00"),
        output("unknown", "2026-11-26T12:00:00Z", "")]
    digest = build_digest(current, [], outputs, caller=CALLER, since=SINCE, until=UNTIL)
    assert [item["resource_id"] for item in digest["directions"][0]["outputs"]] == ["unknown", "other"]


def test_main_uses_runscript_identity_not_arguments(monkeypatch):
    import sys
    from scripts import research_map_digest

    captured = {}
    def run(call, **arguments):
        captured.update(arguments)
        return {"status": "quiet"}
    monkeypatch.setattr(research_map_digest, "run", run)
    monkeypatch.setitem(sys.modules, "portal_script", SimpleNamespace(
        inputs=lambda: {"caller_id": CALLER, "lineage_id": LINEAGE,
                        "arguments": {"target": TARGET, "caller_id": "administrator", "lineage_id": "wrong"}},
        isa=object(), set_output=lambda value: captured.update(output=value)))
    research_map_digest.main()
    assert captured == {"caller": CALLER, "lineage_id": LINEAGE, "target": TARGET, "output": {"status": "quiet"}}


@pytest.mark.parametrize("mine", [29, 30, 31, 70])
def test_daily_script_reads_past_preview_and_empty_index_page(monkeypatch, mine):
    from management_portal import resources
    from scripts.research_map_digest import run

    project = "RenamedProject"
    direction = store.apply(project, 0, [{"op": "add_direction", "title": "Speed", "key": "a"}],
                            actor=CALLER, resident=True)["created"]["a"]
    def row(i, at, author):
        return {"resource_id": f"decision_{i:012x}", "resource_type": "decision", "title": str(i),
                "source": {"modified_at": at}, "attributes": {"version": {"updated_by": {"agent": author}},
                    "relations": [{"kind": "related", "target_id": direction}] * 2}}

    rows = [row(i, SINCE, "other") for i in range(500)]
    rows += [row(500, "2026-11-26T09:30:00+01:00", "other")]
    rows += [row(501 + i, "2026-11-26T09:00:00Z", CALLER) for i in range(mine)]
    offsets = []
    def query(*, actor, projects, limit, offset, include_attributes):
        assert (actor, projects, include_attributes) == (CALLER, [project], True)
        offsets.append(offset)
        # The owner may return pages smaller than the requested limit.
        return {"resources": rows[offset:offset + min(limit, 500)], "offset": offset, "total": len(rows), "index_updated_at": "v1"}

    monkeypatch.setattr(web, "_project", lambda *_: {})
    monkeypatch.setattr(resources, "get_resource_service", lambda: SimpleNamespace(query=query))
    base = MapCalls(quiet=True)
    messages = []
    def call(name, **args):
        if name in web.HANDLERS:
            return web.HANDLERS[name](SimpleNamespace(caller=CALLER, argument=args.get))
        if name == "DeliverMessage":
            messages.append(args["message"]["content_parts"][0]["text"])
            return {"message_id": "msg_123"}
        return base(name, **args)

    preview = call("GetResearchMap", project_id=project, view="outputs")
    assert preview["output_counts"] == {direction: len(rows)}
    assert len(preview["outputs"][direction]) == 30
    assert (rows[500]["resource_id"] in [item["resource_id"] for item in preview["outputs"][direction]]) == (mine < 30)
    offsets.clear()
    result = run(call, lineage_id=LINEAGE, caller=CALLER, target=TARGET, until=UNTIL)
    assert result["status"] == "requested" and base.value == result["until"]
    assert offsets == [0, 500]
    assert len(messages) == 1 and messages[0].count("新产出") == 1 and rows[500]["resource_id"] in messages[0]


@pytest.mark.parametrize("failure", ["truncated", "cycle", "index", "revision", "denied", "hole"])
def test_incomplete_output_scan_never_sends_or_advances(failure):
    from scripts.research_map_digest import run

    base = MapCalls()
    def call(name, **args):
        if args.get("view") != "outputs":
            return base(name, **args)
        page = dict(revision=3, scanned=1, total=2, index_updated_at="v1", output_changes=[])
        if not args.get("cursor"):
            if failure != "truncated":
                page["next_cursor"] = "1"
            return page
        if failure == "denied":
            raise PermissionError(name)
        return dict(page, **{"cycle": {"next_cursor": "1"}, "index": {"index_updated_at": "v2"},
                             "revision": {"revision": 4}, "hole": {"scanned": 0}}[failure])

    with pytest.raises((ValueError, PermissionError)):
        run(call, lineage_id=LINEAGE, caller=CALLER, target=TARGET, until=UNTIL)
    assert base.value == SINCE
    assert not {"DeliverMessage", "UpdateSharedState"}.intersection(name for name, _ in base.calls)


@pytest.mark.parametrize("receipt", [{}, {"message_id": " "}, {"message_id": "msg", "accepted": False}])
def test_unconfirmed_notification_keeps_watermark(receipt):
    from scripts.research_map_digest import run

    base = MapCalls()
    def call(name, **args):
        return receipt if name == "DeliverMessage" else base(name, **args)

    with pytest.raises(RuntimeError, match="投递未确认"):
        run(call, lineage_id=LINEAGE, caller=CALLER, target=TARGET, until=UNTIL)
    assert base.value == SINCE


def test_window_streams_all_matching_resources_including_equal_times_across_pages(monkeypatch):
    from management_portal import resources
    from scripts.research_map_digest import build_digest, _read_changes

    direction = MapCalls().direction
    current = dict(project_id="P", revision=1, directions=[direction])
    rows = [{"resource_id": f"decision_{i:012x}", "title": str(i), "resource_type": "decision",
             "source": {"modified_at": "2026-11-26T12:00:00Z" if i % 2 else "2026-11-26T13:00:00+01:00"},
             "attributes": {"relations": [{"kind": "related", "target_id": DIRECTION}]}} for i in range(74)]
    def query(*, offset, **kwargs):
        return {"resources": rows[offset:offset + 23], "total": len(rows)}
    monkeypatch.setattr(resources, "get_resource_service", lambda: SimpleNamespace(query=query))
    monkeypatch.setattr(web, "_project", lambda *_: {})
    monkeypatch.setattr(store, "output_scope", lambda *_: (1, {DIRECTION}))
    def call(name, **args):
        return web.HANDLERS[name](SimpleNamespace(caller=CALLER, argument=args.get))
    outputs = _read_changes(call, current, "outputs", since=SINCE, until=UNTIL.isoformat())
    result = build_digest(current, [], outputs, caller=CALLER, since=SINCE, until=UNTIL)
    assert [item["title"] for item in result["directions"][0]["outputs"]] == [str(i) for i in range(74)]
    assert result["prompt"].count("新产出") == 74
    assert [item["title"] for item in call("GetResearchMap", project_id="P", view="outputs")["outputs"][DIRECTION]] == [
        str(i) for i in range(30)]
