"""Message-scoped Family relay facts. History lists store each handoff separately."""

from contextlib import contextmanager
from copy import deepcopy

from management_common.json_columns import json_text
from management_common.location_records import located_record

TABLE = "family_relay_entries"
FIELDS = (
    "lineage_id",
    "resident_id",
    "section",
    "message_id",
    "ordinal",
    "value",
    "expires_at",
)
HISTORIES = {"reassignments", "route_restorations"}
UPSERT = """INSERT INTO family_relay_entries(lineage_id,resident_id,section,message_id,ordinal,value)
    VALUES(%s,%s,%s,%s,%s,%s) ON CONFLICT(lineage_id,resident_id,section,message_id,ordinal)
    DO UPDATE SET value=excluded.value,expires_at=excluded.expires_at"""


def install(c):
    c.execute("""CREATE TABLE IF NOT EXISTS family_relay_entries(
        lineage_id text NOT NULL REFERENCES lineages(lineage_id) ON DELETE CASCADE,
        resident_id text NOT NULL REFERENCES residents(resident_id) ON DELETE CASCADE,
        section text NOT NULL, message_id text NOT NULL, ordinal integer NOT NULL,
        value jsonb NOT NULL, expires_at timestamptz NOT NULL DEFAULT (now()+interval '30 days'),
        PRIMARY KEY(lineage_id,resident_id,section,message_id,ordinal))""")
    c.execute(
        "CREATE INDEX IF NOT EXISTS family_relay_lookup ON family_relay_entries(resident_id,section,message_id)"
    )
    c.execute("""CREATE INDEX IF NOT EXISTS family_member_terminal_links ON family_relay_entries
        ((value->>'resident_id'),(value->>'message_id')) WHERE section='links'""")
    c.execute("""CREATE INDEX IF NOT EXISTS family_recent_links ON family_relay_entries
        (resident_id,(value->>'relayed_at') DESC NULLS LAST,message_id) WHERE section='links'""")
    c.execute(
        "CREATE INDEX IF NOT EXISTS family_relay_expiry ON family_relay_entries(expires_at)"
    )
    c.execute("""CREATE INDEX IF NOT EXISTS family_continue_request ON family_relay_entries
        (resident_id,(value->>'request_message_id')) WHERE section='recoveries'""")


def _purge_owned(c, residents, params):
    for table, column in (

        ("family_relay_entries", "resident_id"),
        ("family_chat_inputs", "facade_id"),
        ("family_chat_preferences", "facade_id"),
    ):
        c.execute(f"DELETE FROM {table} WHERE {column} IN ({residents})", params)


def purge_resident(c, resident):
    _purge_owned(c, "SELECT %s::text", (resident,))
    c.execute(
        """DELETE FROM family_relay_entries WHERE section='links' AND value->>'resident_id'=%s""",
        (resident,),
    )


def purge_lineage(c, lineage):
    _purge_owned(
        c,
        "SELECT node_id FROM lineage_nodes WHERE lineage_id=%s AND node_type='resident'",
        (lineage,),
    )
    c.execute("DELETE FROM family_relay_entries WHERE lineage_id=%s", (lineage,))


def _document(rows):
    result = {}
    for row in rows:
        entries = result.setdefault(row["section"], {})
        value = located_record(row["value"])
        if row["section"] in HISTORIES:
            entries.setdefault(row["message_id"], []).append(value)
        else:
            entries[row["message_id"]] = value
    return result


def _entries(document, positions):
    """Retain existing occurrence positions and deadlines when appending a handoff."""
    result = {}
    for section, messages in document.items():
        for message, value in messages.items():
            if section not in HISTORIES:
                result[section, message, 1] = value
                continue
            existing = positions.get((section, message), [])
            last = existing[-1] if existing else 0
            for index, item in enumerate(value):
                ordinal = (
                    existing[index]
                    if index < len(existing)
                    else last + index - len(existing) + 1
                )
                result[section, message, ordinal] = item
    return result


