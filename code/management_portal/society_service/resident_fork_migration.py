"""Explicit owner migration of persisted Fork modes; never used by readers."""
from __future__ import annotations

from .resident_fork_modes import selection


def canonical_record(record):
    result = dict(record)
    mode = result.get("fork_mode")
    if mode in {"native", "local", "historical_native", "historical_adoption"}:
        result["fork_mode"] = "full"
    elif mode == "historical_selected":
        if not result.get("source_message_id"):
            raise ValueError("historical_selected needs an explicit source_message_id; cannot infer the historical cutoff")
        result["fork_mode"] = "message"
    count = mode[7:] if isinstance(mode, str) and mode.startswith("recent-") else mode if mode in ("5", "10") else ""
    if count and count.isascii() and count.isdecimal():
        rounds = int(count)
        if result.get("recent_rounds") is not None and result["recent_rounds"] != rounds:
            raise ValueError("Fork mode and recent_rounds conflict")
        result.update(fork_mode="recent", recent_rounds=rounds)
    if result.get("fork_mode"):
        selection(result["fork_mode"], result.get("recent_rounds"))
    elif result.get("recent_rounds") is not None:
        raise ValueError("recent_rounds requires fork_mode=recent")
    return result


def migrate(connection, *, intent_ids=()):
    """The caller owns one transaction and decides preview versus commit."""
    connection.execute("SELECT pg_advisory_xact_lock(hashtextextended(current_schema() || ':schema-init', 0))")
    columns = {row["column_name"]: dict(row) for row in connection.execute(
        "SELECT column_name,data_type,is_nullable FROM information_schema.columns "
        "WHERE table_schema=current_schema() AND table_name='resident_derivations'").fetchall()}
    if any(columns.get(name, {}).get("data_type") != "text" for name in ("resident_id", "fork_mode", "source_message_id")):
        raise ValueError("Fork migration requires resident_derivations with text resident_id and fork_mode")
    added = "recent_rounds" not in columns
    if not added and (columns["recent_rounds"]["data_type"] not in {"integer", "bigint"} or columns["recent_rounds"]["is_nullable"] != "YES"):
        raise ValueError("recent_rounds must be a nullable integer")
    if added:
        connection.execute("ALTER TABLE resident_derivations ADD COLUMN recent_rounds BIGINT")
    from .creation_intents import migrate_fork_intents
    intents_changed = migrate_fork_intents(connection, canonical_record, operation_ids=intent_ids)
    changed = 0
    for row in connection.execute("SELECT resident_id,fork_mode,recent_rounds,source_message_id FROM resident_derivations ORDER BY resident_id FOR UPDATE").fetchall():
        current = dict(row)
        try:
            migrated = canonical_record(current)
        except ValueError as error:
            raise ValueError(f"{current['resident_id']}: {error}") from error
        if migrated == current:
            continue
        connection.execute("UPDATE resident_derivations SET fork_mode=%s,recent_rounds=%s WHERE resident_id=%s",
                           (migrated["fork_mode"], migrated.get("recent_rounds"), current["resident_id"]))
        changed += 1
    return {"column_added": added, "records_changed": changed,
            **({"intents_changed": intents_changed} if intent_ids else {})}


def inspect_fork_records(connection):
    """Read the complete derivation catalog without DDL, locks or conversion.

    Eligibility here covers the record only, not creation intents or the
    availability of an execution owner's frozen context. Never infer a missing
    cutoff from timestamps, a title or a child's current conversation.
    """
    columns = {row["column_name"] for row in connection.execute(
        "SELECT column_name FROM information_schema.columns "
        "WHERE table_schema=current_schema() AND table_name='resident_derivations'").fetchall()}
    required = {"resident_id", "fork_mode", "source_message_id"}
    if not required <= columns:
        raise ValueError("Fork diagnostics requires resident_derivations with resident_id, fork_mode and source_message_id")
    fields = ["resident_id", "fork_mode", "source_message_id"]
    fields += [name for name in ("recent_rounds", "source_resident_id", "context_source_resident_id", "forked_from_at") if name in columns]
    records = []
    for row in connection.execute("SELECT " + ",".join(fields) + " FROM resident_derivations ORDER BY resident_id").fetchall():
        current = dict(row)
        current.setdefault("recent_rounds", None)
        item = dict(current)
        try:
            converted = canonical_record(current)
        except ValueError as error:
            item.update(convertible=False, reason=str(error))
            if current.get("fork_mode") == "historical_selected" and not current.get("source_message_id"):
                item["evidence_required"] = "Original source message boundary and frozen selection proving the canonical message window"
        else:
            item.update(convertible=True, needs_conversion=converted != current,
                        target_fork_mode=converted.get("fork_mode"), target_recent_rounds=converted.get("recent_rounds"))
        records.append(item)
    return {"recent_rounds_column_present": "recent_rounds" in columns, "records": records}
