"""Bulk public principal avatars for visible chat authors.

:module: workbench.chat
"""
from collections import Counter
from types import SimpleNamespace

import pytest

from management_common.postgres.database import PostgresConnection
from management_portal.hatg.catalog.native_views import DECLARATIONS
from management_portal.identity import user_avatar
from management_portal.resources.collaboration_registry import CollaborationDescriptorStore
from management_portal.society_service import personal_assistant
from management_portal.society_service.resident import avatar as resident_avatar
from management_portal.web import native_view_isa, personal_ama
from management_portal.identity.presentation_store import get_portal_ui_state_store
from tests.core.web.test_user_avatar import image_payload
from tests.support.permission_test_support import permissions


def read(**arguments):
    declaration = next(d for d in DECLARATIONS if d.name == "GetDisplayAvatar")
    declaration.validate_arguments(arguments)
    return native_view_isa.display_avatar(SimpleNamespace(arguments=arguments, argument=arguments.get))


def test_portrait_only_never_resolves_entry_titles(monkeypatch):
    def unexpected(*args):
        pytest.fail("avatar-only read requested entry title metadata")

    monkeypatch.setattr(native_view_isa.account_avatars, "public_entry_title", unexpected)
    monkeypatch.setattr(native_view_isa.account_avatars, "public_entry_titles", unexpected)
    rid = "resident_000000000007"
    single = read(kind="principal", id=rid, include_title=False)
    assert single == {"avatar": None}
    assert read(kind="principal", ids=[rid, rid], include_title=False)["items"] == [single, single]


def test_public_author_batch_queries_and_freshness(monkeypatch):
    first, second, unassigned = [f"resident_{i:012x}" for i in (1, 2, 3)]
    registry = CollaborationDescriptorStore()
    for rid, title in [(first, "Published assistant"), (second, "Private branch name")]:
        registry.put({"resource_id": rid, "title": title, "attributes": {"personal_owner_id": "alice"}})
    associations = get_portal_ui_state_store()
    associations.put("alice", personal_ama.NAMESPACE, personal_ama.KEY, {"resident_id": second})
    associations.put("alice", personal_assistant.NAMESPACE, personal_ama.KEY, {"resident_id": first})
    user_avatar.user_avatar_store().update("alice", image_payload())
    resident_avatar.resident_avatar_store().update(first, {"kind": "sprite", "sprite_index": 12})
    ids = ["alice", first, second, unassigned, "alice", "portal", None, " ", [42],
           " " + first + " ", *[f"reader{i}" for i in range(90)]]
    expected = []
    for subject in ids:
        try:
            if not isinstance(subject, str):
                raise ValueError()
            expected.append(read(kind="principal", id=subject))
        except (ValueError, PermissionError):
            expected.append(None)
    calls = Counter()
    execute = PostgresConnection.execute

    def count(connection, statement, *args, **kwargs):
        for table in ("avatars", "discovery_descriptors", "associations"):
            if "FROM " + table + " " in statement:
                calls[table] += 1
                if table == "avatars":
                    assert "image" not in statement
        return execute(connection, statement, *args, **kwargs)

    monkeypatch.setattr(PostgresConnection, "execute", count)
    items = read(kind="principal", ids=ids)["items"]
    assert items == expected
    assert calls == {"avatars": 2, "discovery_descriptors": 1, "associations": 1}
    assert items[1]["title"] == "Published assistant" and items[2] == items[3] == {"avatar": None}
    associations.put("alice", personal_assistant.NAMESPACE, personal_ama.KEY, {"resident_id": second})
    assert "title" not in read(kind="principal", ids=[first])["items"][0]
    assert resident_avatar.resident_avatar_store().get_existing(unassigned) is None


@pytest.mark.parametrize("args", [{}, {"id": "a", "ids": []}, {"ids": None},
                                  {"ids": "invalid"}, {"kind": "lineage", "ids": ["a"]}])
