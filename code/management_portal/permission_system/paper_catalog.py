"""Incremental invalidation for the Paper catalogue's ResolveResource policy.

The feed supplies candidates only. The catalogue checks each candidate with
the current read policy and decides what can be sent to the client.
"""
from __future__ import annotations

from datetime import datetime, timezone
from hashlib import sha256
import json
import re

INSTRUCTION = "ResolveResource"
PAGE_SIZE = 64  # One page for edits and one for expirations.
PAPER_ID = r"^paper_[0-9a-f]{12}$"

# The deferred triggers cover direct SQL credential lifecycle writes as well
# as Store methods. The clock row serializes publication in commit order,
# after the writer has finished its usual permission and resource updates.
DDL = """
CREATE TABLE IF NOT EXISTS {s}.paper_access_clock (
    singleton BOOLEAN PRIMARY KEY CHECK (singleton),
    revision BIGINT NOT NULL
);
CREATE TABLE IF NOT EXISTS {s}.paper_access_changes (
    scheme_id TEXT NOT NULL,
    p_node TEXT NOT NULL,
    a_node TEXT NOT NULL,
    r_node TEXT NOT NULL,
    revision BIGINT NOT NULL,
    PRIMARY KEY (scheme_id, p_node, a_node, r_node)
);
CREATE INDEX IF NOT EXISTS paper_access_changes_delta
    ON {s}.paper_access_changes (scheme_id, p_node, a_node, revision);
CREATE INDEX IF NOT EXISTS paper_access_expiry
    ON {s}.scheme_entries (scheme_id, p_node, a_node, expires_at, entry_id)
    WHERE NOT disabled AND expires_at IS NOT NULL;
CREATE INDEX IF NOT EXISTS paper_access_scope_page
    ON {s}.scheme_nodes (scheme_id, (encode(sha256(id::bytea), 'hex')))
    WHERE tree = 'R' AND kind = 'paper';

CREATE OR REPLACE FUNCTION {s}.mark_paper_access_change(
    scheme TEXT, p TEXT, a TEXT, r TEXT
) RETURNS void LANGUAGE plpgsql AS $$
DECLARE tick BIGINT;
BEGIN
    INSERT INTO {s}.paper_access_clock VALUES (TRUE, 1)
    ON CONFLICT (singleton) DO UPDATE SET revision = {s}.paper_access_clock.revision + 1
    RETURNING revision INTO tick;
    INSERT INTO {s}.paper_access_changes VALUES (scheme, p, a, r, tick)
    ON CONFLICT (scheme_id, p_node, a_node, r_node)
    DO UPDATE SET revision = EXCLUDED.revision;
END $$;

CREATE OR REPLACE FUNCTION {s}.track_paper_access_grant() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP <> 'INSERT' AND NOT OLD.disabled THEN
        PERFORM {s}.mark_paper_access_change(OLD.scheme_id, OLD.p_node, OLD.a_node, OLD.r_node);
    END IF;
    IF TG_OP <> 'DELETE' AND NOT NEW.disabled THEN
        IF TG_OP <> 'UPDATE' OR OLD.disabled
            OR (OLD.scheme_id, OLD.p_node, OLD.a_node, OLD.r_node)
                IS DISTINCT FROM (NEW.scheme_id, NEW.p_node, NEW.a_node, NEW.r_node) THEN
            PERFORM {s}.mark_paper_access_change(NEW.scheme_id, NEW.p_node, NEW.a_node, NEW.r_node);
        END IF;
    END IF;
    RETURN NULL;
END $$;

CREATE OR REPLACE FUNCTION {s}.track_paper_access_path() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        PERFORM {s}.mark_paper_access_change(OLD.scheme_id, '', '', OLD.id);
    ELSE
        PERFORM {s}.mark_paper_access_change(NEW.scheme_id, '', '', NEW.id);
    END IF;
    RETURN NULL;
END $$;

DROP TRIGGER IF EXISTS paper_access_grant_write ON {s}.scheme_entries;
CREATE CONSTRAINT TRIGGER paper_access_grant_write AFTER INSERT OR DELETE ON {s}.scheme_entries
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION {s}.track_paper_access_grant();
DROP TRIGGER IF EXISTS paper_access_grant_update ON {s}.scheme_entries;
CREATE CONSTRAINT TRIGGER paper_access_grant_update AFTER UPDATE ON {s}.scheme_entries
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW
    WHEN ((OLD.effect, OLD.p_node, OLD.a_node, OLD.r_node, OLD.disabled, OLD.expires_at)
        IS DISTINCT FROM (NEW.effect, NEW.p_node, NEW.a_node, NEW.r_node, NEW.disabled, NEW.expires_at))
    EXECUTE FUNCTION {s}.track_paper_access_grant();

DROP TRIGGER IF EXISTS paper_access_path_insert ON {s}.scheme_nodes;
CREATE CONSTRAINT TRIGGER paper_access_path_insert AFTER INSERT ON {s}.scheme_nodes
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW WHEN (NEW.tree = 'R' AND NEW.kind = 'paper')
    EXECUTE FUNCTION {s}.track_paper_access_path();
DROP TRIGGER IF EXISTS paper_access_path_delete ON {s}.scheme_nodes;
CREATE CONSTRAINT TRIGGER paper_access_path_delete AFTER DELETE ON {s}.scheme_nodes
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW WHEN (OLD.tree = 'R' AND OLD.kind = 'paper')
    EXECUTE FUNCTION {s}.track_paper_access_path();
DROP TRIGGER IF EXISTS paper_access_path_update ON {s}.scheme_nodes;
CREATE CONSTRAINT TRIGGER paper_access_path_update AFTER UPDATE ON {s}.scheme_nodes
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW
    WHEN (NEW.tree = 'R' AND (NEW.kind = 'paper' OR OLD.kind = 'paper')
        AND (OLD.path, OLD.kind) IS DISTINCT FROM (NEW.path, NEW.kind))
    EXECUTE FUNCTION {s}.track_paper_access_path();
"""

