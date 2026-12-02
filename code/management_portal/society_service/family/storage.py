"""Typed Family facts and the read projection on Function Blocks."""
from __future__ import annotations

from typing import Any
from management_common.json_columns import json_text
from management_common.location_records import located_record
from . import chat_storage as family_chat_storage
ROLES = ("member", "facade", "router", "steward")
COLUMNS = {
    **family_chat_storage.COLUMNS,
    "families": ("family_id", "lineage_id", "title", "goal", "previous_leader_id", "deleted_at", "human_familizer_id", "route_threshold", "review_interval_seconds", "lineage_scope", "resource_id", "created_at", "updated_at", "personal_ama_id", "history_before", "history_before_ordinal", "independent_duties", "role_bindings", "duty_bindings"),
    "family_residents": ("family_id", "resident_id", "role"),
}
RECOVERY_INDEXES = {"family_steward_recovery_idx": "ON family_residents(resident_id,family_id) WHERE role='steward'"}


def create_schema(connection: Any) -> None:
    family_chat_storage.create_schema(connection)
    connection.execute("""CREATE TABLE families (
        family_id TEXT PRIMARY KEY, lineage_id TEXT NOT NULL REFERENCES lineages(lineage_id) ON DELETE CASCADE,
        title TEXT NOT NULL, goal TEXT NOT NULL, previous_leader_id TEXT NOT NULL DEFAULT '',
        deleted_at TIMESTAMPTZ, human_familizer_id TEXT NOT NULL DEFAULT '',
        route_threshold INTEGER NOT NULL DEFAULT 60,
        review_interval_seconds INTEGER NOT NULL DEFAULT 86400,
        lineage_scope BOOLEAN NOT NULL DEFAULT FALSE,
        resource_id TEXT NOT NULL UNIQUE CHECK(resource_id ~ '^family_[0-9a-f]{12}$'),
        created_at TIMESTAMPTZ NOT NULL, updated_at TIMESTAMPTZ NOT NULL,
        personal_ama_id TEXT NOT NULL DEFAULT '',
        history_before TEXT NOT NULL DEFAULT '',
        history_before_ordinal BIGINT NOT NULL DEFAULT 0,
        independent_duties TEXT[] NOT NULL DEFAULT '{}', role_bindings JSONB NOT NULL DEFAULT '{}'::jsonb,
        duty_bindings JSONB)
    """)
    connection.execute("CREATE INDEX families_lineage_idx ON families(lineage_id) WHERE deleted_at IS NULL")
    connection.execute("CREATE UNIQUE INDEX family_lineage_scope ON families(lineage_id) WHERE lineage_scope AND deleted_at IS NULL")
    connection.execute("""CREATE TABLE family_residents (
        family_id TEXT NOT NULL REFERENCES families(family_id) ON DELETE CASCADE,
        resident_id TEXT NOT NULL REFERENCES residents(resident_id) DEFERRABLE INITIALLY DEFERRED,
        role TEXT NOT NULL CHECK(role IN ('member','facade','router','steward')),
        PRIMARY KEY(family_id,resident_id))
    """)
    connection.execute("CREATE UNIQUE INDEX family_direct_membership ON family_residents(resident_id) WHERE role='member'")
    connection.execute("CREATE UNIQUE INDEX family_internal_identity ON family_residents(resident_id) WHERE role<>'member'")
    connection.execute("CREATE UNIQUE INDEX family_single_roles ON family_residents(family_id,role) WHERE role<>'member'")
    for name, definition in RECOVERY_INDEXES.items():
        connection.execute(f"CREATE INDEX {name} {definition}")


def install_membership_versions(connection):
    if connection.execute("""SELECT to_regclass(quote_ident(current_schema()) ||
        '.family_membership_versions') AS existing""").fetchone()['existing']:
        return
    connection.execute("""CREATE TABLE family_membership_versions (
        family_id text REFERENCES families(family_id) ON DELETE CASCADE,
        resident_id text NOT NULL, revision bigint NOT NULL,
        PRIMARY KEY(family_id,resident_id))""")
    # Historical versions before installation cannot prove which members changed.
    connection.execute("""INSERT INTO family_membership_versions
        SELECT f.family_id,'',l.revision FROM families f JOIN lineages l USING(lineage_id)
        WHERE f.deleted_at IS NULL""")