def test_rejects_invalid_shape(args):
    from management_portal.hatg.contracts import InstructionError
    with pytest.raises((ValueError, InstructionError)):
        read(**{"kind": "principal", **args})
    assert read(kind="principal", ids=[]) == {"items": []}


@pytest.mark.parametrize("kind", ["lineage", "project"])
def test_scope_batches_reuse_public_metadata_in_input_order(kind, monkeypatch):
    """同类范围头像只查询一次，保持顺序并隔离无效项。"""
    from management_portal.identity import avatar_store
    assert read(kind=kind, ids=[]) == {"items": []}
    ids = [f"lineage_{i:012x}" for i in range(12)]
    store = avatar_store.scope_avatar_store()
    store.update(avatar_store.scope_subject(kind, ids[0]), {"kind": "sprite", "sprite_index": 3})
    queries = []
    execute = PostgresConnection.execute
    def count(connection, statement, *args, **kwargs):
        if "FROM avatars " in statement:
            queries.append(statement)
        return execute(connection, statement, *args, **kwargs)
    monkeypatch.setattr(PostgresConnection, "execute", count)
    result = read(kind=kind, ids=[*ids, " bad ", ids[0]])["items"]
    assert len(queries) == 1 and "image" not in queries[0]
    assert result[-2] is None and result[-1] == result[0] == {"avatar": avatar_store.sprite(3)}
    assert all(row == {"avatar": None} for row in result[1:12])
    queries.clear()
    large = [f"lineage_{i:012x}" for i in range(1, 201)] + [ids[0], ids[0]]
    values = read(kind=kind, ids=large)["items"]
    assert len(queries) == 3 and len(values) == len(large)
    assert values[-2:] == [result[0], result[0]]


def test_bad_metadata_only_affects_its_author(monkeypatch):
    from management_portal.identity.avatar_database import DatabaseAvatarStore
    project = DatabaseAvatarStore._avatar

    def project_row(store, subject, row):
        if subject == "broken":
            raise TypeError("bad avatar metadata")
        return project(store, subject, row)

    monkeypatch.setattr(DatabaseAvatarStore, "_avatar", project_row)
    ids = ["broken", "good", "broken", "resident_000000000007"]
    assert read(kind="principal", ids=ids)["items"] == [
        None, read(kind="principal", id="good"), None, {"avatar": None}]


def test_current_instruction_permission_applies_to_batch(permissions):
    from management_portal.hatg.contracts import InstructionCall, InstructionContext
    from management_portal.web.web_isa import build_kernel

    permissions.users("alice")
    permissions.grant("alice", "@portal", "@free")
    kernel = build_kernel()
    context = InstructionContext("alice", "web")
    call = InstructionCall("GetDisplayAvatar", {"kind": "principal", "ids": ["bob", "bob"]})
    from management_portal.hatg.page_admission import PageAdmission, bind
    assert kernel.execute(call, context).error["code"] == "instruction.forbidden"
    with bind(PageAdmission(call, "alice", "web", "session")):
        result = kernel.execute(call, context)
    assert result.result == {"items": [read(kind="principal", id="bob")] * 2}, result.error
    permissions.deny("alice", "@portal", "@free")
    with bind(PageAdmission(call, "alice", "web", "session")):
        denied = kernel.execute(call, context)
    assert denied.error["code"] == "instruction.not_found" and denied.result is None


def test_avatar_requests_keep_order_across_batches(monkeypatch):
    targets = [f'resident_{i:012x}' for i in range(205)]
    calls = []
    def display(items):
        calls.append(len(items))
        return {key: {'avatar': key} for key in items}
    monkeypatch.setattr(native_view_isa.account_avatars.resident_avatar, 'resident_avatar_store',
                        lambda: SimpleNamespace(display_many=display))
    ids = targets + [targets[0]]
    assert read(kind='principal', ids=ids, include_title=False)['items'] == [{'avatar': key} for key in ids]
    assert calls == [100, 100, 5]
