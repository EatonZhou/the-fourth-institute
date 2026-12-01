"""Old Family snapshots expand transactionally in a disposable PostgreSQL schema."""

import pytest

from management_common.json_columns import json_text
from management_portal.society_service.family import relay_storage
from management_portal.society_service.state_store import get_lineage_data_store
from tests.support.resident_execution_test_support import (
    input_delivery,
    resident_record,
)  # noqa: F401


def test_existing_facade_expands_once_and_expires(input_delivery):
    store = get_lineage_data_store()
    lineage, owner = input_delivery["lineage_id"], input_delivery["resident_id"]
    document = {
        "links": {
            str(i): {"resident_id": owner, "message_id": str(i)} for i in range(1000)
        },
        "continuations": {"3": {"previous_round": None}},
        "reassignments": {"3": [{"status": "initial"}, {"status": "accepted"}]},
        "supervision": {"retired": True},
    }
    with store.database.transaction() as c:
        c.execute(
            "CREATE TABLE family_relays(lineage_id text,resident_id text,relay_json text)"
        )
        c.execute(
            "INSERT INTO family_relays VALUES(%s,'absent-owner',%s)",
            (lineage, json_text(document)),
        )
        c.execute(
            "INSERT INTO family_relays VALUES(%s,%s,%s)",
            (lineage, owner, json_text(document)),
        )
        relay_storage.install(c)
        relay_storage.install(c)
        assert (
            c.execute(
                "SELECT count(*) AS n FROM family_relay_entries WHERE resident_id=%s",
                (owner,),
            ).fetchone()["n"]
            == 1003
        )
    repo = store.family_relays
    assert repo.links_for({owner: ["3", "998"]}) == {
        owner: {k: document["links"][k] for k in ("3", "998")}
    }
    assert (
        repo.get(lineage, owner, sections=["reassignments"])["reassignments"]
        == document["reassignments"]
    )
    with store.database.transaction() as c:
        c.execute(
            """UPDATE family_relay_entries SET expires_at=now()+interval '2 days'
            WHERE section='reassignments' AND resident_id=%s AND ordinal=2""",
            (owner,),
        )
        c.execute(
            """UPDATE family_relay_entries SET expires_at=now()
            WHERE section='reassignments' AND resident_id=%s AND ordinal=1""",
            (owner,),
        )
    with repo.transaction(
        lineage, owner, sections=["reassignments"], messages=["3"]
    ) as state:
        state["reassignments"]["3"].append({"status": "pending"})
    with store.database.read() as c:
        rows = c.execute(
            """SELECT ordinal,expires_at < now()+interval '3 days' AS earlier
            FROM family_relay_entries WHERE section='reassignments' AND resident_id=%s AND expires_at>now()
            ORDER BY ordinal""",
            (owner,),
        ).fetchall()
        assert [(r["ordinal"], r["earlier"]) for r in rows] == [(2, True), (3, False)]
    repo.register_continue(lineage, owner, "next")
    with repo.transaction(lineage, owner, messages=["next"]) as state:
        state["recoveries"]["next"] = {"status": "selected", "request_message_id": "3"}
    repo.register_continue(lineage, owner, "next")
    assert repo.recoveries_for(owner, ["3"])["next"]["status"] == "selected"
    with store.database.transaction() as c:
        c.execute(
            "UPDATE family_relay_entries SET expires_at=now() WHERE resident_id=%s AND message_id='3'",
            (owner,),
        )
    assert not repo.get(lineage, owner, messages=["3"])
    repo.prune()
    with store.database.read() as c:
        assert not c.execute(
            "SELECT 1 FROM family_relay_entries WHERE resident_id=%s AND message_id='3'",
            (owner,),
        ).fetchone()


@pytest.mark.parametrize("scope", ["resident", "lineage"])
def test_purge_clears_owned_rows(input_delivery, scope):
    store = get_lineage_data_store()
    owner, lineage = input_delivery["resident_id"], input_delivery["lineage_id"]
    store.family_relays.register_continue(lineage, owner, "m")
    with store.database.transaction() as c:
        c.execute(
            "INSERT INTO family_chat_inputs(facade_id,message_id) VALUES(%s,'m')",
            (owner,),
        )
        if scope == "lineage":
            relay_storage.purge_lineage(c, lineage)
        else:
            relay_storage.purge_resident(c, owner)
        assert not c.execute(
            "SELECT 1 FROM family_chat_inputs WHERE facade_id=%s", (owner,)
        ).fetchone()
    assert not store.family_relays.get(lineage, owner)


def test_family_tombstone_is_purged_only_after_its_publication(input_delivery):
    from management_portal.society_service.family import storage

    store = get_lineage_data_store()
    lineage = input_delivery["lineage_id"]
    rid = "family_123456789abc"
    with store.database.transaction() as c:
        c.execute(
            """INSERT INTO families(family_id,lineage_id,title,goal,resource_id,created_at,updated_at,deleted_at)
            VALUES('fbi_retired',%s,'gone','',%s,now(),now(),'2026-01-01T00:00:00Z')""",
            (lineage, rid),
        )
        desc = {
            "resource_id": rid,
            "status": "deleted",
            "deleted_at": "2025-01-01T00:00:00Z",
        }
        storage.confirm_deletions(c, [desc])
        assert c.execute(
            "SELECT 1 FROM families WHERE resource_id=%s", (rid,)
        ).fetchone()
        storage.confirm_deletions(c, [{**desc, "deleted_at": "2026-01-01T00:00:00Z"}])
        assert not c.execute(
            "SELECT 1 FROM families WHERE resource_id=%s", (rid,)
        ).fetchone()


def test_migration_error_keeps_the_original_ledger(input_delivery):
    from psycopg.errors import InvalidParameterValue

    store = get_lineage_data_store()
    lineage, owner = input_delivery["lineage_id"], input_delivery["resident_id"]
    with store.database.transaction() as c:
        c.execute(
            "CREATE TABLE family_relays(lineage_id text,resident_id text,relay_json jsonb)"
        )
        c.execute(
            "INSERT INTO family_relays VALUES(%s,%s,%s)",
            (
                lineage,
                owner,
                json_text(
                    {
                        "links": {"root": {"message_id": "copy"}},
                        "route_restorations": {"root": 4},
                    }
                ),
            ),
        )
    with pytest.raises(InvalidParameterValue):
        with store.database.transaction() as c:
            relay_storage.install(c)
    with store.database.read() as c:
        assert c.execute(
            "SELECT relay_json FROM family_relays WHERE resident_id=%s", (owner,)
        ).fetchone()["relay_json"]["route_restorations"] == {"root": 4}
    assert not store.family_relays.links_for({owner: ["root"]})