def store_program(connection: Any, lineage_id: str, definition: dict, now: str) -> None:
    """Persist Family facts alongside the enclosing graph transaction."""
    from ...identity import resource_ids as identity_contract
    from management_portal.resources.deleted_identity_boundary import require_live_identities

    blocks = sorted(
        (item for item in definition.get("function_blocks", []) if item.get("family")),
        key=lambda item: item["id"],
    )
    # A nested facade has at most one parent in this Lineage. Walk parent links
    # before committing the graph so that its relay edges cannot form a cycle.
    parents = {member: family["facade"] for block in blocks if (family := block["family"]).get("facade")
               for member in [*family.get("members", []), family.get("steward")] if member}
    checked = set()
    for member in parents:
        trail = set()
        while member in parents and member not in checked:
            if member in trail:
                raise ValueError("门面转交成员不能形成闭环")
            trail.add(member)
            member = parents[member]
        checked.update(trail)
    ids = [item["id"] for item in blocks]
    connection.execute("DELETE FROM family_residents WHERE family_id IN (SELECT family_id FROM families WHERE lineage_id=%s AND NOT(family_id=ANY(%s)))", (lineage_id, ids))
    connection.execute("UPDATE families SET deleted_at=%s,updated_at=%s WHERE lineage_id=%s AND deleted_at IS NULL AND NOT(family_id=ANY(%s))", (now, now, lineage_id, ids))
    desired_rosters: dict[str, set[tuple[str, str]]] = {}
    resource_ids = {row["family_id"]: row["resource_id"] for row in connection.execute(
        "SELECT family_id,resource_id FROM families WHERE family_id=ANY(%s::text[])", (ids,),
    )} if ids else {}
    existing_ids = set(resource_ids)
    family_rows = []
    for block in blocks:
        family_id = block["id"]
        family = block["family"]
        resource_id = resource_ids.get(family_id) or family.get("resource_id") or identity_contract.new_id("family")
        identity_contract.validate_id(resource_id, "family")
        if family.get("resource_id") and family["resource_id"] != resource_id:
            raise ValueError("Family resource_id is immutable")
        family["resource_id"] = resource_id
        resource_ids[family_id] = resource_id
        family_rows.append((
            family_id, lineage_id, family["title"], family.get("goal", ""), family.get("previous_leader_id", ""),
            family.get("human_familizer_id", ""), family.get("route_threshold", 60),
            family.get("review_interval_seconds", 86400), family.get("lineage_scope", False),
            resource_id, block.get("created_at") or now, now, family.get("personal_ama_id", ""),
            family.get("history_before", ""), family.get("history_before_ordinal", 0),
            family.get("independent_duties", []), json_text(family.get("role_bindings", {})),
            json_text(family["duty_bindings"]) if "duty_bindings" in family else None,
        ))
        roster = [(rid, "member") for rid in family.get("members", [])]
        roster.extend((family[role], role) for role in ROLES[1:] if family.get(role))
        resident_ids = [rid for rid, _ in roster]
        if len(set(resident_ids)) != len(resident_ids):
            raise ValueError("A Resident may hold only one Family role")
        desired_rosters[family_id] = set(roster)
    if family_rows:
        require_live_identities(connection, resource_ids.values())
        connection.executemany("""
            INSERT INTO families(family_id,lineage_id,title,goal,previous_leader_id,human_familizer_id,
                route_threshold,review_interval_seconds,lineage_scope,resource_id,created_at,updated_at,
                personal_ama_id,history_before,history_before_ordinal,independent_duties,role_bindings,duty_bindings)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
            ON CONFLICT(family_id) DO UPDATE SET lineage_id=excluded.lineage_id,title=excluded.title,
                goal=excluded.goal,previous_leader_id=excluded.previous_leader_id,
                human_familizer_id=excluded.human_familizer_id,route_threshold=excluded.route_threshold,
                review_interval_seconds=excluded.review_interval_seconds,lineage_scope=excluded.lineage_scope,
                updated_at=excluded.updated_at,deleted_at=NULL,personal_ama_id=excluded.personal_ama_id,
                history_before=excluded.history_before,history_before_ordinal=excluded.history_before_ordinal,
                independent_duties=excluded.independent_duties,role_bindings=excluded.role_bindings,
                duty_bindings=excluded.duty_bindings
            """, family_rows)
    from .maintenance_store import save_policies
    connection.execute("""DELETE FROM family_maintenance_policy p USING families f
        WHERE p.family_id=f.family_id AND f.lineage_id=%s AND f.deleted_at IS NOT NULL""",(lineage_id,))
    save_policies(connection, definition, blocks)
    family_ids = sorted(desired_rosters)
    existing_rosters: dict[str, set[tuple[str, str]]] = {family_id: set() for family_id in family_ids}
    for row in connection.execute(
        "SELECT family_id,resident_id,role FROM family_residents WHERE family_id=ANY(%s::text[]) ORDER BY family_id,resident_id",
        (family_ids,),
    ).fetchall():
        existing_rosters[row["family_id"]].add((row["resident_id"], row["role"]))
    removed = [(family_id, resident_id) for family_id in family_ids
               for resident_id, role in sorted(existing_rosters[family_id] - desired_rosters[family_id])]
    added = [(family_id, resident_id, role) for family_id in family_ids
             for resident_id, role in sorted(desired_rosters[family_id] - existing_rosters[family_id])]
    changes = set(removed) | {(fid, rid) for fid, rid, _ in added}
    changes.update((fid, '') for fid in family_ids if fid not in existing_ids)
    if changes:
        pairs = sorted(changes)
        connection.execute("""
            INSERT INTO family_membership_versions(family_id,resident_id,revision)
            SELECT p.fid,p.rid,l.revision FROM unnest(%s::text[],%s::text[]) p(fid,rid)
            CROSS JOIN lineages l WHERE l.lineage_id=%s
            ON CONFLICT(family_id,resident_id) DO UPDATE SET revision=excluded.revision
        """, ([fid for fid, _ in pairs], [rid for _, rid in pairs], lineage_id))
    if removed:
        connection.execute("""
            DELETE FROM family_residents AS current
            USING unnest(%s::text[], %s::text[]) AS old(family_id,resident_id)
            WHERE current.family_id=old.family_id AND current.resident_id=old.resident_id
        """, ([family_id for family_id, _ in removed], [resident_id for _, resident_id in removed]))
    if added:
        connection.execute("""
            INSERT INTO family_residents(family_id,resident_id,role)
            SELECT * FROM unnest(%s::text[], %s::text[], %s::text[])
        """, ([family_id for family_id, _, _ in added], [resident_id for _, resident_id, _ in added],
               [role for _, _, role in added]))


