"""Shared test fixtures for family router script."""

from __future__ import annotations
import json
import pytest
from management_portal.society_service.family import definition as builtins


script_module = pytest.importorskip('management_portal.society_service.lineage.effect_script')


MEMBERS = ["resident_aaaaaaaaaaaa", "resident_bbbbbbbbbbbb"]


STEWARD = "resident_cccccccccccc"


FACADE = "resident_dddddddddddd"


ROUTER = "resident_eeeeeeeeeeee"


MESSAGE_ID = "msg_" + "1" * 16


PARTS = [{"type": "text", "text": "登录页 500 了"}]


ROUNDS = [{"kind": "request", "message_id": "msg_" + "0" * 16, "created_at": "2026-10-12T11:14:52Z", "request": "登录页白屏",
           "answered_by": {"resident_id": MEMBERS[1]}, "state": "completed", "reply": "已修复"}]


def _call(calls, instruction):
    return next(arguments for name, arguments in calls if name == instruction)


def _run(script: str, inputs: dict, results: dict, failing: dict | None = None):
    calls = []

    def execute(request):
        calls.append((request.instruction, request.arguments))
        error = (failing or {}).get(request.instruction)
        if error:
            return script_module.CallResult(False, {}, {"code": error, "message": "不行"})
        result = results[request.instruction]
        return script_module.CallResult(True, result(request.arguments) if callable(result) else result)

    outcome = script_module.Interpreter(script_module.parse(script), inputs, execute).run()
    return outcome, calls


SUMMARIES = [{"resident_id": MEMBERS[0], "title": "登录", "summary": "负责登录", "summary_updated_at": "t1"},
             {"resident_id": MEMBERS[1], "title": "页面", "summary": "负责页面", "summary_updated_at": "t1"}]


GUIDE = {"routing_rules": ["登录相关的问题交给权限内核"]}


ASKED = "msg_" + "2" * 16


def _ask(relay_depth: int = 0, *, failing: dict | None = None, parts: list | None = None, states: list | None = None,
         quoted: str = "", members: list | None = None, rounds: list | None = None, quote: dict | None = None,
         record: dict | None = None, in_context: dict | None = None, summaries: list | None = None,
         guide: dict | None = None, goal: str = "让登录稳定", direct: list | None = None, continued: str = ""):
    """One Router Effect activation; ``record`` is what the Router was told before, ``in_context`` its messages' fate."""

    message = {"content_parts": parts or PARTS, "author_id": "CASE-A", "created_at": "2026-10-12T11:22:40Z",
               **({"quote": quote} if quote else {})}
    cells = {f"family_guide_{FACADE}": GUIDE if guide is None else guide,
             f"family_corrections_{FACADE}": [], f"family_router_context_{FACADE}": record}
    results = {
        "GetMessage": {"message": message},
        "ListRecentRounds": {"rounds": ROUNDS if rounds is None else rounds, "direct": direct or []},
        "GetResidentSummaries": {"summaries": SUMMARIES if summaries is None else summaries},
        "ListResidentStates": {"states": states or []},
        "GetSharedState": lambda arguments: {"value": cells[arguments["key"]]},
        "GetInputState": lambda arguments: {"input_state": {
            "state": "completed", "in_context": (in_context or {}).get(arguments["message_id"], False)}},
        "DeliverMessage": {"message_id": ASKED, "resident_id": ROUTER},
        "GetRelayContext": {"request": message},
        "CheckRelayTarget": {"status": "ready"},
        "UpdateSharedState": lambda arguments: {"key": arguments["key"], "value": arguments["value"], "changed": True},
        "RelayRequest": {"status": "relayed"},
    }
    inputs = {
        "arguments": {
            "members": MEMBERS if members is None else members, "router": ROUTER, "steward": STEWARD, "lineage_id": "lineage_000000000001",
            "guide_key": f"family_guide_{FACADE}", "corrections_key": f"family_corrections_{FACADE}",
            "context_key": f"family_router_context_{FACADE}", "family": "登录 Family", "goal": goal,
        },
        "event": {"id": "event_0123456789abcdef", "payload": {"resident_id": FACADE, "message_id": MESSAGE_ID, "relay_depth": relay_depth,
                              "direct_member_id": quoted or continued}},
        "packet": {},
        "endpoint": {},
    }
    return _run(builtins.FAMILY_ROUTER_SCRIPT, inputs, results, failing)


def _relay(payload: dict, *, prompt: str = "负责登录", threshold: int = 60, relay_status: str = "relayed"):
    results = {
        "GetMessage": {"message": {"content_parts": PARTS, "author_id": "CASE-A"}},
        "DeliverMessage": {"message_id": "msg_" + "3" * 16},
        "CheckRelayTarget": lambda args: ({"status": "ready"} if args["member_id"] in [*MEMBERS, STEWARD]
                                           else {"status": "unavailable", "reason": "not_member"}),
        "RelayRequest": {"status": relay_status},
    }
    inputs = {
        "arguments": {"members": MEMBERS, "steward": STEWARD, "threshold": threshold},
        # The completion names the Router input and its explicit immutable business reference.
        "event": {"id": "event_fedcba9876543210", "subject_resident_id": ROUTER, "payload": {"message_id": ASKED,
                  "input_business_ref": f"family-route/{FACADE}/message/{MESSAGE_ID}"}},
        "packet": {"key": "route", "message": {"text": prompt, "data": payload}},
        "endpoint": {},
    }
    return _run(builtins.FAMILY_ROUTE_RELAY_SCRIPT, inputs, results)


def _assert_router_request(calls, *, parts=PARTS, quote=None):
    assert [name for name, _ in calls] == ['GetRelayContext', 'DeliverMessage']
    assert calls[0][1] == {'resident_id': FACADE, 'message_id': MESSAGE_ID, 'section': 'request'}
    sent = calls[1][1]
    assert sent['resident_id'] == ROUTER
    assert sent['business_ref'] == f'family-route/{FACADE}/message/{MESSAGE_ID}'
    assert sent['message']['message_id'] == 'msg_d0660000000000010123456789abcdef'
    text = sent['message']['content_parts'][0]['text']
    prefix, opening, rest = text.partition('{')
    assert opening and 'GetRelayContext' in prefix
    facts = json.loads(opening + rest)
    assert facts['facade'] == FACADE and facts['message_id'] == MESSAGE_ID
    assert facts['sender'] == 'CASE-A' and facts['content'] == parts
    if quote is not None:
        assert facts['quote'] == quote
