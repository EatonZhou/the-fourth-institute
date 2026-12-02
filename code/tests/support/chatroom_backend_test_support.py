"""Shared test fixtures for chatroom backend."""

from __future__ import annotations
import pytest
from management_portal.features.chatroom import backend as chatroom_backend
import management_portal.resources.isa as resource_isa


ALICE = "alice"


BOB = "bob"


CAROL = "carol"


DAVE = "dave"


HELPER = "resident_0123456789ab"


REVIEWER = "resident_1123456789ab"


class FakeLineage:
    """Stands in for SocietyService: records deliveries and answers input reads."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict, str, str]] = []
        self.inputs: dict[tuple[str, str], dict] = {}
        self.messages: dict[tuple[str, str], dict] = {}
        self.refuse: dict[str, str] = {}

    def __call__(self, instruction, arguments, caller, *, idempotency_key=""):
        self.calls.append((instruction, dict(arguments), caller, idempotency_key))
        resident_id = arguments["resident_id"]
        if instruction == "DeliverMessage":
            if resident_id in self.refuse:
                raise PermissionError(self.refuse[resident_id])
            message_id = arguments["message"]["message_id"]
            self.inputs.setdefault((resident_id, message_id), {"state": "queued", "reply_message_ids": []})
            return {"resident_id": resident_id, "message_id": message_id, "input_state": {"state": "queued"}}
        if instruction == "GetInputState":
            return {"input_state": dict(self.inputs[(resident_id, arguments["message_id"])])}
        if instruction == "GetMessage":
            return {"message": dict(self.messages[(resident_id, arguments["message_id"])])}
        raise AssertionError(instruction)

    def deliveries(self):
        return [call for call in self.calls if call[0] == "DeliverMessage"]

    def reply(self, resident_id: str, input_message_id: str, *texts: str, state: str = "completed") -> None:
        reply_ids = []
        for index, text in enumerate(texts):
            reply_id = f"msg_{index:02d}{input_message_id[4:20]}"
            self.messages[(resident_id, reply_id)] = {
                "message_id": reply_id,
                "role": "agent",
                "author_id": resident_id,
                "content_parts": [{"type": "text", "text": text}, {"type": "tool_call", "tool_name": "shell"}],
            }
            reply_ids.append(reply_id)
        self.inputs[(resident_id, input_message_id)] = {
            "state": state,
            "reply_message_ids": reply_ids,
            "error": {"message": "模型调用失败"} if state == "failed" else {},
        }


@pytest.fixture
def lineage(monkeypatch):
    fake = FakeLineage()
    monkeypatch.setattr(chatroom_backend, "_execute", fake)
    monkeypatch.setattr(chatroom_backend, "_portal_users", lambda: [
        {"username": ALICE, "status": "active"},
        {"username": BOB, "status": "active"},
        {"username": CAROL, "status": "disabled"},
        {"username": DAVE, "status": "active"},
    ])
    monkeypatch.setattr(chatroom_backend, "QUEUED_RETRY_AFTER_SECONDS", 0)
    published: list[tuple[str, list[str]]] = []
    progress_wakes: list[str] = []
    monkeypatch.setattr(
        chatroom_backend, "_publish",
        lambda room, *, fields, inbox=True: (
            published.append((room["chatroom_id"], list(room.get("members") or [])))
            if inbox else progress_wakes.append(room["chatroom_id"])
        ),
    )
    inboxes: list[list[str]] = []
    monkeypatch.setattr(chatroom_backend, "_publish_inbox", lambda users: inboxes.append(sorted(users)))
    uploads: dict[str, dict] = {}
    registered_uploads = set()
    def read_upload(upload_id):
        metadata = dict(uploads[upload_id])
        from management_common.directory.retention import RetentionStore
        if upload_id not in registered_uploads:
            RetentionStore().declare(resource_isa._upload_dir(upload_id), category='unused_upload', owner_id=upload_id)
            registered_uploads.add(upload_id)
        return metadata
    monkeypatch.setattr("management_portal.resources.upload_records.read_upload", read_upload)
    fake.published = published
    fake.progress_wakes = progress_wakes
    fake.inboxes = inboxes
    fake.uploads = uploads
    return fake


def text(value: str) -> list[dict]:
    return [{"type": "text", "text": value}]