def hydrate_programs(connection: Any, definitions: dict[str, dict]) -> None:
    """Attach the read projection in two batch queries."""
    if not definitions:
        return
    # Named columns: a prepared SELECT * breaks on long-lived connections when a column is added.
    rows = connection.execute(f"SELECT {','.join(COLUMNS['families'])} FROM families WHERE lineage_id=ANY(%s) AND deleted_at IS NULL", (list(definitions),)).fetchall()
    families = {row["family_id"]: {key: value for key, value in dict(row).items()
                                 if key not in {"family_id", "lineage_id", "deleted_at", "created_at", "updated_at"}} for row in rows}
    for family in families.values():
        family['role_bindings'] = located_record(family['role_bindings'])
        if family['duty_bindings'] is None:
            family.pop('duty_bindings')
        else:
            family['duty_bindings']=located_record(family['duty_bindings'])
        family.update(members=[], facade="", steward="", router="")
    if families:
        # The lifecycle creation receipt is the durable identity of the phone
        # member. Expose it in the Family definition, without a second registry.
        # Existing installations may retain TEXT receipts; normalize the read
        # to JSONB before extracting identity, as for freshly created schemas.
        for row in connection.execute(
            "SELECT creation_key,operation_json->>'resident_id' AS resident_id "
            "FROM resident_creation_operations WHERE lineage_id=ANY(%s) "
            "AND creation_key=ANY(%s)",
            (list(definitions), ['personal-phone-assistant:' + fid for fid in families]),
        ).fetchall():
            families[row['creation_key'].removeprefix('personal-phone-assistant:')]['phone_assistant_id'] = row['resident_id']
        for row in connection.execute("SELECT family_id,resident_id,role FROM family_residents WHERE family_id=ANY(%s) ORDER BY role,resident_id", (list(families),)).fetchall():
            family = families[row["family_id"]]
            if row["role"] == "member":
                family["members"].append(row["resident_id"])
            else:
                family[row["role"]] = row["resident_id"]
    for definition in definitions.values():
        for block in definition.get("function_blocks", []):
            if block["id"] in families:
                block["family"] = families[block["id"]]
                block["title"] = block["family"]["title"]


def rename_facade(connection: Any, resident_id: str, title: str) -> list[str]:
    """A facade rename changes its Family's canonical title in the same transaction.

    Returns the resource IDs of the retitled Families, whose descriptors need publishing.
    """
    renamed = connection.execute('''
        UPDATE families f SET title=%s,updated_at=date_trunc('second',clock_timestamp()) FROM family_residents fr
        WHERE fr.family_id=f.family_id AND fr.resident_id=%s AND fr.role='facade'
          AND f.deleted_at IS NULL AND f.title IS DISTINCT FROM %s
        RETURNING f.resource_id
    ''', (title, resident_id, title)).fetchall()
    connection.execute('''UPDATE function_blocks b SET title=%s FROM family_residents fr
        WHERE fr.family_id=b.function_block_id AND fr.resident_id=%s AND fr.role='facade'
    ''', (title, resident_id))
    for row in renamed:
        enqueue(connection, row['resource_id'])
    return [row['resource_id'] for row in renamed if row['resource_id']]


