"""Group isolation, durable admission and addressed public replies."""
import json
from unittest.mock import Mock

import pytest

from management_common.tasks.attempts import TaskFailure
from management_portal.features.telepus import telegram_support as group
from management_portal.features.telepus import group_support as support
from management_portal.features.telepus.router_core import RouterCore
from management_portal.features.telepus.telegram_adapter import TelegramAdapter
from tests.support.telepus_bridge_support import telepus_schema, claim_and_run, bind_contact

CFG = dict(resident="resident_111111111111", bridge="resident_222222222222", username="demo_bot",
           bot_id=81, group_ids=[-77], settings_revision="v1")


def message(text="😀 @Demo_bot 怎么安装", uid=44, parent=None, topic=15):
    msg = {"chat": {"id": -77, "type": "supergroup"}, "from": {"id": uid, "is_bot": False},
           "text": text, "message_id": 21, "message_thread_id": topic, "is_topic_message": True}
    if "@Demo_bot" in text:
        msg["entities"] = [{"type":"mention", "offset":3, "length":9}]
    if parent:
        msg["reply_to_message"] = {"message_id": parent, "from": {"id":81}}
        msg["message_id"] = 22
    return msg


@pytest.fixture
def adapter(telepus_schema, monkeypatch):
    monkeypatch.setattr(support, "setting", lambda name: CFG)
    router = RouterCore(schema=telepus_schema)
    router.store.init_schema()
    router.store.contact_actor = Mock(side_effect=AssertionError("personal identity lookup"))
    return TelegramAdapter(router)


def event(adapter, msg, uid=1):
    return adapter.handle_update({"message":msg,"update_id":uid})["status"]


def test_private_route(telepus_schema):
    router = RouterCore(schema=telepus_schema)
    router.store.init_schema()
    bind_contact(router.store, "44", "tester")
    router.dispatch_message = Mock(return_value={})
    adapter = TelegramAdapter(router)
    msg = message("hello") | {"chat":{"id":44,"type":"private"}}
    adapter.handle_update({"message": msg,"update_id":42}, dry_run=True)
    assert router.dispatch_message.call_args.kwargs["portal_actor"] == "tester"


def test_isolation(adapter, monkeypatch):
    for index, msg in enumerate([message("/history"), message("/route"), message("normal"),
                                 message("😀 @Demo_bot /stop"), message("x",parent=111),
                                 message() | {"chat":{"type":"group","id":-99}},
                                 message() | {"from":{"id":5,"is_bot":True}},
                                 message() | {"sender_chat":{}}, message() | {"forward_origin":{}},
                                 message() | {"chat":{"id":-77}}, message() | {"entities":[]}],1):
        assert event(adapter, msg, index) == "ignored"
    assert adapter.handle_update({"callback_query":{"message":message(),"data":"private"}})["status"] == "ignored"
    assert not adapter._still_acts_as({"chat_id":"-77","chat_type":"group"})
    monkeypatch.setattr(support,"setting",lambda name:None)
    assert event(adapter,message()) == "ignored"


class Portal:
    def __init__(self):
        self.delivered = []
        self.result = dict(kind="answer", answer="公开答复",review=None)
        self.snapshot = dict(backend="provider_api",settings_revision="v1",
                             settings=dict(prompt_injection=dict(preset="pure"),allow_request_permission=False,
                                           allow_subagents=False,prompt_context=dict(history=dict(enabled=False))))

    def call(self,actor,method,args,key=""):
        assert actor == CFG["bridge"] and args["resident_id"] == CFG["resident"]
        if method == "GetResidentTextInputSnapshot":
            return self.snapshot
        if method == "DeliverMessage":
            assert args["context_policy"] == "fresh"
            assert args["execution_constraints"] == {"context":"fresh","text_only":True}
            self.delivered.append(args["message"]["content_parts"][0]["text"])
            mid = args["message"]["message_id"]
            assert mid in key
            return dict(resident_id=CFG["resident"],message_id=mid)
        if method == "GetInputState":
            return dict(input_state=dict(state="completed",work=dict(state="completed"),reply_message_ids=["reply"]))
        assert method == "GetConversation"
        return dict(messages=[dict(message_id="reply",role="agent",reply_to_message_id=args["input_message_id"],
                                   author_id=CFG["resident"],content_parts=[dict(type="text",text=json.dumps(self.result))])])


