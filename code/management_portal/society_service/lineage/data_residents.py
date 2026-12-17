"""Resident records: identity, configuration and membership, and their row projection."""
from __future__ import annotations

from ..resident import workspace_registration

from collections.abc import Iterable, Mapping
from copy import deepcopy
from dataclasses import dataclass
from typing import Any

from ..family import storage as family_storage; from ..resident import storage as resident_storage
from .data_columns import json_column
from ..resident.storage import RESIDENT_RECORD_SCHEMA


def resident_from_row(row: Any) -> dict[str, Any]:
    row = dict(row)
    value: dict[str, Any] = {"schema": RESIDENT_RECORD_SCHEMA, "folder_schema": "lineage-folder"}
    for fields in resident_storage.DOMAIN_TABLES.values():
        value.update(resident_storage.decode(row, fields))
    value.update(lineage_id=str(row.get('lineage_id') or ''),
                 project_id=str(row.get('lineage_project_id') or ''),
                 lineage_title=str(row.get('lineage_title') or ''),
                 lineage_project_id=str(row.get('lineage_project_id') or ''))
    if "principal_hierarchy" in value:
        from ..principal_hierarchy import level_for_resident
        home = {"leader_resident_id": row.get("home_leader"), "lineage_membership": row.get("home_membership"),
                "principal_hierarchy": {"level": "project" if row.get("home_is_project") else "lineage"}}
        value["principal_hierarchy"]["level"] = level_for_resident(value, home)
    return value


def resident_select(where: str = "", *, include_deleted: bool = False, session: bool = True) -> str:
    selections = ['r.*', 'l.title AS lineage_title', 'l.project_id AS lineage_project_id', 'l.leader_resident_id AS home_leader', 'l.lineage_membership AS home_membership', 'l.is_project_entry AS home_is_project']
    joins = []
    for index, (table, fields) in enumerate(resident_storage.DOMAIN_TABLES.items()):
        if table == 'residents' or not session:
            continue
        alias = f'd{index}'
        selections.extend(
            f"to_jsonb({alias})->'reporting_json' AS reporting_json"
            if column == 'reporting_json' else f'{alias}.{column}'
            for column in resident_storage.columns(fields)
        )
        joins.append(f'LEFT JOIN {table} AS {alias} USING(resident_id)')
    membership_join = 'LEFT JOIN' if include_deleted else 'JOIN'
    return ('SELECT ' + ', '.join(selections) + f' FROM (SELECT resident.*,node.lineage_id FROM residents resident {membership_join} lineage_nodes node ON node.node_id=resident.resident_id) AS r '
            + 'LEFT JOIN lineages AS l USING(lineage_id) ' + ' '.join(joins) + ' ' + where)


@dataclass
class _ResidentRows:
    rows: list[Any]
    bindings: dict
    paths: dict
    roles: dict

    @classmethod
    def read(cls, connection, rows):
        from ..resident import workspace_storage

        rows = list(rows)
        if not rows:
            return cls([], {}, {}, {})
        ids = [row['resident_id'] for row in rows]
        bindings = workspace_storage.bindings_for_residents(connection, ids)
        paths = workspace_registration.registered_paths(
            [row['owned_workspace_id'] for row in rows] +
            [binding['workspace_id'] for row in rows for binding in bindings[row['resident_id']]],
            connection=connection, include_deleted=True,
        )
        return cls(rows, bindings, paths, family_storage.resident_roles(connection, ids))

    def project(self):
        from . import storage as lineage_storage
        from ..resident import workspace_storage

        records = [resident_from_row(row) for row in self.rows]
        # resident_select already joined each home's Project in this snapshot.
        projects = {r['lineage_id']: r['lineage_project_id'] for r in records if r.get('lineage_id')}
        folders = {lid: str(lineage_storage.lineage_folder_for_project(lid, project).resolve(strict=False))
                   for lid, project in projects.items()}
        projected = {r['resident_id']: r for r in
                     workspace_storage.project_records(records, self.bindings, self.paths, folders)}
        records = [projected.get(r['resident_id'], r) for r in records]
        for record in records:
            rid = record['resident_id']
            record['family'] = self.roles.get(rid, {})
        return records