# A change can match a fixed ResolveResource check even if its R node holds
# no papers. Other R nodes need either a Paper ID or a current Paper descendant.
_RELEVANT_SCOPE = """
    AND (e.r_node = ANY(%s) OR e.r_node ~ %s OR EXISTS (
        SELECT 1 FROM {s}.scheme_nodes n
        WHERE n.scheme_id = e.scheme_id AND n.tree = 'R' AND n.kind = 'paper'
          AND n.path @> ARRAY[e.r_node]
    ))
"""


def _scope(scheme, engine, principal, connection):
    store = engine.store
    represented = engine.represents(principal) if engine.represents else ""
    subjects = [principal, represented] if represented else [principal]
    paths = store.paths("P", subjects, connection)
    principals = list(dict.fromkeys(node for subject in subjects
                                   for node in engine.path("P", subject, paths.get(subject))))
    slots = scheme.slots(INSTRUCTION)
    action_paths = sorted({engine.a_path(slot.element) for slot in slots
                           if slot.argument == "address" and not slot.via and not slot.place})
    actions = sorted({node for path in action_paths for node in path})
    fixed = [(slot.element, slot.resource) for slot in slots if slot.resource]
    if not slots:
        fixed = [(INSTRUCTION, scheme.unmapped_resource)]
    resources = store.paths("R", [resource for _, resource in fixed], connection)
    fixed_paths = sorted({(engine.a_path(action), engine.path("R", resource, resources.get(resource)))
                          for action, resource in fixed})
    global_scopes = {(a, r) for action_path, resource_path in fixed_paths for a in action_path for r in resource_path}
    # Resources with no stored placement use the engine's default R path.
    # An edit on any of these ancestors can affect the entire unplaced set.
    fallback = engine.path("R", "paper_000000000000")[:-1]
    global_scopes.update((a, r) for a in actions for r in fallback)
    return principals, actions, global_scopes, [action_paths, fixed_paths, fallback]


def _finish(cursor, ids=(), *, reset=False, more=False):
    return {"cursor": cursor, "ids": list(dict.fromkeys(ids)), "reset": reset, "more": more}


def _fingerprint(value):
    return sha256(json.dumps(value, separators=(",", ":")).encode()).hexdigest()


def _position(cursor, key, length):
    value = cursor.get(key)
    if isinstance(value, list) and len(value) == length:
        return value
    return [None] * length


def _after(value):
    return value if isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) else ""


def _events(store, connection, clock, cursor, principals, actions, globals_):
    since, after = _position(cursor, "edit", 2)
    if type(since) is not int or not 0 <= since <= clock:
        raise ValueError("Invalid Paper permission revision")
    if since == clock:
        return [], "", since
    rows = store.execute(connection, """
        SELECT e.revision, e.r_node, e.a_node FROM {s}.paper_access_changes e
        WHERE e.scheme_id = %s AND e.revision > %s
          AND ((e.p_node = ANY(%s) AND e.a_node = ANY(%s)) OR e.p_node = '')
        """ + _RELEVANT_SCOPE + " ORDER BY e.revision LIMIT %s",
        (store.scheme_id, since, principals, actions, globals_, PAPER_ID, PAGE_SIZE + 1)).fetchall()
    position = rows[0]["revision"] if rows else None
    # The coalesced event may have moved later since we started paging it.
    if not isinstance(after, list) or len(after) != 2 or after[0] != position:
        after = [None, ""]
    return [(row["revision"], row["a_node"], row["r_node"]) for row in rows], _after(after[1]), since