def purge_published_tombstones(connection):
    """Old installations can still have a Family row after its deletion was published."""
    from management_common.portal.database import portal_database
    from management_portal.resources.tombstone_store import TABLE, SOURCE_COLLECTION
    from psycopg import sql

    schema = portal_database(schema="resource_registry").schema
    receipts = sql.Identifier(schema, TABLE)
    readable = connection.execute("""SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
        WHERE n.nspname=%s AND c.relname=%s AND has_schema_privilege(n.oid,'USAGE')
        AND has_table_privilege(c.oid,'SELECT')""", (schema, TABLE)).fetchone()
    if readable:
        connection.execute(sql.SQL("""DELETE FROM families f USING {} receipt WHERE f.deleted_at IS NOT NULL
            AND receipt.collection=%s AND receipt.document_id=f.resource_id
            AND receipt.document_json->>'resource_id'=f.resource_id
            AND (receipt.document_json->>'deleted_at')::timestamptz=f.deleted_at""").format(receipts),
            (SOURCE_COLLECTION,))


def confirm_deletions(connection, descriptors):
    deleted = [(item["resource_id"], item["deleted_at"]) for item in descriptors
               if item.get("status") == "deleted" and item["resource_id"].startswith("family_")]
    if deleted:
        connection.execute("""DELETE FROM families f USING unnest(%s::text[],%s::timestamptz[])
            published(resource_id,deleted_at) WHERE f.resource_id=published.resource_id
            AND f.deleted_at=published.deleted_at""", tuple(map(list, zip(*deleted))))


def resource_records(connection: Any, *, resource_ids: list[str] | None = None,
                     lineage_id: str = "") -> list[dict]:
    """Canonical Family resources, including tombstones, without graph hydration."""
    from management_common.database.time import iso_time
    condition, params = "TRUE", []
    if resource_ids is not None:
        condition += " AND f.resource_id=ANY(%s)"
        params.append(resource_ids)
    if lineage_id:
        condition += " AND f.lineage_id=%s"
        params.append(lineage_id)
    columns = ','.join(f'f.{column}' for column in COLUMNS['families'])
    rows = connection.execute(f'''SELECT {columns},l.project_id,l.lineage_membership,
        l.created_by AS lineage_created_by,l.deleted_at AS lineage_deleted_at
        FROM families f JOIN lineages l USING(lineage_id)
        WHERE {condition} ORDER BY f.resource_id''', params).fetchall()
    records = {r['family_id']: dict(r) for r in rows}
    for value in records.values():
        value.update(members=[], facade="", steward="", router="")
        for field in ('created_at', 'updated_at', 'deleted_at', 'lineage_deleted_at'):
            value[field] = iso_time(value[field])
        value['deleted_at'] = value['deleted_at'] or value.pop('lineage_deleted_at')
        value.pop('lineage_deleted_at', None)
        if value['deleted_at']:
            value['updated_at'] = value['deleted_at']
    if records:
        for row in connection.execute('SELECT family_id,resident_id,role FROM family_residents WHERE family_id=ANY(%s) ORDER BY role,resident_id',
                                      (list(records),)).fetchall():
            value = records[row['family_id']]
            if row['role'] == 'member':
                value['members'].append(row['resident_id'])
            else:
                value[row['role']] = row['resident_id']
    return list(records.values())


def resident_roles(connection: Any, resident_ids: list[str]) -> dict[str, dict]:
    return {r['resident_id']: dict(r) for r in connection.execute('''
        SELECT DISTINCT ON (fr.resident_id) fr.resident_id,fr.role,f.family_id,f.previous_leader_id,f.human_familizer_id,
            f.personal_ama_id,f.history_before,f.history_before_ordinal
        FROM family_residents fr JOIN families f USING(family_id)
        WHERE fr.resident_id=ANY(%s) AND f.deleted_at IS NULL
        ORDER BY fr.resident_id, (fr.role='member'), f.family_id''', (resident_ids,)).fetchall()}


