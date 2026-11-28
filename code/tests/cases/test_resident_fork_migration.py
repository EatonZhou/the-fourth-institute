"""Fork storage conversion is explicit, transactional and idempotent.

:module: resident.fork-handoff
"""
import pytest
from tests.cases.resident_execution_test_support import resident_record
from management_portal.society_service import resident_catalog, resident_storage
from scripts.migrate_resident_fork_modes import migrate


@pytest.fixture
def migration_database(resident_record):
    from uuid import uuid4
    from management_common.portal_database import portal_database
    db = portal_database(schema="fork_probe_" + uuid4().hex[:8])
    with db.transaction() as connection:
        connection.execute("CREATE TABLE resident_derivations(resident_id TEXT PRIMARY KEY,fork_mode TEXT,recent_rounds BIGINT,source_message_id TEXT)")
        connection.execute("INSERT INTO resident_derivations(resident_id) VALUES (%s)", (resident_record["resident_id"],))
    try:
        yield db, resident_record["resident_id"]
    finally:
        db.write(lambda c:c.execute("DROP TABLE resident_derivations"))


def test_migration_adds_count_and_converts_legacy_records_only_on_apply(migration_database):
    db, rid = migration_database
    with db.transaction() as connection:
        connection.execute("ALTER TABLE resident_derivations DROP COLUMN recent_rounds")
        connection.execute("UPDATE resident_derivations SET fork_mode='recent-37' WHERE resident_id=%s", (rid,))
    assert migrate(db) == {"column_added": True, "records_changed": 1, "committed": False}
    with db.read() as connection:
        assert connection.execute("SELECT fork_mode FROM resident_derivations WHERE resident_id=%s", (rid,)).fetchone()[0] == "recent-37"
        assert not connection.execute("SELECT 1 FROM information_schema.columns WHERE table_schema=current_schema() AND table_name='resident_derivations' AND column_name='recent_rounds'").fetchone()
    assert migrate(db, apply=True) == {"column_added": True, "records_changed": 1, "committed": True}
    with db.read() as connection:
        row = connection.execute("SELECT fork_mode,recent_rounds FROM resident_derivations WHERE resident_id=%s", (rid,)).fetchone()
        assert (row["fork_mode"], row["recent_rounds"]) == ("recent", 37)
    assert migrate(db, apply=True) == {"column_added": False, "records_changed": 0, "committed": True}


def test_conflicting_count_aborts_migration_without_rewriting(migration_database):
    db, rid = migration_database
    db.write(lambda c:c.execute("UPDATE resident_derivations SET fork_mode='recent-5',recent_rounds=8 WHERE resident_id=%s", (rid,)))
    with pytest.raises(ValueError, match="conflict"):
        migrate(db, apply=True)
    with db.read() as connection:
        row = connection.execute("SELECT fork_mode,recent_rounds FROM resident_derivations WHERE resident_id=%s", (rid,)).fetchone()
        assert (row["fork_mode"], row["recent_rounds"]) == ("recent-5", 8)


def test_unfinished_legacy_creation_must_be_resolved_before_migration(migration_database):
    from management_portal.society_service.creation_intents import CreationIntent
    db, _ = migration_database
    intent = CreationIntent("resident", "CASE-A", {"payload": {"source_context_mode": "5"}}, "legacy")
    with intent.open(lambda: {"record": {"fork_mode": "recent-5"}}):
        pass
    with pytest.raises(ValueError, match="--intent-id"):
        migrate(db, apply=True)
    from management_portal.society_service.creation_intents import inspect_fork_intents
    from management_portal.society_service.resident_fork_migration import canonical_record
    with db.read() as connection:
        candidates = inspect_fork_intents(connection, canonical_record)
    item = next(row for row in candidates if row["operation_id"] == intent.key)
    assert item["convertible"] is True and item["needs_conversion"] is True
    assert "request" not in item and "snapshot" not in item
    before = dict(intent.snapshot)
    preview = migrate(db, intent_ids=[intent.key])
    assert preview["intents_changed"] == 1 and preview["committed"] is False
    intent.refresh()
    assert intent.snapshot == before
    applied = migrate(db, apply=True, intent_ids=[intent.key])
    assert applied["intents_changed"] == 1
    intent.refresh()
    assert intent.snapshot == {"record": {"fork_mode": "recent", "recent_rounds": 5}}
    # Same actor, operation ID and lifecycle reopen the converted request;
    # no new identity, completion, cancellation or runtime work was created.
    replay = CreationIntent("resident", "CASE-A", {"payload": {"fork_mode": "recent", "recent_rounds": 5}}, "legacy")
    assert replay.key == intent.key
    with replay.open(lambda: pytest.fail("must reuse the frozen request")):
        assert replay.snapshot == intent.snapshot
    assert migrate(db, apply=True, intent_ids=[intent.key])["intents_changed"] == 0


@pytest.mark.parametrize("value", [{"fork_mode": "recent-5"}, {"fork_mode": "5"},
    {"fork_mode": "recent"}, {"fork_mode": "recent", "recent_rounds": True},
    {"fork_mode": "full", "recent_rounds": 2}])
def test_record_owner_rejects_noncanonical_modes(value):
    with pytest.raises(ValueError):
        resident_storage.validate_record_fields(value)


@pytest.mark.parametrize("mode,cutoff,expected,count", [
    ("native", None, "full", None), ("local", None, "full", None),
    ("historical_native", None, "full", None), ("historical_adoption", None, "full", None),
    ("historical_selected", "msg_cutoff", "message", None), ("5", None, "recent", 5),
    ("10", None, "recent", 10)])
def test_owner_converts_historical_modes_with_their_existing_boundary(migration_database, mode, cutoff, expected, count):
    db, rid = migration_database
    db.write(lambda c:c.execute("UPDATE resident_derivations SET fork_mode=%s,source_message_id=%s WHERE resident_id=%s", (mode, cutoff, rid)))
    assert migrate(db, apply=True)["records_changed"] == 1
    with db.read() as connection:
        row = connection.execute("SELECT fork_mode,recent_rounds,source_message_id FROM resident_derivations WHERE resident_id=%s", (rid,)).fetchone()
        assert (row["fork_mode"], row["recent_rounds"], row["source_message_id"]) == (expected, count, cutoff)


def test_owner_refuses_to_guess_a_missing_historical_cutoff(migration_database):
    db, rid = migration_database
    db.write(lambda c:c.execute("UPDATE resident_derivations SET fork_mode='historical_selected' WHERE resident_id=%s", (rid,)))
    with pytest.raises(ValueError, match="cannot infer"):
        migrate(db, apply=True)


def test_unknown_pending_intent_is_never_implicitly_recovered(migration_database):
    from management_portal.society_service.creation_intents import CreationIntent
    db, _ = migration_database
    intent = CreationIntent("resident", "CASE-A", {"payload": {"source_context_mode": "invented"}}, "unknown")
    with intent.open(lambda: {"record": {"fork_mode": "full"}, "frozen_context": ["unchanged"]}):
        pass
    with pytest.raises(ValueError, match="Unknown legacy"):
        migrate(db, apply=True, intent_ids=[intent.key])
    intent.refresh()
    assert intent.snapshot == {"record": {"fork_mode": "full"}, "frozen_context": ["unchanged"]}


def test_missing_intent_id_aborts_owner_migration(migration_database):
    db, _ = migration_database
    with pytest.raises(ValueError, match="absent or closed"):
        migrate(db, apply=True, intent_ids=["resident:unknown"])