def run(adapter, portal, index=21, fail=False):
    client = Mock()
    client.get_me.return_value = {"result":{"id":81,"username":"demo_bot"}}
    client.call.return_value = {"result":{"message_id":100+index}}
    if fail:
        client.call.side_effect = TimeoutError()
    task_id = group.digest("telegram",81,-77,index)
    def dispatch(job):
        result = group.advance(adapter.router.store,job,client,portal)
        if isinstance(result,TaskFailure):
            client.failure = result.reason
        else:
            assert result is None
    claim_and_run(group.KIND, task_id, dispatch)
    return client


def test_public_flow(adapter):
    portal = Portal()
    portal.result = dict(kind="bug",answer="公开答复",review=dict.fromkeys(support.FIELDS,"私下复核"))
    assert event(adapter,message()) == "support_queued"
    assert event(adapter,message()) == "duplicate"
    sent = run(adapter,portal).call.call_args.args[1]
    assert sent["text"] == "公开答复" and sent["message_thread_id"] == 15
    assert json.loads(sent["reply_parameters"])["message_id"] == 21
    assert "😀  怎么安装" in portal.delivered[0]
    assert event(adapter,message("追问",45,121),2) == "ignored"
    assert event(adapter,message("追问",44,121,19),3) == "ignored"
    assert event(adapter,message("追问",44,121),4) == "support_queued"
    run(adapter,portal,22)
    assert "公开答复" not in portal.delivered[1] and "私下复核" not in portal.delivered[1]


def test_safety(adapter):
    portal = Portal()
    assert event(adapter,message("/ask@demo_bot password=example")) == "support_queued"
    assert run(adapter,portal).call.call_args.args[1]["text"] == support.REDACT
    assert not portal.delivered
    assert support.split_result("progress") == (support.RETRY,None)
    assert support.split_result(json.dumps(portal.result | dict(answer="/share/private"))) == (support.RETRY,None)


def test_policy_change(adapter,monkeypatch):
    assert event(adapter,message()) == "support_queued"
    monkeypatch.setattr(support,"setting",lambda name:None)
    assert run(adapter,Portal()).failure == "Support route disabled"


def test_backend_change(adapter):
    assert event(adapter,message()) == "support_queued"
    portal = Portal()
    portal.snapshot["backend"] = "codex"
    assert "mismatch" in run(adapter,portal).failure
    assert not portal.delivered


def test_uncertain_send(adapter):
    assert event(adapter,message()) == "support_queued"
    assert "unavailable" in run(adapter,Portal(),fail=True).failure


def test_rate(adapter):
    for i in range(5):
        result = event(adapter,message() | {"message_id":21+i}, i+1)
        assert result == ("rate_limited" if i == 4 else "support_queued")


def test_reply_filter():
    def call(name, **args):
        if name == "GetInputState":
            return dict(input_state=dict(state="completed", work=dict(state="completed"), reply_message_ids=["x"]))
        return dict(messages=[dict(message_id="x", role="agent", reply_to_message_id="another-input",
                                   content_parts=[dict(type="text", text="private")])])
    assert support.observe(call, CFG["resident"], "my-input") == (support.RETRY, None)


def test_pending_work():
    def call(name, **args):
        assert name == "GetInputState"
        return dict(input_state=dict(state="completed", work=dict(state="running")))
    assert support.observe(call, CFG["resident"], "my-input") is None


def test_missing_receipt_never_retries(monkeypatch):
    monkeypatch.setattr(group, "current_attempt", lambda: {"progress":{"dispatch_started":True}})
    assert isinstance(group.run("test", {}), TaskFailure)


def test_dry_run_and_out_of_scope(adapter):
    result = adapter.handle_update({"message": message(), "update_id":9}, dry_run=True)
    assert result["status"] == "support_preview"
    assert event(adapter,message(),9) == "support_queued"
    assert event(adapter,message("/ask@other_bot example"),10) == "ignored"