def _expirations(store, connection, now, cursor, principals, actions, globals_):
    stamp, entry_id, after = _position(cursor, "expiry", 3)
    try:
        since = datetime.fromisoformat(stamp) if isinstance(stamp, str) and len(stamp) < 64 else None
    except ValueError:
        since = None
    if since is None or since.tzinfo is None or (entry_id is not None and (
            not isinstance(entry_id, str) or len(entry_id) > 128)):
        raise ValueError("Invalid Paper permission expiration cursor")
    rows = store.execute(connection, """
        SELECT e.expires_at, e.entry_id, e.r_node, e.a_node FROM {s}.scheme_entries e
        WHERE e.scheme_id = %s AND NOT e.disabled AND e.expires_at IS NOT NULL
          AND (e.expires_at, e.entry_id) > (%s, %s) AND e.expires_at <= %s
          AND e.p_node = ANY(%s) AND e.a_node = ANY(%s)
        """ + _RELEVANT_SCOPE + " ORDER BY e.expires_at, e.entry_id LIMIT %s",
        (store.scheme_id, since, entry_id, now, principals, actions, globals_, PAPER_ID, PAGE_SIZE + 1)).fetchall()
    events = [([row["expires_at"].isoformat(), row["entry_id"]], row["a_node"], row["r_node"]) for row in rows]
    if not events or not isinstance(after, list) or len(after) != 2 or after[0] != events[0][0]:
        after = [None, ""]
    return events, _after(after[1]), [stamp, entry_id]


def _candidates(store, connection, events, after, previous, end, actions, global_scopes):
    ids = []
    for position, action, resource in events[:PAGE_SIZE]:
        if (action, resource) in global_scopes:
            return [], end, None, False, True
        if len(ids) == PAGE_SIZE:
            return ids, previous, None, True, False
        if re.fullmatch(PAPER_ID, resource):
            if not action or action in actions:
                ids.append(resource)
            previous, after = position, ""
            continue
        if action not in actions:
            previous, after = position, ""
            continue
        # Keyset order uses an irreversible key so the continuation does not
        # include the ID of the last (possibly unreadable) Paper.
        remaining = PAGE_SIZE - len(ids)
        rows = store.execute(connection, """
            SELECT id, encode(sha256(id::bytea), 'hex') AS page_key
            FROM {s}.scheme_nodes
            WHERE scheme_id = %s AND tree = 'R' AND kind = 'paper'
              AND path @> ARRAY[%s]::text[] AND encode(sha256(id::bytea), 'hex') > %s
            ORDER BY page_key LIMIT %s
            """, (store.scheme_id, resource, after, remaining + 1)).fetchall()
        ids.extend(row["id"] for row in rows[:remaining])
        if len(rows) > remaining:
            return ids, previous, [position, rows[remaining - 1]["page_key"]], True, False
        previous, after = position, ""
    more = len(events) > PAGE_SIZE
    return ids, previous if more else end, None, more, False


def page(actor, cursor, implementation, mode):
    if cursor is not None and not isinstance(cursor, dict):
        raise ValueError("Invalid Paper permission cursor")
    cursor = cursor or {}
    base = [1, actor, mode]
    if implementation is None:
        key = _fingerprint(base)
        return _finish({"policy": key}, reset=cursor.get("policy") != key)

    with implementation.store.database.snapshot() as connection:
        scheme_id = implementation.schemes.active(connection)
        version = implementation.schemes.version(scheme_id, connection)
        scheme, engine, _instance = implementation._load((scheme_id, version), connection=connection)
        store = engine.store
        principals, actions, global_scopes, resolve_paths = _scope(scheme, engine, actor, connection)
        key = _fingerprint([*base, scheme_id, principals, resolve_paths])
        now = datetime.fromtimestamp(engine.clock(), timezone.utc)
        row = store.execute(connection, "SELECT revision FROM {s}.paper_access_clock WHERE singleton").fetchone()
        clock = row[0] if row else 0
        # NULL marks a fully consumed timestamp in the SQL row comparison.
        cutoff = [now.isoformat(), None]
        baseline = {"policy": key, "edit": [clock, None], "expiry": [*cutoff, None]}
        if cursor.get("policy") != key:
            return _finish(baseline, reset=True)

        global_resources = sorted({resource for _, resource in global_scopes})
        relevant_actions = sorted(set(actions) | {action for action, _ in global_scopes})
        edits = _events(store, connection, clock, cursor, principals, relevant_actions, global_resources)
        expirations = _expirations(store, connection, now, cursor, principals, relevant_actions, global_resources)
        edited, revision, pending_edit, more_edits, reset = _candidates(
            store, connection, *edits, clock, actions, global_scopes)
        if reset:
            return _finish(baseline, reset=True)
        expired, ending, pending_expiry, more_expirations, reset = _candidates(
            store, connection, *expirations, cutoff, actions, global_scopes)
        if reset:
            return _finish(baseline, reset=True)
        return _finish(
            {"policy": key, "edit": [revision, pending_edit], "expiry": [*ending, pending_expiry]},
            edited + expired, more=more_edits or more_expirations,
        )