class RelayRepository:
    def __init__(self, database):
        self.database = database

    @staticmethod
    def _rows(c, lineage, resident, sections, messages):
        query = """SELECT section,message_id,ordinal,value FROM family_relay_entries
                   WHERE resident_id=%s AND expires_at>now()"""
        params = [resident]
        if lineage is not None:
            query += " AND lineage_id=%s"
            params.append(lineage)
        if sections is not None:
            query += " AND section=ANY(%s)"
            params.append(list(sections))
        if messages is not None:
            query += " AND message_id=ANY(%s)"
            params.append(list(messages))
        return c.execute(
            query + " ORDER BY section,message_id,ordinal", params
        ).fetchall()

    @staticmethod
    def _lock(c, resident):
        c.execute(
            "SELECT pg_advisory_xact_lock(hashtextextended(current_schema()||':family-relay:'||%s,0))",
            (resident,),
        )

    def get(self, lineage, resident, *, sections=None, messages=None, for_update=False):
        with self.database.read() as c:
            if for_update:
                if not c.in_transaction:
                    raise RuntimeError("Family relay update requires a transaction")
                self._lock(c, resident)
            return _document(self._rows(c, lineage, resident, sections, messages))

    def recoveries_for(self, resident, requests):
        with self.database.read() as c:
            rows = c.execute(
                """SELECT message_id,value FROM family_relay_entries WHERE resident_id=%s
                AND section='recoveries' AND expires_at>now() AND value->>'request_message_id'=ANY(%s)""",
                (resident, list(requests)),
            ).fetchall()
        return {row["message_id"]: located_record(row["value"]) for row in rows}

    def recent_links(self, resident, limit=None, *, since=None, until=None):
        with self.database.read() as c:
            rows = c.execute(
                """SELECT message_id,value FROM family_relay_entries WHERE resident_id=%s
                AND section='links' AND expires_at>now()
                AND (%s::timestamptz IS NULL OR (value->>'relayed_at')::timestamptz >= %s)
                AND (%s::timestamptz IS NULL OR (value->>'relayed_at')::timestamptz <= %s)
                ORDER BY value->>'relayed_at' DESC NULLS LAST,
                message_id LIMIT %s""",
                (resident, since, since, until, until, limit),
            ).fetchall()
        return {row["message_id"]: located_record(row["value"]) for row in rows}

    def unfinished_links(self, facade_id, messages=None):
        """Only reachable inner facades and leaves with pending or failed inputs."""
        with self.database.read() as c:
            rows = c.execute("""
                SELECT edge.message_id,edge.value FROM family_relay_entries edge
                LEFT JOIN conversation_input_states target
                  ON target.resident_id=edge.value->>'resident_id' AND target.message_id=edge.value->>'message_id'
                WHERE edge.resident_id=%s AND edge.section='links' AND edge.expires_at>now()
                  AND (%s::text[] IS NULL OR edge.message_id=ANY(%s))
                  AND (target.state IN ('running','queued','failed') OR EXISTS (
                      SELECT FROM family_residents f WHERE f.role='facade' AND f.resident_id=edge.value->>'resident_id'))
                """, (facade_id, messages, messages)).fetchall()
        return {row["message_id"]: located_record(row["value"]) for row in rows}

    def incoming_inputs(self, resident, message_ids):
        """Candidates for a relayed quote. An incoming edge alone cannot authorize one."""
        if not message_ids:
            return set()
        with self.database.read() as c:
            rows = c.execute("""
                SELECT value->>'message_id' AS input_id FROM family_relay_entries
                WHERE section='links' AND expires_at>now() AND value->>'resident_id'=%s
                  AND value->>'message_id'=ANY(%s)
            """, (resident, message_ids)).fetchall()
        return {row["input_id"] for row in rows}

    def links_for(self, requests):
        pairs = [(resident, mid) for resident, mids in requests.items() for mid in mids]
        if not pairs:
            return {}
        with self.database.read() as c:
            rows = c.execute(
                """SELECT relay.resident_id, relay.message_id, relay.value
                FROM unnest(%s::text[],%s::text[]) wanted(resident_id,message_id)
                JOIN lineage_nodes n ON n.node_id=wanted.resident_id
                JOIN family_relay_entries relay ON relay.lineage_id=n.lineage_id
                  AND relay.resident_id=wanted.resident_id AND relay.message_id=wanted.message_id
                WHERE relay.section='links' AND relay.expires_at>now()""",
                tuple(map(list, zip(*pairs))),
            ).fetchall()
        result = {}
        for row in rows:
            result.setdefault(row["resident_id"], {})[row["message_id"]] = (
                located_record(row["value"])
            )
        return result

    def register_continue(self, lineage, resident, message):
        with self.database.transaction() as c:
            c.execute(
                """INSERT INTO family_relay_entries(lineage_id,resident_id,section,message_id,ordinal,value)
                SELECT l.lineage_id,r.resident_id,'recoveries',%s,1,'{"status":"selecting"}'::jsonb
                FROM residents r CROSS JOIN lineages l WHERE l.lineage_id=%s AND r.resident_id=%s
 FOR SHARE OF l,r
                ON CONFLICT
                (lineage_id,resident_id,section,message_id,ordinal) DO UPDATE SET
                value=excluded.value,expires_at=excluded.expires_at WHERE family_relay_entries.expires_at<=now()""",
                (message, lineage, resident),
            )

    @contextmanager
    def transaction(self, lineage, resident, *, sections=None, messages=None):
        with self.database.transaction() as c:
            self._lock(c, resident)
            rows = self._rows(c, lineage, resident, sections, messages)
            original = _document(rows)
            state = deepcopy(original)
            yield state
            if original == state:
                return
            live = c.execute(
                """SELECT 1 FROM residents r CROSS JOIN lineages l
                WHERE l.lineage_id=%s AND r.resident_id=%s
                FOR SHARE OF l,r""",
                (lineage, resident),
            ).fetchone()
            if not live:
                raise KeyError(resident)
            positions = {}
            for row in rows:
                positions.setdefault((row["section"], row["message_id"]), []).append(
                    row["ordinal"]
                )
            before = _entries(original, positions)
            after = _entries(state, positions)
            removed = before.keys() - after.keys()
            if removed:
                c.executemany(
                    """DELETE FROM family_relay_entries WHERE lineage_id=%s AND resident_id=%s
                    AND section=%s AND message_id=%s AND ordinal=%s""",
                    [(lineage, resident, *key) for key in removed],
                )
            writes = [
                (lineage, resident, *key, json_text(value))
                for key, value in after.items()
                if key not in before or before[key] != value
            ]
            if writes:
                c.executemany(UPSERT, writes)

    def prune(self):
        with self.database.transaction() as c:
            c.execute("""DELETE FROM family_relay_entries WHERE ctid IN (
                SELECT ctid FROM family_relay_entries WHERE expires_at<=now()
                ORDER BY expires_at LIMIT 5000 FOR UPDATE SKIP LOCKED)""")