def residents_from_rows(connection: Any, rows: Iterable[Any]) -> list[dict[str, Any]]:
    """Project inside an existing writer's transaction for its durable outbox."""
    return _ResidentRows.read(connection, rows).project()


class ResidentRecords:
    """Reads and writes of Resident records.

    Moving a Resident re-projects the principal graphs through
    ``project_graphs``; a pending publication is coalesced through ``outbox``.
    """

    def __init__(self, database: Any, *, project_graphs: Any, outbox: Any) -> None:
        self.database = database
        self.project_graphs = project_graphs
        self.outbox = outbox
        from collections import OrderedDict
        from threading import Lock
        from management_common.state.notifications import GenerationCache
        self._identity_cache = GenerationCache()
        self._record_cache = OrderedDict()
        self._record_cache_lock = Lock()

    def discovery_records(self) -> list[dict[str, Any]]:
        """Read only registered home nodes, without hydrating graph references or workspaces."""
        from management_common.database.time import iso_time
        from management_portal.execution import transaction_facts
        from ..relation_work_storage import observation_status

        with self.database.read() as connection:
            rows = connection.execute(f"""
                SELECT r.resident_id, n.lineage_id, l.title AS lineage_title,
                       l.description AS lineage_description, l.project_id, r.title,
                       e.status, r.backend, r.created_at, r.updated_at,
                       l.revision AS lineage_revision, l.updated_at AS lineage_refresh_signature
                FROM residents r JOIN lineage_nodes n ON n.node_id=r.resident_id
                JOIN lineages l ON l.lineage_id=n.lineage_id
                LEFT JOIN {transaction_facts.current_execution_facts()} e ON e.agent_id=r.resident_id
                WHERE n.node_type='resident' AND r.registration_state='ready'
                ORDER BY r.resident_id
            """).fetchall()
        return [{
            **row, "lineage_title": row["lineage_title"] or row["lineage_id"],
            "lineage_description": row["lineage_description"] or "", "project_id": row["project_id"] or "",
            "title": row["title"] or row["resident_id"], "status": observation_status(row["status"]),
            "backend": row["backend"] or "", "created_at": iso_time(row["created_at"]) or "",
            "updated_at": iso_time(row["updated_at"]) or "", "lineage_revision": int(row["lineage_revision"] or 0),
            "lineage_refresh_signature": iso_time(row["lineage_refresh_signature"]) or "",
        } for row in rows]

    def search_records(self, resident_ids: list[str] | None = None) -> list[dict[str, Any]]:
        """Only the identity, visibility and ordering facts used by SearchResidents."""
        from management_common.database.time import iso_time

        if resident_ids == []:
            return []
        # Keep the catalog's membership semantics: only the full directory
        # includes identities awaiting graph repair. Explicit IDs have their
        # own order, so they need no session observations.
        columns = (
            "r.resident_id, r.title, r.personal_owner_id, r.registration_state, "
            "n.lineage_id, l.title AS lineage_title"
        )
        with self.database.read() as connection:
            if resident_ids is not None:
                rows = connection.execute(f"""
                    SELECT {columns}
                    FROM residents r JOIN lineage_nodes n ON n.node_id=r.resident_id
                    LEFT JOIN lineages l ON l.lineage_id=n.lineage_id
                    WHERE r.resident_id=ANY(%s)
                """, (resident_ids,)).fetchall()
                return [dict(row) for row in rows]
            rows = connection.execute(f"""
                SELECT {columns}, r.updated_at, s.last_turn_usage_at
                FROM residents r LEFT JOIN lineage_nodes n ON n.node_id=r.resident_id
                LEFT JOIN lineages l ON l.lineage_id=n.lineage_id
                LEFT JOIN resident_sessions s ON s.resident_id=r.resident_id
                ORDER BY r.resident_id
            """).fetchall()
        return [
            {**row, "last_turn_usage_at": iso_time(row["last_turn_usage_at"]),
             "updated_at": iso_time(row["updated_at"])}
            for row in rows
        ]

    def context_usage_records(self, resident_ids: list[str]) -> list[dict[str, Any]]:
        """Canvas pressure uses the last observation, its reset boundary and access facts."""
        if not resident_ids:
            return []
        with self.database.read() as connection:
            rows = connection.execute("""
                SELECT r.resident_id, r.personal_owner_id, n.lineage_id,
                       s.last_token_usage_json, s.last_token_usage_at,
                       s.last_model_context_window, s.context_reset_at
                FROM residents r JOIN lineage_nodes n ON n.node_id=r.resident_id
                LEFT JOIN resident_sessions s ON s.resident_id=r.resident_id
                WHERE r.resident_id=ANY(%s)
            """, (resident_ids,)).fetchall()
        return [resident_from_row(row) for row in rows]

    def forward_records(self, *, resident_id="", lineage_id="", scope_id=""):
        """Read only attached contacts in the selected part of the directory."""
        where, args = "", ()
        if resident_id:
            where, args = "WHERE r.resident_id=%s", (resident_id,)
        elif lineage_id:
            where, args = "WHERE n.lineage_id=%s", (lineage_id,)
        elif scope_id == "system":
            where = "WHERE coalesce(l.project_id, '')=''"
        elif scope_id.startswith("project:") and scope_id != "project:":
            where, args = "WHERE l.project_id=%s", (scope_id[8:],)
        elif scope_id:
            return []
        with self.database.read() as connection:
            rows = connection.execute(f"""
                SELECT r.resident_id, r.title, r.personal_owner_id,
                       n.lineage_id, l.title AS lineage_title, l.project_id
                FROM residents r JOIN lineage_nodes n ON n.node_id=r.resident_id
                JOIN lineages l ON l.lineage_id=n.lineage_id
                {where} ORDER BY r.resident_id
            """, args)
            return [dict(row) for row in rows]

    def all_residents(self) -> list[dict[str, Any]]:
        with self.database.snapshot() as connection:
            rows = connection.execute(
                # Identity and owned Workspace outlive graph attachment. Keep
                # every live identity in the catalog (including directory users
                # undergoing membership repair).
                resident_select("WHERE TRUE ORDER BY r.resident_id", include_deleted=True)
            ).fetchall()
            facts = _ResidentRows.read(connection, rows)
        return facts.project()

    def _forget_record(self, resident_id):
        with self._record_cache_lock:
            self._record_cache.pop(resident_id, None)

    def resident_record(self, resident_id: str, *, include_deleted: bool = False) -> dict[str, Any]:
        # A writer or a caller already pinned to a database snapshot must see only
        # that transaction. Deleted history is read from the permanent ledger.
        if include_deleted or self.database._current_connection() is not None:
            return self._load_record(resident_id, include_deleted)
        from management_common.state.notifications import generations
        from management_common.portal.database import _database_schema
        clock = generations()
        with self._record_cache_lock:
            saved = self._record_cache.get(resident_id)
            if saved is not None and clock.current(saved[0]):
                self._record_cache.move_to_end(resident_id)
                return deepcopy(saved[1])

        # Membership and workspace dependencies become known during hydration.
        # Use domain-wide generations only across the read, then retain exact keys.
        schema = self.database.schema
        ws = _database_schema("workspace")
        projects = _database_schema("resource_registry")
        domains = [(schema, key) for key in ("resident","resident_session","lineage","family")]
        domains.extend([(ws,"workspace"),(projects,"project")])
        barrier = clock.snapshot(*(f"{s}:{d}:*" for s,d in domains))
        record = self._load_record(resident_id, False)
        if barrier is not None:
            deps = {f"{schema}:resident:{resident_id}", f"{schema}:resident_session:{resident_id}"}
            for s,d,identifier in ((schema,"lineage",record.get("lineage_id")),
                                   (schema,"family",record.get("family",{}).get("family_id")),
                                   (projects,"project",record.get("lineage_project_id")),
                                   (projects,"project",record.get("project_id"))):
                if identifier:
                    deps.add(f"{s}:{d}:{identifier}")
            for wid in [record.get("owned_workspace_id"),*(b["workspace_id"] for b in record["workspace_bindings"])]:
                if wid:
                    deps.add(f"{ws}:workspace:{wid}")
            token = clock.snapshot(*deps)
            with self._record_cache_lock:
                if token is not None and clock.current(barrier) and clock.current(token):
                    self._record_cache[resident_id] = (token,deepcopy(record))
                    if len(self._record_cache)>1024:
                        self._record_cache.popitem(last=False)
        return record

    def _load_record(self, resident_id, include_deleted):
        with self.database.snapshot() as connection:
            if include_deleted:
                deleted = self.resident_deletion(resident_id)
                if deleted:
                    return deleted
            row = connection.execute(
                resident_select('WHERE r.resident_id=%s', include_deleted=include_deleted), (resident_id,)
            ).fetchone()
            if row is None:
                raise KeyError(resident_id)
            facts = _ResidentRows.read(connection, [row])
        return facts.project()[0]

    def resident_usage_memberships(self, resident_ids: Iterable[str]) -> list[dict[str, str]]:
        """Return only resident_id/lineage_id for the requested live subset.

        Preserve request order and omit repeated IDs, without loading Resident
        domain subrecords, Workspace projections, graph or permission state.
        """
        requested = list(dict.fromkeys(str(rid) for rid in resident_ids if str(rid)))
        if not requested:
            return []
        values: dict[str, dict[str, str]] = {}
        with self.database.snapshot() as connection:
            for start in range(0, len(requested), 500):
                for row in connection.execute(
                    'SELECT r.resident_id,n.lineage_id FROM residents r JOIN lineage_nodes n ON n.node_id=r.resident_id '
                    'WHERE r.resident_id=ANY(%s)',
                    (requested[start:start + 500],),
                ).fetchall():
                    values[row['resident_id']] = {'resident_id': row['resident_id'], 'lineage_id': row['lineage_id']}
        return [values[rid] for rid in requested if rid in values]

    def resident_identity_records(self, resident_ids: Iterable[str]) -> list[dict[str, Any]]:
        """Current identity and Family roles for authorization and activity reads.

        Workspace paths and Watchboards belong to their own views. Reading a
        status must not resolve every member's filesystem bindings.
        """
        requested = list(dict.fromkeys(str(item) for item in resident_ids if str(item)))
        if not requested:
            return []
        if self.database._current_connection() is not None:
            return self._load_identity_records(requested)
        from management_common.state.notifications import generations
        schema = self.database.schema

        def dependencies(rows):
            return (*(f"{schema}:resident:{rid}" for rid in requested),
                    *(f"{schema}:lineage:{row['lineage_id']}" for row in rows),
                    *(f"{schema}:family:{row['family']['family_id']}" for row in rows if row.get("family")))

        return deepcopy(self._identity_cache.read_dynamic(
            tuple(requested), tuple(f"{schema}:{domain}:*" for domain in ("resident", "lineage", "family")),
            lambda: self._load_identity_records(requested), dependencies, clock=generations(self.database.dsn)))

    def admission_records(self, resident_ids):
        return self._load_identity_records(resident_ids, session=True)

    def _load_identity_records(self, requested, *, session=False):
        # Identity and role must describe the same committed membership.
        identity = resident_select("WHERE r.resident_id = ANY(%s)", session=session)
        with self.database.read() as connection:
            rows = connection.execute(f"""
                SELECT identity.*, to_jsonb(membership.*) AS family_role
                FROM ({identity}) identity
                LEFT JOIN ({family_storage.RESIDENT_ROLES_SQL}) membership USING (resident_id)
            """, (requested, requested)).fetchall()
        records = {row["resident_id"]: {**resident_from_row(row), "family": row["family_role"] or {}}
                   for row in rows}
        return [records[rid] for rid in requested if rid in records]

    def resident_work_ids(self) -> list[str]:
        """Select identities with a turn or queued input without Workspace reads."""
        with self.database.read() as connection:
            rows = connection.execute(
                "SELECT resident_id FROM residents WHERE resident_id IN ("
                "SELECT resident_id FROM resident_execution_work UNION "
                "SELECT resident_id FROM resident_mailbox WHERE place='queue') ORDER BY resident_id"
            ).fetchall()
        return [row['resident_id'] for row in rows]

    def residents_by_id(self, resident_ids: Iterable[str]) -> list[dict[str, Any]]:
        requested = list(dict.fromkeys(str(item) for item in resident_ids if str(item)))
        if not requested:
            return []
        placeholders = ",".join("%s" for _ in requested)
        with self.database.snapshot() as connection:
            rows = connection.execute(
                resident_select(f"WHERE r.resident_id IN ({placeholders})"),
                requested,
            ).fetchall()
            facts = _ResidentRows.read(connection, rows)
        values = {row["resident_id"]: row for row in facts.project()}
        return [values[item] for item in requested if item in values]

    def live_resident_ids(self, resident_ids: Iterable[str]) -> set[str]:
        """Residents not deleted that are still a node of a Lineage that is not deleted."""
        return self._live_ids(resident_ids, ready_only=False)

    def registered_ids(self, resident_ids: Iterable[str] | None) -> set[str]:
        """Activity needs only registered identities, never a session or workspace."""
        return self._live_ids(resident_ids, ready_only=True)

    def _live_ids(self, resident_ids: Iterable[str] | None, *, ready_only: bool) -> set[str]:
        filters = ["r.registration_state='ready'"] if ready_only else []
        parameters = []
        if resident_ids is not None:
            requested = list(dict.fromkeys(str(item) for item in resident_ids if str(item)))
            if not requested:
                return set()
            filters.append("r.resident_id = ANY(%s)")
            parameters.append(requested)
        with self.database.read() as connection:
            rows = connection.execute(
                "SELECT r.resident_id FROM residents r "
                "JOIN lineage_nodes n ON n.node_id=r.resident_id AND n.node_type='resident' "
                "JOIN lineages l ON l.lineage_id=n.lineage_id "
                "WHERE " + " AND ".join(filters),
                tuple(parameters),
            ).fetchall()
        return {row['resident_id'] for row in rows}

    def residents_for_lineage(self, lineage_id: str) -> list[dict[str, Any]]:
        with self.database.snapshot() as connection:
            rows = connection.execute(
                resident_select(
                    'WHERE r.lineage_id=%s ORDER BY r.resident_id'
                ),
                (lineage_id,),
            ).fetchall()
            facts = _ResidentRows.read(connection, rows)
        return facts.project()

    def put_resident_record(
        self, resident_id: str, value: Mapping[str, Any], *, commit_configuration: bool = False, commit_intake: bool = False,
    ) -> str:
        from ..resident import workspace_storage as resident_workspace_storage
        from ..resident.settings_contract import split_runtime_settings
        record = deepcopy(dict(value))
        resident_storage.validate_record_fields(record)
        if record.get('resident_id') != resident_id:
            raise ValueError('Resident record identity must match its storage key')
        record['execution_settings'], record['harness_config'] = split_runtime_settings({
            **(record.get('execution_settings') or {}),
            'agent_harness': record.get('harness_config') or {},
        }, backend=record.get('backend', ''))

        def write(connection: Any) -> str:
            from management_portal.resources.deleted_identity_boundary import require_live_identity
            from management_portal.resources.workspace.store import get_workspace_store
            from ..workspace_dependencies import lock_workspace_selection
            get_workspace_store().cleanup.lock(connection)
            require_live_identity(connection, resident_id, parents=[record.get('lineage_id')])
            prior = connection.execute('SELECT n.lineage_id,l.project_id AS current_project_id,r.backend,r.owned_workspace_id,r.intake_open,r.intake_transition_id,r.registration_state,r.directory_json FROM residents r LEFT JOIN lineage_nodes n ON n.node_id=r.resident_id LEFT JOIN lineages l ON l.lineage_id=n.lineage_id WHERE r.resident_id=%s FOR UPDATE OF r', (resident_id,)).fetchone()
            if prior is not None and prior['lineage_id'] == record.get('lineage_id'):
                # A runtime snapshot can predate a Project rename. Its projected
                # project_id is not authority over the current home; rebase only
                # the generated Project-valued scope, never same-named users.
                before_project = str(record.get('project_id') or '')
                current_project = str(prior['current_project_id'] or '')
                if before_project and current_project and before_project != current_project:
                    from ..principal_hierarchy import renamed_project_assignment
                    assignment = record.get('principal_hierarchy')
                    if assignment is not None:
                        record['principal_hierarchy'] = renamed_project_assignment(assignment, before_project, current_project)
            from ..directory_owner import directory_metadata
            from management_common.location_records import located_record
            record['directory'] = directory_metadata(
                located_record(prior['directory_json']) if prior and prior['directory_json'] else None,
                resident_id, creating=prior is None,
            )
            if prior is None:
                from management_portal.execution.accounts.selection_contract import initial_quota_policy
                from ..resident.tool_defaults import initial_settings
                record['execution_settings'] = {**initial_quota_policy(), **initial_settings(connection, record)}
            for field in ('deleted_at', 'deleted_by', 'historical_project_id'):
                if record.get(field) is not None:
                    raise ValueError('Resident deletion facts require the deletion owner')
            if prior is not None and not commit_configuration:
                # Runtime/identity saves may carry an older configuration snapshot.
                # Only the configuration owner may replace it or switch backend.
                record['backend'] = prior['backend']
            if prior is not None and not commit_intake:
                for field in ('intake_open', 'intake_transition_id'):
                    record[field] = prior[field]
            if record.get('registration_state') is None:
                # Only registration starts a Resident before its resources are published.
                record['registration_state'] = prior['registration_state'] if prior is not None else 'ready'
            if record.get('registration_state') not in resident_storage.REGISTRATION_STATES:
                raise ValueError('Resident registration_state must be one of ' + ', '.join(resident_storage.REGISTRATION_STATES))
            if prior is not None:
                # Registration chooses the initial state at insertion; only
                # the matching Resource outbox ACK may promote it afterwards.
                # Full-record saves also carry old/derived snapshots. They
                # must neither bypass that ACK nor regress a committed state.
                record['registration_state'] = prior['registration_state']
            if prior is None:
                # Registering a Resident publishes Lineage membership. Check
                # the caller's version in this transaction, before publishing
                # the child, rather than at the later Fork-edge commit. A
                # stale Fork must not leave a child which the same stale
                # precondition then prevents its compensation from deleting.
                from .definition_versions import check_definition_version
                check_definition_version(connection, str(record['lineage_id']))
            if prior and prior['lineage_id'] != record['lineage_id']:
                from management_common.directory.move_store import DirectoryMoveStore
                from .storage import lineage_folders
                homes = lineage_folders([prior['lineage_id'], record['lineage_id']], connection=connection)
                DirectoryMoveStore().require_identity_transfer(connection, resident_id,
                    homes[prior['lineage_id']] / 'residents' / resident_id,
                    homes[record['lineage_id']] / 'residents' / resident_id)
            if prior is None or prior['lineage_id'] != record['lineage_id']:
                from management_common.directory.dependencies import prepare_write
                prepare_write(connection)
            lock_workspace_selection(record, prior=prior, connection=connection)
            workspace_registration.ensure_workspaces(record, connection=connection)
            if prior is None:
                connection.execute("INSERT INTO lineage_nodes(node_id,lineage_id,node_type) VALUES (%s,%s,'resident') "
                                   "ON CONFLICT(node_id) DO NOTHING", (resident_id, record['lineage_id']))
                node = connection.execute('SELECT lineage_id,node_type FROM lineage_nodes WHERE node_id=%s FOR SHARE',
                                          (resident_id,)).fetchone()
                if not node or node['lineage_id'] != record['lineage_id'] or node['node_type'] != 'resident':
                    raise ValueError('Resident registration conflicts with existing graph ownership')
            elif prior['lineage_id'] != record['lineage_id']:
                changed = connection.execute("UPDATE lineage_nodes SET lineage_id=%s WHERE node_id=%s "
                                             "AND lineage_id=%s AND node_type='resident'",
                                             (record['lineage_id'], resident_id, prior['lineage_id'])).rowcount
                if changed != 1:
                    raise ValueError('Resident membership changed; refresh and retry')
            for table, fields in resident_storage.DOMAIN_TABLES.items():
                if table == 'residents' and prior is not None and not commit_configuration:
                    fields = {k: v for k, v in fields.items() if k not in resident_storage.CONFIGURATION_FIELDS}
                resident_storage.put_fields(connection, table, fields, resident_id, record)
            resident_workspace_storage.replace_bindings(connection, resident_id, record['workspace_bindings'])
            if prior is None or prior['lineage_id'] != record['lineage_id']:
                from ..directory_owner import record_resident_directory
                record_resident_directory(connection, resident_id, str(record['lineage_id']))
            lineage_id = str(record.get('lineage_id') or '')
            if lineage_id and (prior is None or prior['lineage_id'] != lineage_id):
                self.project_graphs.materialize_members(connection, lineage_id)
                self.project_graphs.synchronize(connection, self.project_graphs.lineage_projects(
                    connection, [lineage_id, *(() if prior is None else (prior['lineage_id'],))],
                ))
            if self.outbox.current(connection, resident_id, active=True):
                # Session/configuration updates can advance identity metadata
                # while its publication is pending. Fence the old receipt and
                # coalesce the outstanding work with the committed identity.
                row = connection.execute(resident_select('WHERE r.resident_id=%s'), (resident_id,)).fetchone()
                self.outbox.enqueue(
                    connection, resident_id, residents_from_rows(connection, [row])[0],
                )
            # An immediate registration read on this server can precede LISTEN delivery.
            self.database.after_commit(lambda: self._forget_record(resident_id))
            return record["registration_state"]
        return self.database.write(write)

    def read_resident_execution_settings(self, resident_id: str) -> dict[str, Any] | None:
        with self.database.read() as connection:
            return resident_storage.read_execution_settings(connection, resident_id)

    def write_resident_execution_settings(self, resident_id: str, settings: Mapping[str, Any]) -> dict[str, Any]:
        from ..resident.settings_contract import split_runtime_settings
        def write(connection: Any) -> dict[str, Any]:
            row = connection.execute('SELECT backend FROM residents WHERE resident_id=%s FOR UPDATE', (resident_id,)).fetchone()
            if row is None:
                raise KeyError(resident_id)
            execution, harness = split_runtime_settings(settings, backend=row['backend'])
            connection.execute('UPDATE residents SET execution_settings_json=%s,harness_config_json=%s WHERE resident_id=%s',
                               (json_column(execution), json_column(harness), resident_id))
            self.database.after_commit(lambda: self._forget_record(resident_id))
            return resident_storage.read_execution_settings(connection, resident_id)
        return self.database.write(write)

    def write_resident_reporting(self, resident_id: str, settings: Mapping[str, Any]) -> None:
        def write(connection: Any) -> None:
            row = connection.execute(
                "SELECT 1 FROM residents WHERE resident_id=%s FOR UPDATE",
                (resident_id,),
            ).fetchone()
            if row is None:
                raise KeyError(resident_id)
            updated = connection.execute(
                "UPDATE residents SET reporting_json=%s WHERE resident_id=%s RETURNING resident_id",
                (json_column(settings), resident_id),
            ).fetchone()
            if updated is None:
                raise KeyError(resident_id)
            self.database.after_commit(lambda: self._forget_record(resident_id))

        self.database.write(write)

    def remove_residents(self, deletion_records: Iterable[Mapping[str, Any]]) -> list[str]:
        """Retain identity permanently; repeat deletion preserves the first facts.

        The lifecycle service owns quiescing work and detaching graph edges in
        the same enclosing transaction. Agent and historical records remain.
        """
        values = [dict(record) for record in deletion_records]
        if any(not record.get('resident_id') or not record.get('deleted_at') for record in values):
            raise ValueError('Resident deletion requires identity and deleted_at')

        def write(connection: Any) -> list[str]:
            from management_common.directory.cleanup_store import get_directory_cleanup_store
            # Registration locks the definition before directory cleanup. Graph
            # removal updates the same definition even without a version guard.
            # Lock all affected teams in a stable order before taking the path lock.
            resident_ids = [record["resident_id"] for record in values]
            locked = connection.execute(
                "SELECT lineage_id FROM lineages WHERE lineage_id IN "
                "(SELECT lineage_id FROM lineage_nodes WHERE node_id=ANY(%s::text[])) "
                "ORDER BY lineage_id FOR NO KEY UPDATE", (resident_ids,),
            ).fetchall()
            locked_lineages = {row["lineage_id"] for row in locked}
            get_directory_cleanup_store().lock(connection)
            workspace_paths = []
            for record in sorted(values, key=lambda value: value['resident_id']):
                rid = record['resident_id']
                prior = connection.execute(
                    'SELECT title,personal_owner_id FROM residents WHERE resident_id=%s FOR UPDATE', (rid,),
                ).fetchone()
                if prior is None:
                    if self.resident_deletion(rid):
                        continue
                    raise KeyError(rid)
                from ..directory_owner import delete_folder
                from .storage import lineage_folders
                from pathlib import Path
                membership = connection.execute('SELECT lineage_id FROM lineage_nodes WHERE node_id=%s', (rid,)).fetchone()
                if membership:
                    lid = membership["lineage_id"]
                    if lid not in locked_lineages:
                        raise RuntimeError("Resident membership changed during deletion")
                    folder = lineage_folders([lid], connection=connection)[lid]
                else:
                    raise RuntimeError("Resident has no canonical Lineage directory: " + rid)
                from ..graph.deletions import deletion_scope, remove_graph_objects
                from management_portal.resources.directory.registrations import record_removal
                from ..family import relay_storage

                project = connection.execute("SELECT project_id FROM lineages WHERE lineage_id=%s", (lid,)).fetchone()
                actor = record.get("deleted_by") or ""
                with deletion_scope(connection):
                    self.outbox.cancel_for_deletion(connection, rid)
                    record_removal(connection, "resident", rid, actor=actor, title=prior["title"], parent_id=lid,
                                   owner_id=prior["personal_owner_id"] or "", project_id=project["project_id"] or "",
                                   deleted_at=record["deleted_at"], cleanup={key: record[key] for key in
                                       ("execution_ack", "release_binding") if key in record})
                    plan = delete_folder(connection, table="residents", identity=rid,
                                         folder=Path(folder) / "residents" / rid, actor=actor,
                                         deleted_at=record["deleted_at"])
                    workspace_paths.extend(plan["workspace_paths"])
                    relay_storage.purge_resident(connection, rid)
                    remove_graph_objects(connection, lid, [rid], actor=actor, at=record["deleted_at"], include_residents=True)
                    connection.execute("DELETE FROM resident_creation_operations WHERE operation_json->>'resident_id'=%s", (rid,))
                    connection.execute("DELETE FROM residents WHERE resident_id=%s", (rid,))
                    self.database.after_commit(lambda rid=rid: self._forget_record(rid))
            return list(dict.fromkeys(workspace_paths))
        return self.database.write(write)

    def resident_deletion(self, resident_id: str) -> dict[str, Any] | None:
        from management_common.database.time import iso_time
        from management_common.state import deletions
        with self.database.snapshot() as connection:
            row = deletions.get(connection, "resident", resident_id)
        if not row:
            return None
        return {"resident_id": resident_id, "title": row["title"], "workspace_bindings": [],
                **({"lineage_id": row["parent_id"]} if row["parent_id"] else {}),
                "personal_owner_id": row["owner_id"], "project_id": row["project_id"],
                "deleted_at": iso_time(row["deleted_at"]), "deleted_by": row["deleted_by"]}