def roles_of(connection: Any, family_id: str) -> dict[str, list[str]]:
    """Read a live Family's roster in stable Resident-ID order."""
    roles = {role: [] for role in ROLES}
    for row in connection.execute('''
        SELECT fr.resident_id,fr.role FROM family_residents fr JOIN families f USING(family_id)
        WHERE fr.family_id=%s AND f.deleted_at IS NULL ORDER BY fr.resident_id
    ''', (family_id,)).fetchall():
        roles[row['role']].append(row['resident_id'])
    return roles


def members_of(connection: Any, family_id: str) -> list[str]:
    return roles_of(connection, family_id)['member']


def routing_nodes(connection: Any, family_id: str) -> set[str]:
    """Only these Family elements own request routing and delivery failures."""
    return {row["node_id"] for row in connection.execute(
        "SELECT resident_id node_id FROM family_residents WHERE family_id=%s AND role='router' "
        "UNION SELECT e.element_id FROM families f "
        "LEFT JOIN function_blocks role ON role.function_block_id=f.role_bindings->>'router' "
        "JOIN function_block_elements e ON e.function_block_id IN "
        "(f.family_id, role.role_json->'duties'->>'route') "
        "WHERE f.family_id=%s AND f.deleted_at IS NULL AND e.element_kind='component' "
        "AND e.element_key IN ('inbox','router','route_relay')", (family_id, family_id),
    ).fetchall()}


def families_around(connection: Any, resident_id: str, *, max_hops: int = 4) -> list[dict]:
    """Follow indexed direct membership toward the outermost facade."""
    chain = []
    seen = set()
    current = resident_id
    while current and len(chain) < max_hops:
        row = connection.execute('''
            SELECT f.family_id, facade.resident_id AS facade_id
            FROM family_residents fr JOIN families f USING(family_id)
            JOIN family_residents facade ON facade.family_id=f.family_id AND facade.role='facade'
            WHERE fr.resident_id=%s AND fr.role<>'facade' AND f.deleted_at IS NULL
            ORDER BY f.family_id LIMIT 1
        ''', (current,)).fetchone()
        if row is None or row['family_id'] in seen:
            break
        chain.append(dict(row))
        seen.add(row['family_id'])
        current = row['facade_id']
    return chain


def install_projection_queue(connection):
    if connection.execute("""SELECT to_regclass(quote_ident(current_schema()) ||
        '.collaboration_projection_work') AS existing""").fetchone()['existing']:
        _queue_existing_tombstones(connection)
        return
    connection.execute("""CREATE TABLE collaboration_projection_work (
        resource_id text PRIMARY KEY, lease_token text NOT NULL DEFAULT '',
        available_at timestamptz NOT NULL DEFAULT now())""")
    connection.execute("""CREATE INDEX IF NOT EXISTS collaboration_projection_due
        ON collaboration_projection_work(available_at)""")
    connection.execute("""INSERT INTO collaboration_projection_work(resource_id)
        SELECT f.resource_id FROM families f JOIN lineages l USING(lineage_id)
        WHERE f.deleted_at IS NULL AND l.deleted_at IS NULL""")
    _queue_existing_tombstones(connection)


def _queue_existing_tombstones(connection):
    migrated = connection.execute("""INSERT INTO lineage_meta(key,value)
        VALUES ('family_tombstone_publication','ready') ON CONFLICT DO NOTHING RETURNING key""").fetchone()
    if migrated:
        purge_published_tombstones(connection)
        connection.execute("""INSERT INTO collaboration_projection_work(resource_id)
            SELECT resource_id FROM families WHERE deleted_at IS NOT NULL ORDER BY resource_id
            ON CONFLICT DO NOTHING""")


def enqueue(connection, resource_id):
    connection.execute("""INSERT INTO collaboration_projection_work(resource_id) VALUES (%s)
        ON CONFLICT(resource_id) DO UPDATE SET lease_token='',
        available_at=now()""", (resource_id,))


def enqueue_family_changes(connection, previous, current):
    """Address changed blocks only. Project and privacy changes affect every live Family."""
    before, after = ({b["id"]: b["family"] for b in graph.get("function_blocks", []) if b.get("family")}
                     for graph in (previous, current))
    scope_changed = any(previous.get(k) != current.get(k)
                        for k in ("project_id", "lineage_membership", "created_by"))
    changed = sorted(key for key in before.keys() | after.keys()
                     if before.get(key) != after.get(key) or scope_changed)
    if changed:
        connection.execute("""
            INSERT INTO collaboration_projection_work(resource_id)
            SELECT resource_id FROM families WHERE family_id=ANY(%s) ORDER BY resource_id
            ON CONFLICT(resource_id) DO UPDATE SET lease_token='',available_at=now()
        """, (changed,))
