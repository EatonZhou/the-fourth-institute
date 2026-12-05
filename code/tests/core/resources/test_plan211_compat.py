"""Offline migration and replay of allocations without a preallocated Resident."""
import copy

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
import pytest

from management_common.portal.database import portal_database_url
from management_portal.features.wall import store as wall
from management_portal.permission_system.scheme.compiler import SchemeError, compile_scheme, rules_digest
from management_portal.permission_system.scheme.repository import builtin_documents, install_published_builtins
from management_portal.society_service.creation_intents import CreationIntent
from scripts.migrations import plan211_compat as migration


def test_migrate_only_due_unallocated_attempt_and_retired_basis():
    wall.install()
    documents = builtin_documents()
    install_published_builtins(documents)
    current = documents["default"]
    old = copy.deepcopy(current)
    old["trees"]["R"]["nodes"].extend([
        {"id": "@deliverable_drafts", "parent": "@portal"},
        {"id": "@project_deliverable", "parent": "@project", "each": "deliverable",
         "under": "project", "otherwise": "@deliverable_drafts"}])
    old["entries"].append({"id": "deliverable_creator", "effect": "permit", "relation": "creator",
                           "a": "@admin", "r": "@project_deliverable"})
    with pytest.raises(SchemeError):
        compile_scheme(old, before=True)
    conflict = copy.deepcopy(old)
    conflict["trees"]["R"]["nodes"].append({"id": "@live", "parent": "@deliverable_drafts"})
    with pytest.raises(ValueError, match="depends"):
        migration.current_basis(conflict)
    request = {"payload": {"title": "test"}}
    intent = CreationIntent("resident", "author", request, "old-admission")
    payload = {"request": request, "allocation": {}, "journal_id": None,
               "scope_id": "", "society_creation": True}
    live = CreationIntent("resident", "another-member", request, "current-admission")
    allocated = {"resident_id": "resident_00000000c012", "lineage_id": "lineage_00000000c012"}
    with live.open(lambda: allocated):
        pass
    jobs = migration.relation("business_tasks", "tasks")
    instances = migration.relation("permission", "scheme_instances")
    with psycopg.connect(portal_database_url(), row_factory=dict_row) as c:
        c.execute(f"""INSERT INTO {jobs}(kind,task_id,owner_service,payload,deadline_at)
            VALUES('resource-creation',%s,'ResourceService',%s,now()+interval '1 hour')""",
                  (intent.key, Jsonb(payload)))
        c.execute(f"""INSERT INTO {instances}(scheme_id,rules_digest,rules) VALUES ('default',%s,%s)
            ON CONFLICT(scheme_id) DO UPDATE SET rules=excluded.rules,rules_digest=excluded.rules_digest""",
                  (rules_digest(old), Jsonb(old)))
        c.commit()
        plan = migration.execute(c, "dry-run")
        assert not plan["admissions"][0]["eligible"]
        with pytest.raises(ValueError, match="no confirmed allocation"), intent.open(
            lambda: pytest.fail("legacy admission reallocated")
        ):
            pytest.fail("legacy admission resumed")
        assert migration.execute(c, "dry-run") == plan
        changed = CreationIntent("resident", "author", {"payload": {}}, "old-admission")
        with pytest.raises(ValueError, match="different arguments"), changed.open(
            lambda: pytest.fail("request was replaced")
        ):
            pytest.fail("different request resumed")
        with pytest.raises(ValueError, match="deadline"):
            migration.execute(c, "apply", plan)
        c.rollback()
        c.execute(f"UPDATE {jobs} SET deadline_at=now()-interval '1 second' WHERE task_id=%s", (intent.key,))
        c.commit()
        new = migration.execute(c, "dry-run")
        assert new["admissions"][0]["eligible"]
        assert new["bases"][0]["id"] == "default"
        with pytest.raises(ValueError, match="different database"):
            migration.execute(c, "apply", {**new, "database": {}})
        c.rollback()
        with pytest.raises(ValueError, match="Review changed"):
            migration.execute(c, "apply", plan)
        c.rollback()
        c.execute(f"UPDATE {jobs} SET subject='resident_00000000c014' WHERE task_id=%s", (intent.key,))
        with pytest.raises(ValueError, match="Unrecognized creation identity"):
            migration.execute(c, "apply", new)
        c.rollback()
        migration.execute(c, "apply", new)
        c.commit()
        assert migration.execute(c, "apply", new)["verified"]
        assert migration.execute(c, "verify", new) == {"verified": True, "bases": 1, "admissions": 1}
        assert c.execute(f"SELECT rules FROM {instances} WHERE scheme_id='default'").fetchone()["rules"] == current
        assert not migration.execute(c, "dry-run")["admissions"]
    with live.open(lambda: pytest.fail("reallocated a current intent")):
        assert live.snapshot == allocated
    with pytest.raises(ValueError, match="requires review"), intent.open(lambda: pytest.fail("reallocated")):
        pass


@pytest.mark.parametrize("changed", ["actor", "subject", "journal_id"])
def test_retry_requires_the_original_actor_subject_and_journal(changed):
    from psycopg import sql

    intent = CreationIntent("resident", "owner", {"payload": {"title": "test"}}, "bound-" + changed)
    with intent.open(lambda: {"resident_id": "resident_00000000c015", "lineage_id": "lineage_00000000c015"}):
        pass
    jobs = migration.relation("business_tasks", "tasks")
    with psycopg.connect(portal_database_url()) as c:
        if changed == "journal_id":
            c.execute(f"UPDATE {jobs} SET payload=jsonb_set(payload,'{{journal_id}}',to_jsonb(%s::text)) WHERE task_id=%s",
                      ("another-operation", intent.key))
        else:
            c.execute(sql.SQL(f"UPDATE {jobs} SET {{}}=%s WHERE task_id=%s").format(sql.Identifier(changed)),
                      ("another-owner", intent.key))
    with pytest.raises(ValueError, match="no confirmed allocation"), intent.open(lambda: pytest.fail("reallocated")):
        pytest.fail("different allocation resumed")
