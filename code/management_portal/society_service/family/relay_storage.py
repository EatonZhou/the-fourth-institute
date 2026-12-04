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
    if not c.execute(
        "SELECT to_regclass(current_schema()||'.family_relays') AS old"
    ).fetchone()["old"]:
        return
    c.execute("LOCK TABLE family_relays IN ACCESS EXCLUSIVE MODE")
    c.execute("""INSERT INTO family_relay_entries(lineage_id,resident_id,section,message_id,ordinal,value)
        SELECT old.lineage_id,old.resident_id,section.key,item.key,part.n,part.value
        FROM family_relays old JOIN residents r USING(resident_id) JOIN lineages l ON l.lineage_id=old.lineage_id
        CROSS JOIN LATERAL jsonb_each(old.relay_json::jsonb) section
        CROSS JOIN LATERAL jsonb_each(section.value) item
        CROSS JOIN LATERAL jsonb_array_elements(CASE WHEN section.key IN ('reassignments','route_restorations')
            THEN item.value ELSE jsonb_build_array(item.value) END) WITH ORDINALITY part(value,n)
        WHERE r.deleted_at IS NULL AND l.deleted_at IS NULL
        AND section.key NOT IN ('activity_review','supervision','progress')
        ON CONFLICT DO NOTHING""")
    c.execute("DROP TABLE family_relays")
    from .storage import purge_published_tombstones

    purge_published_tombstones(c)
    _purge_owned(
        c, "SELECT resident_id FROM residents WHERE deleted_at IS NOT NULL", ()
    )
    c.execute("""DELETE FROM family_relay_entries r USING residents target WHERE r.section='links'
        AND target.resident_id=r.value->>'resident_id' AND target.deleted_at IS NOT NULL""")


def _purge_owned(c, residents, params):
    for table, column in (
        ("resident_recovery", "resident_id"),
        ("family_relay_entries", "resident_id"),
        ("family_chat_inputs", "facade_id"),
        ("family_chat_preferences", "facade_id"),
    ):
        c.execute(f"DELETE FROM {table} WHERE {column} IN ({residents})", params)
    # Quota tables were retired in the same release. Old installations can
    # encounter either migration first.
    for table in ("family_quota_reviews", "family_quota_migrations"):
        if c.execute(
            "SELECT to_regclass(current_schema()||'.'||%s) AS name", (table,)
        ).fetchone()["name"]:
            c.execute(f"DELETE FROM {table} WHERE resident_id IN ({residents})", params)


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

    def get(self, lineage, resident, *, sections=None, messages=None):
        with self.database.read() as c:
            return _document(self._rows(c, lineage, resident, sections, messages))

    def recoveries_for(self, resident, requests):
        with self.database.read() as c:
            rows = c.execute(
                """SELECT message_id,value FROM family_relay_entries WHERE resident_id=%s
                AND section='recoveries' AND expires_at>now() AND value->>'request_message_id'=ANY(%s)""",
                (resident, list(requests)),
            ).fetchall()
        return {row["message_id"]: located_record(row["value"]) for row in rows}

    def recent_links(self, resident, limit):
        with self.database.read() as c:
            rows = c.execute(
                """SELECT message_id,value FROM family_relay_entries WHERE resident_id=%s
                AND section='links' AND expires_at>now() ORDER BY value->>'relayed_at' DESC NULLS LAST,
                message_id LIMIT %s""",
                (resident, limit),
            ).fetchall()
        return {row["message_id"]: located_record(row["value"]) for row in rows}

    def links_for(self, requests):
        pairs = [(resident, mid) for resident, mids in requests.items() for mid in mids]
        if not pairs:
            return {}
        with self.database.read() as c:
            rows = c.execute(
                """SELECT resident_id,message_id,value FROM family_relay_entries
                JOIN unnest(%s::text[],%s::text[]) wanted(resident_id,message_id) USING(resident_id,message_id)
                WHERE section='links' AND expires_at>now()""",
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
                AND l.deleted_at IS NULL AND r.deleted_at IS NULL FOR SHARE OF l,r
                ON CONFLICT
                (lineage_id,resident_id,section,message_id,ordinal) DO UPDATE SET
                value=excluded.value,expires_at=excluded.expires_at WHERE family_relay_entries.expires_at<=now()""",
                (message, lineage, resident),
            )

    @contextmanager
    def transaction(self, lineage, resident, *, sections=None, messages=None):
        with self.database.transaction() as c:
            c.execute(
                "SELECT pg_advisory_xact_lock(hashtextextended(current_schema()||':family-relay:'||%s,0))",
                (resident,),
            )
            rows = self._rows(c, lineage, resident, sections, messages)
            original = _document(rows)
            state = deepcopy(original)
            yield state
            if original == state:
                return
            live = c.execute(
                """SELECT 1 FROM residents r CROSS JOIN lineages l
                WHERE l.lineage_id=%s AND r.resident_id=%s AND r.deleted_at IS NULL AND l.deleted_at IS NULL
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
