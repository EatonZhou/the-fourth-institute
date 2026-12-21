"""Read-only relational snapshots and portable SQL from selected rows.

Credential columns are never read; only public User IDs enter anonymization.
Definitions and historical rows have
separate selectors; a Project selection cannot expand into its contents.
"""
from __future__ import annotations

import os
import hashlib
import json
import re
import shutil
import subprocess
import tempfile
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path

from management_common.postgres.database import pooled_connection
from psycopg import sql
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from management_common.portal.database import _database_schema, portal_database_url
from management_portal.resources.config import resource_database_schema
from management_portal.society_service.lineage.release_snapshot import STRUCTURE_COLUMNS, read_structure_rows
from . import archive_sql
from .sanitize import scrub

SCHEMAS = ("society", "agent", "resident_context", "resource_registry", "workspace", "templates", "permission", "workbenches", "execution_accounts", "execution_account_usage", "article", "portal_notice", "instruction_receipts", "portal_changes")
STRUCTURE = frozenset(STRUCTURE_COLUMNS)


def _private_runtime_fact(schema, table, row):
    # A collection revision shares a table with portable collection revisions.
    if (schema, table) == ("resource_registry", "registry_collections") and row.get("collection") == "resident_tool_prompt_receipts":
        return True
    from management_common.feature_contributions import contributions
    return any(exclude(schema, table, row) for _, exclude in contributions('distribution.exclude_row'))


def _portable_row(tables, policies, schema, name, row):
    key = schema, name
    if key not in tables or _private_runtime_fact(schema, name, row):
        return None
    policy = policies.get(key)
    if policy is None or policy.export != "keep":
        return None
    if key == ("article", "build_settings") and row.get("compiler") is None:
        return None
    if key == ("society", "lineage_program_work"):
        if row.get("collection") != "event_sources" or row.get("secondary", ""):
            return None
        row = {**row, "payload": {"paused": True}}
    return {column: value for column, value in row.items()
            if column in tables[key].columns and column not in policy.redact}


@dataclass
class Table:
    schema: str
    name: str
    columns: dict
    primary: tuple


class ReferenceClosureError(ValueError):
    def __init__(self, missing):
        self.missing_references = missing
        super().__init__('Export has missing foreign-key references: ' + json.dumps(missing, ensure_ascii=False))


def _validate_definition_input(definition):
    """Validate the portable graph boundary without resolving or inventing facts."""
    def require(condition, path, reason="incomplete_definition_graph"):
        if not condition:
            raise ValueError(f"{reason} at {path}")

    def text(value):
        return isinstance(value, str) and bool(value)

    require(isinstance(definition, dict), ())
    require(text(definition.get("lineage_id")), ("lineage_id",))
    program = definition.get("program")
    require(isinstance(program, dict), ("program",))
    indexes = {}
    for name, rows, path in (
        ("component", program.get("components"), ("program", "components")),
        ("wire", program.get("wires"), ("program", "wires")),
        ("function_block", definition.get("function_blocks"), ("function_blocks",)),
    ):
        require(isinstance(rows, list), path)
        index = {}
        for position, row in enumerate(rows):
            location = (*path, position)
            require(isinstance(row, dict) and text(row.get("id")), location)
            require(row["id"] not in index, (*location, "id"), "duplicate_definition_identity")
            index[row["id"]] = row
            if name != "function_block":
                require(text(row.get("kind")), (*location, "kind"))
                require("config" not in row or isinstance(row["config"], dict), (*location, "config"))
            if name == "wire":
                for key in ("source", "target"):
                    require(text(row.get(key)), (*location, key))
        indexes[name] = index
    for position, block in enumerate(definition["function_blocks"]):
        path = ("function_blocks", position)
        require(isinstance(block.get("elements"), list), (*path, "elements"))
        for offset, element in enumerate(block["elements"]):
            location = (*path, "elements", offset)
            require(isinstance(element, dict) and text(element.get("id")) and text(element.get("kind")), location)
            kind = element["kind"]
            if kind in indexes:
                require(element["id"] in indexes[kind], (*location, "id"), "missing_definition_membership_target")
        if block.get("family"):
            family = block["family"]
            require(isinstance(family, dict), (*path, "family"))
            for key in ("facade", "router", "steward"):
                require(text(family.get(key)), (*path, "family", key))
            require(isinstance(family.get("members"), list) and all(text(item) for item in family["members"]),
                    (*path, "family", "members"))
            bindings = family.get("role_bindings", {})
            require(isinstance(bindings, dict), (*path, "family", "role_bindings"))
            for key, identity in bindings.items():
                location = (*path, "family", "role_bindings", key)
                require(text(identity) and identity in indexes["function_block"], location,
                        "missing_definition_role_binding")
                role = indexes["function_block"][identity].get("role")
                require(isinstance(role, dict) and role.get("key") == key and role.get("family_id") == block["id"], location,
                        "mismatched_definition_role_binding")
        if block.get("role"):
            role = block["role"]
            require(isinstance(role, dict) and text(role.get("key")), (*path, "role"))
            require(isinstance(role.get("duties"), dict), (*path, "role", "duties"))
            for key, identity in role["duties"].items():
                location = (*path, "role", "duties", key)
                require(text(identity) and identity in indexes["function_block"], location,
                        "missing_definition_duty_binding")
                duty = indexes["function_block"][identity].get("duty")
                require(isinstance(duty, dict), location)
                parameters = duty.get("parameters", {})
                require(isinstance(parameters, dict), (*location, "parameters"))
                if parameters.get("family_task"):
                    require(isinstance(parameters.get("prompt"), str), (*location, "parameters", "prompt"))


class DatabaseSnapshot:
    def __init__(self, connection):
        self.connection = connection
        self.tables = {}
        self.schemas = {}
        names = {row["schema_name"] for row in connection.execute("SELECT schema_name FROM information_schema.schemata")}
        for logical in SCHEMAS:
            actual = _database_schema(logical)
            if actual not in names:
                continue
            self.schemas[logical] = actual
            columns = connection.execute("""
                SELECT c.table_name, c.column_name, c.data_type
                FROM information_schema.columns c
                JOIN information_schema.tables t USING (table_catalog, table_schema, table_name)
                WHERE c.table_schema = %s AND t.table_type = 'BASE TABLE'
                ORDER BY c.table_name, c.ordinal_position
            """, (actual,)).fetchall()
            for row in columns:
                key = (logical, row["table_name"])
                self.tables.setdefault(key, Table(logical, row["table_name"], {}, ())).columns[row["column_name"]] = row["data_type"]
            keys = connection.execute("""SELECT tc.table_name,kcu.column_name FROM information_schema.table_constraints tc
                JOIN information_schema.key_column_usage kcu USING(constraint_catalog,constraint_schema,constraint_name)
                WHERE tc.table_schema=%s AND tc.constraint_type='PRIMARY KEY' ORDER BY kcu.ordinal_position""", (actual,)).fetchall()
            for key in keys:
                self.tables[(logical, key["table_name"])].primary += (key["column_name"],)

    def rows(self, schema, table, *, predicates=None):
        if (schema, table) not in self.tables:
            return []
        source = table
        if (schema, table) == ("agent", "payloads") and ("agent", "compaction_parts") in self.tables:
            # Scrub/export only the selected payloads, with their original logical bytes.
            source = "payloads_read"
        query = sql.SQL("SELECT * FROM {}.{}").format(sql.Identifier(self.schemas[schema]), sql.Identifier(source))
        values = []
        if predicates is not None:
            clauses = []
            for column, accepted in predicates.items():
                accepted = sorted(set(accepted))
                if column in self.tables[(schema, table)].columns and accepted:
                    clauses.append(sql.SQL("{}::text = ANY(%s)").format(sql.Identifier(column)))
                    values.append([str(item) for item in accepted])
            if not clauses:
                return []
            query += sql.SQL(" WHERE ") + sql.SQL(" OR ").join(clauses)
        return self.connection.execute(query, values).fetchall()

    def read_index(self, *, resource_ids=None, resource_type=None, query=''):
        # The index is a projection, used only to locate explicitly selected content.
        schema = _database_schema(resource_database_schema())
        present = self.connection.execute("SELECT to_regclass(%s) AS name", (schema + ".resource_index_records",)).fetchone()
        if not present["name"]:
            return {}
        clauses, values = [], []
        if resource_ids is not None:
            identities = sorted(set(resource_ids))
            if not identities:
                return {}
            clauses.append(sql.SQL('resource_id = ANY(%s)'))
            values.append(identities)
        if resource_type:
            clauses.append(sql.SQL("record_json->>'resource_type' = %s"))
            values.append(resource_type)
        if query:
            clauses.append(sql.SQL("strpos(lower(resource_id || ' ' || coalesce(record_json->>'title','')), lower(%s)) > 0"))
            values.append(query)
        statement = sql.SQL("SELECT resource_id,record_json FROM {}.resource_index_records").format(sql.Identifier(schema))
        if clauses:
            statement += sql.SQL(' WHERE ') + sql.SQL(' AND ').join(clauses)
        rows = self.connection.execute(statement, values)
        records = {row["resource_id"]: row["record_json"] for row in rows}
        from .candidate_records import current_records
        return current_records(self, records)

    def source_identity_names(self):
        """Read public User identities, never authentication fields or grants."""
        if hasattr(self, "_source_identity_names"):
            return list(self._source_identity_names)
        names = set(self.read_index(resource_type="user"))
        # Identity authority, not index completeness, defines the human set.
        # Select only public primary keys on the same readonly SQL snapshot.
        schema = _database_schema("portal_identity")
        query = sql.SQL("SELECT username FROM {}.user_accounts").format(sql.Identifier(schema))
        if self.connection.execute("SELECT to_regclass(%s) AS name", (schema + ".user_accounts",)).fetchone()["name"]:
            names.update(row["username"] for row in self.connection.execute(query))
        self._source_identity_names = tuple(sorted(names))
        return list(self._source_identity_names)

    def installation_site_config(self):
        from management_common.site.config import read_site_config
        from .native_switches import minimal_site_config
        return minimal_site_config(read_site_config())

    def lineage_candidate(self, identity):
        """Read the graph for a candidate already selected by the caller."""
        from management_portal.society_service.lineage.release_snapshot import read_definitions

        return read_definitions(self.connection, self.schemas["society"], [identity])[identity]

    def current_definitions(self, lineage_ids):
        """Read complete graphs on this exported snapshot, without initializing owners."""
        from management_portal.society_service.lineage.release_snapshot import read_definitions

        ids = set(lineage_ids)
        if not ids:
            return {}
        result = read_definitions(self.connection, self.schemas["society"], ids)
        # The owner projection omits empty optional collections. Export expects
        # the known-empty shape for hydrated definitions only.
        for definition in result.values():
            definition.setdefault('function_blocks', [])
        return result

    def _read_structure_rows(self, name, predicates):
        physical = set(self.tables["society", name].columns)
        declared = set(STRUCTURE_COLUMNS[name])
        if physical != declared:
            raise ValueError(
                f"Lineage structure schema differs for {name}: "
                f"undeclared={sorted(physical - declared)}, missing={sorted(declared - physical)}"
            )
        return read_structure_rows(self.connection, self.schemas["society"], name, predicates)

    def definition_rows(self, lineage_ids):

        lineage_ids = set(lineage_ids)
        if not lineage_ids:
            return {}
        output = {}

        def take(name, **predicates):
            table = self.tables.get(("society", name))
            if not table:
                return []
            rows = self._read_structure_rows(name, predicates) if all(
                values and column in table.columns for column, values in predicates.items()
            ) else []
            live = [row for row in rows if all(
                row.get(column) in values for column, values in predicates.items()
            )]
            output["society", name] = live
            return live

        for name in ("lineages", "lineage_layout_positions",
                     "lineage_nodes", "lineage_node_references", "lineage_edges",
                     "function_blocks", "families"):
            take(name, lineage_id=lineage_ids)
        nodes = output.get(("society", "lineage_nodes"), [])
        resident_ids = {row["node_id"] for row in nodes if row.get("node_type") == "resident"}
        active = {row["resident_id"] for row in take("residents", resident_id=resident_ids)}
        stale = resident_ids - active
        owned = {row["node_id"] for row in nodes} - stale
        take("lineage_components", node_id=owned)
        take("resident_workspace_bindings", resident_id=active)

        def identities(name, column):
            return {row[column] for row in output.get(("society", name), [])}

        blocks = identities("function_blocks", "function_block_id") | {
            row["node_id"] for row in nodes if row.get("node_type") == "function_block"
        }
        for name in ("function_block_elements", "function_block_duties"):
            take(name, function_block_id=blocks)
        instances = take("template_instances", lineage_id=lineage_ids)
        take("template_instance_elements", instance_id={row['instance_id'] for row in instances})
        take("family_residents", family_id=identities("families", "family_id"), resident_id=active)

        for key, rows in output.items():
            output[key] = [row for row in rows if not any(row.get(field) in stale for field in
                          ('resident_id', 'node_id', 'element_id', 'source_node_id', 'target_node_id'))]
        # Export the graph owner’s current definitions from this snapshot.
        configs = {'lineage_components': {}, 'lineage_edges': {}}
        duty_prompts = {}
        has_config = any('config_json' in row for name in configs for row in output.get(('society', name), []))
        definitions = self.current_definitions(lineage_ids) if has_config or output.get(('society', 'function_block_duties')) else {}
        for definition in definitions.values():
            _validate_definition_input(definition)
            for table, collection in (('lineage_components', 'components'), ('lineage_edges', 'wires')):
                for item in definition['program'][collection]:
                    config = item.get('config')
                    if item['id'] in configs[table] and configs[table][item['id']] != config:
                        raise ValueError('Conflicting definition for shared graph object: ' + item['id'])
                    configs[table][item['id']] = config
            for block in definition.get('function_blocks', ()):
                if block.get('duty'):
                    duty_prompts[block['id']] = (block['duty'].get('memory') or {}).get('prompt', '')
        for name, identity in (('lineage_components', 'node_id'), ('lineage_edges', 'edge_id')):
            for row in output.get(('society', name), []):
                if 'config_json' in row:
                    # Non-wire relations are not executable configurations.
                    if name == 'lineage_edges' and row.get('edge_type') not in (None, 'route', 'target', 'watch'):
                        continue
                    row['config_json'] = configs[name][row[identity]]
        for row in output.get(('society', 'function_block_duties'), []):
            row['memory_prompt'] = duty_prompts[row['function_block_id']]
        return output

    def historical_rows(self, resident_ids, lineage_ids):
        output = {}
        def take(schema, name, **fields):
            result = self.rows(schema, name, predicates=fields)
            output[schema, name] = result
            return result
        def values(rows, field):
            return {r[field] for r in rows if isinstance(r.get(field), str) and r[field]}
        policies = self.export_policies()
        # Direct business ownership takes precedence over reused message IDs.
        for (schema, name), table in self.tables.items():
            if schema not in {'society', 'resident_context'} or (schema == 'society' and name in STRUCTURE):
                continue
            policy = policies.get((schema, name))
            if policy is None:
                continue
            # Freezing an active trigger path reads its checkpoint before discarding it.
            if policy.export != "keep" and (schema, name) != ("society", "trigger_path_work"):
                continue
            if 'resident_id' in table.columns:
                take(schema, name, resident_id=resident_ids)
            elif 'lineage_id' in table.columns:
                take(schema, name, lineage_id=lineage_ids)
        paths = values(output.get(('society', 'trigger_paths'), []), 'trigger_path_id')
        take('society', 'trigger_path_steps', trigger_path_id=paths)
        agents = take('agent', 'agents', agent_id=resident_ids)
        owned_agents = set(resident_ids)
        while True:
            children = self.rows('agent', 'agents', predicates={'parent_agent_id': owned_agents})
            added = values(children, 'agent_id') - owned_agents
            if not added:
                break
            agents.extend(row for row in children if row['agent_id'] in added)
            owned_agents.update(added)
        executions = take('agent', 'executions', agent_id=owned_agents)
        take('agent', 'agent_operations', agent_id=owned_agents)
        take('agent', 'agent_artifacts', agent_id=owned_agents)
        compact = ('agent', 'sequence_members') in self.tables
        if compact:
            sequence_keys = {a['trace_sequence_key'] for a in agents}
            sequence_rows = take('agent', 'sequences', sequence_key=sequence_keys)
            sequences = values(sequence_rows, 'sequence_id')
        else:
            sequences = values(agents, 'trace_sequence_id')
            take('agent', 'sequences', sequence_id=sequences)
        if compact:
            # A selected child owns its frozen selection, including inherited
            # members. Export them into its own tail to avoid importing a parent.
            schema = sql.Identifier(self.schemas['agent'])
            members = self.connection.execute(sql.SQL("""
                SELECT s.tail_key AS block_key, m.ordinal, m.segment_key
                FROM {}.sequence_member_keys m JOIN {}.sequences s USING(sequence_key)
                WHERE s.sequence_id=ANY(%s)
            """).format(schema, schema), (sorted(sequences),)).fetchall()
            output['agent', 'sequence_members'] = members
            segments = take('agent', 'segments', segment_key={m['segment_key'] for m in members},
                            created_by_agent_id=owned_agents)
            segment_keys = {row['segment_key'] for row in segments}
            relations = take('agent', 'segment_relations', source_segment_key=segment_keys, target_segment_key=segment_keys)
            take('agent', 'payloads', payload_key={row['payload_key'] for row in segments})
            take('agent', 'chat_message_positions', sequence_key=sequence_keys)
        else:
            positions = take('agent', 'sequence_segments', sequence_id=sequences)
            segments = take('agent', 'segments', segment_id=values(positions, 'segment_id'), created_by_agent_id=owned_agents)
            segment_ids = values(segments, 'segment_id')
            relations = take('agent', 'segment_relations', source_segment_id=segment_ids, target_segment_id=segment_ids)
            take('agent', 'payloads', payload_ref=values(segments, 'content_ref'))
            take('agent', 'chat_message_positions', sequence_id=sequences)
        for row in relations:
            if row.get('trace_positions'):
                row['trace_positions'] = {agent: facts for agent, facts in row['trace_positions'].items()
                                          if agent in owned_agents} or None
        take('agent', 'execution_inputs', execution_id=values(executions, 'execution_id'))
        for table in ('operation_positions', 'chat_actor_activity'):
            if compact:
                take('agent', table, sequence_key=sequence_keys)
            else:
                take('agent', table, sequence_id=sequences)
        return output

    def export_policies(self):
        from management_common.state.catalog import declarations
        return {tuple(table.name.split(".")): table for owner in declarations() for table in owner.tables}

    def prepare_references(self, selected, archive):
        """Validate every real FK before writing SQL; detach known control refs."""
        policies = self.export_policies()
        # Archive the historical execution after stripping the source session identity.
        portable_executions = [
            clean for row in selected.get(("agent", "executions"), ())
            if row.get("provider_session_ref") is not None
            and (clean := _portable_row(self.tables, policies, "agent", "executions", row)) is not None
        ]
        for (schema, name), rows in list(selected.items()):
            selected[schema, name] = [clean for row in rows
                                      if (clean := _portable_row(self.tables, policies, schema, name, row)) is not None]
        constraints = self.connection.execute('''SELECT sn.nspname AS source_schema,sc.relname AS source_table,c.conname,
            tn.nspname AS target_schema,tc.relname AS target_table,
            ARRAY(SELECT a.attname FROM unnest(c.conkey) WITH ORDINALITY k(n,o) JOIN pg_attribute a ON a.attrelid=c.conrelid AND a.attnum=k.n ORDER BY k.o) AS source_columns,
            ARRAY(SELECT a.attname FROM unnest(c.confkey) WITH ORDINALITY k(n,o) JOIN pg_attribute a ON a.attrelid=c.confrelid AND a.attnum=k.n ORDER BY k.o) AS target_columns,
            ARRAY(SELECT a.attnotnull FROM unnest(c.conkey) WITH ORDINALITY k(n,o) JOIN pg_attribute a ON a.attrelid=c.conrelid AND a.attnum=k.n ORDER BY k.o) AS not_null
            FROM pg_constraint c JOIN pg_class sc ON sc.oid=c.conrelid JOIN pg_namespace sn ON sn.oid=sc.relnamespace
            JOIN pg_class tc ON tc.oid=c.confrelid JOIN pg_namespace tn ON tn.oid=tc.relnamespace
            WHERE c.contype='f' AND sn.nspname=ANY(%s) ORDER BY sn.nspname,sc.relname,c.conname''', (list(self.schemas.values()),)).fetchall()
        logical = {actual: name for name, actual in self.schemas.items()}
        repairs, missing = [], []
        for constraint in constraints:
            source = (logical.get(constraint['source_schema'], constraint['source_schema']), constraint['source_table'])
            target = (logical.get(constraint['target_schema'], constraint['target_schema']), constraint['target_table'])
            columns = constraint['source_columns']
            rows = selected.get(source, [])
            # Execution history remains; a source provider session is a live
            # control binding. Its real owner schema explicitly permits NULL.
            if source == ('agent', 'executions') and target == ('agent', 'provider_sessions') and columns == ['provider_session_ref']:
                if any(constraint['not_null']):
                    raise ValueError('Source execution provider session is not nullable; cannot detach safely')
                count = len(portable_executions)
                archive.extend({'source_schema': source[0], 'source_table': source[1], 'row': row}
                               for row in portable_executions)
                repairs.append({'table':'.'.join(source), 'column':'provider_session_ref', 'action':'detach_nullable_source_control', 'rows':count})
            targets = {tuple(row.get(column) for column in constraint['target_columns']) for row in selected.get(target, [])}
            absent = sum(1 for row in rows if all(row.get(column) is not None for column in columns)
                         and tuple(row.get(column) for column in columns) not in targets)
            if absent:
                missing.append({'constraint':constraint['conname'], 'table':'.'.join(source), 'target':'.'.join(target), 'columns':columns, 'missing_rows':absent})
        # Array members are logical Segment references with the same closure
        # requirement as the source FK on an ordinary relation.
        segments = selected.get(('agent', 'segments'), [])
        compact = ('agent', 'sequence_members') in self.tables
        refs = 'compressed_source_keys' if compact else 'compressed_source_ids'
        segment_ids = {row['segment_key' if compact else 'segment_id'] for row in segments}
        absent_sources = sum(source not in segment_ids for row in segments
                             for source in row.get(refs) or ())
        if absent_sources:
            missing.append({'constraint':'compaction_sources', 'table':'agent.segments',
                            'target':'agent.segments', 'columns':[refs],
                            'missing_rows':absent_sources})
        if missing:
            raise ReferenceClosureError(missing)
        return {'foreign_keys_checked':len(constraints), 'missing_foreign_keys':[], 'detached_control_references':repairs}

    def dump(self, selected, *, mappings=(), frozen_history=()):
        """Schema and content use the same read-only exported PostgreSQL snapshot."""
        from management_common.postgres.configuration import postgres_settings
        settings = postgres_settings()
        binary = shutil.which("pg_dump")
        if not binary:
            candidate = os.path.join(settings["bin"], "pg_dump.exe" if os.name == "nt" else "pg_dump")
            if os.path.isfile(candidate):
                binary = candidate
        if not binary:
            raise RuntimeError("PostgreSQL pg_dump is required")
        snapshot_id = self.connection.execute("SELECT pg_export_snapshot() AS id").fetchone()["id"]
        # pg_dump's default connection does not expand a conninfo-valued
        # PGDATABASE. Translate libpq parameters without secrets in argv.
        from psycopg.conninfo import conninfo_to_dict
        env = {**os.environ}
        for key, value in conninfo_to_dict(portal_database_url()).items():
            env[{"dbname": "PGDATABASE", "connect_timeout": "PGCONNECT_TIMEOUT"}.get(key, "PG" + key.upper())] = value
        if os.path.dirname(binary) == settings["bin"]:
            library = settings["lib"]
            env["LD_LIBRARY_PATH"] = library + ":" + env.get("LD_LIBRARY_PATH", "")
        transient = {
            (str(row["classoid"]), str(row["objoid"]))
            for row in self.connection.execute(
                "SELECT classoid, objoid FROM pg_description "
                "WHERE objsubid = 0 AND description = 'tfi:transient-maintenance'"
            )
        }
        transient.update(archive_sql.rebuilt_trigger_oids(
            self.connection, self.schemas, _database_schema("directory_lifecycle"),
        ))
        restore = Path(binary).with_name("pg_restore.exe" if os.name == "nt" else "pg_restore")

        def output(argv):
            result = subprocess.run(argv, env=env, capture_output=True, text=True)
            if result.returncode:
                diagnostic = scrub(result.stderr.replace(portal_database_url(), "[configured database]"))
                raise RuntimeError(f"Source schema export failed ({Path(argv[0]).name}): {diagnostic[-800:]}")
            return result.stdout

        policies = self.export_policies()
        # Catalog object identities from this MVCC snapshot match the archive TOC.
        with tempfile.TemporaryDirectory(prefix="release-schema-") as folder:
            archive = Path(folder) / "schema.dump"
            command = [binary, "--schema-only", "--no-owner", "--no-privileges", "--no-comments",
                       "--snapshot", snapshot_id, "--format=custom", "--file", archive]
            for schema in self.schemas.values():
                command.extend(["--schema", schema])
            omitted = [sql.Identifier(self.schemas[schema], table).as_string(self.connection)
                       for schema, table in sorted(self.tables)
                       if (policy := policies.get((schema, table))) is None or policy.export == "omit"]
            # A feature can share its SQL schema with core tables. A retained view
            # over an omitted table makes the archive unrestorable. Owner install
            # reconstructs composed views for the features present on the recipient.
            if omitted:
                dependencies = self.connection.execute("""
                    WITH RECURSIVE excluded(oid) AS (
                        SELECT to_regclass(name)::oid FROM unnest(%s::text[]) name
                        UNION
                        SELECT rewrite.ev_class FROM excluded
                        JOIN pg_depend d ON d.refclassid = 'pg_class'::regclass AND d.refobjid = excluded.oid
                        JOIN pg_rewrite rewrite ON d.classid = 'pg_rewrite'::regclass AND d.objid = rewrite.oid
                        JOIN pg_class view_rel ON view_rel.oid = rewrite.ev_class
                        WHERE view_rel.relkind IN ('v', 'm')
                    )
                    SELECT n.nspname, c.relname FROM excluded JOIN pg_class c ON c.oid = excluded.oid
                    JOIN pg_namespace n ON n.oid = c.relnamespace
                    WHERE c.relkind IN ('v', 'm') AND n.nspname = ANY(%s) ORDER BY 1, 2
                """, (omitted, list(self.schemas.values())))
                omitted.extend(sql.Identifier(r["nspname"], r["relname"]).as_string(self.connection)
                               for r in dependencies)
            for relation in omitted:
                command.extend(["--exclude-table", relation])
            output(command)
            entries = []
            for line in output([restore, "--list", archive]).splitlines():
                fields = line.split(maxsplit=3)
                if len(fields) >= 3 and (fields[1], fields[2]) in transient:
                    continue
                entries.append(line)
            selection = Path(folder) / "schema.list"
            selection.write_text("\n".join(entries) + "\n", encoding="utf-8")
            ddl = {}
            for section in ("pre-data", "post-data"):
                rendered = output([restore, "--use-list", selection, "--section", section,
                                   "--no-owner", "--no-privileges", "--file", "-", archive])
                ddl[section] = "\n".join(line for line in rendered.splitlines()
                                         if not line.startswith(("\\restrict ", "\\unrestrict ")))
        # AgentData payload bodies are typed UTF-8 JSON/text, not opaque auth blobs.
        from .privacy import source_users
        source_usernames = sorted(set(source_users(selected)) | set(self.source_identity_names()))
        payload_hashes = {}
        compact_payloads = {}
        canonical = {}
        for row in selected.get(("agent", "payloads"), []):
            body = bytes(row["body"])
            try:
                text = body.decode("utf-8")
                try:
                    text = json.dumps(scrub(json.loads(text), mappings=mappings, source_usernames=source_usernames), ensure_ascii=False, separators=(",", ":"))
                except json.JSONDecodeError:
                    text = scrub(text, mappings=mappings, source_usernames=source_usernames)
                body = text.encode()
            except UnicodeDecodeError:
                raise ValueError("Historical AgentData payload is not auditable text")
            row["body"] = body
            digest = hashlib.sha256(body).hexdigest()
            row["byte_length"] = len(body)
            if "payload_key" in row:
                row["payload_ref"] = "payload_" + digest
                survivor = canonical.setdefault(digest, row)
                compact_payloads[row["payload_key"]] = (row, survivor)
            else:
                row["sha256"] = digest
                payload_hashes[row["payload_ref"]] = digest
        if canonical:
            selected["agent", "payloads"] = list(canonical.values())
        for row in selected.get(("agent", "segments"), []):
            if row.get("payload_key") in compact_payloads:
                previous, survivor = compact_payloads[row["payload_key"]]
                mime = row.get("type_override") or previous["content_type"]
                row["payload_key"] = survivor["payload_key"]
                row["type_override"] = mime if mime != survivor["content_type"] else None
            if row.get("content_ref") in payload_hashes:
                row["content_sha256"] = payload_hashes[row["content_ref"]]
        pieces = [_archive_pre_data(ddl["pre-data"])]
        pieces.append("CREATE SCHEMA distribution_history; CREATE TABLE distribution_history.records(sequence BIGINT PRIMARY KEY,source_schema TEXT NOT NULL,source_table TEXT NOT NULL,original_row JSONB NOT NULL);")
        for sequence, item in enumerate(frozen_history, 1):
            row = _portable_row(self.tables, policies, item["source_schema"], item["source_table"], item["row"])
            if row is None:
                continue
            historical = json.loads(json.dumps(scrub(row, mappings=mappings, source_usernames=source_usernames), default=str))
            pieces.append(sql.SQL('INSERT INTO "distribution_history"."records" ("sequence","source_schema","source_table","original_row") VALUES ({},{},{},{});').format(
                sql.Literal(sequence), sql.Literal(item["source_schema"]), sql.Literal(item["source_table"]), sql.Literal(Jsonb(historical))).as_string(self.connection))
        for (schema, name), rows in sorted(selected.items()):
            rows = [clean for row in rows if (clean := _portable_row(self.tables, policies, schema, name, row)) is not None]
            if not rows:
                continue
            if (schema, name) == ('agent', 'chat_actor_activity'):
                # Owner semantics: one latest activity per sequence/actor.
                # Human anonymization merges actors, not messages or history.
                merged = {}
                for row in rows:
                    clean_actor = scrub(row['actor'], field='actor')
                    key = (row.get('sequence_key', row.get('sequence_id')), clean_actor)
                    if key not in merged or row['latest_at'] > merged[key]['latest_at']:
                        merged[key] = {**row, 'actor': clean_actor}
                rows = list(merged.values())
            table = self.tables[(schema, name)]
            for row in rows:
                if (schema, name) == ('agent', 'operation_positions'):
                    row = {k: v for k, v in row.items() if k not in {'event_ref', 'artifact_ref'}}
                values = []
                for column, value in row.items():
                    # Polymorphic Chat sources with old non-hex IDs are stored
                    # as UTF-8. Apply the same relocation/redaction as the entity ID.
                    if (schema, name, column) == ('agent', 'chat_message_positions', 'source_key') and bytes(value)[:1] == b'\x00':
                        source = bytes(value)[1:].decode('utf-8')
                        value = b'\x00' + scrub(source, mappings=mappings, field='source_id',
                                                source_usernames=source_usernames).encode('utf-8')
                    if column.endswith('_json') and table.columns[column] in {'text', 'character varying'} and value is not None:
                        value = json.loads(value)
                    clean = scrub(value, mappings=mappings, field=column.removesuffix("_json"), source_usernames=source_usernames)
                    if isinstance(clean, (dict, list)) and table.columns[column] in {'text', 'character varying'}:
                        clean = json.dumps(clean, ensure_ascii=False, separators=(',', ':'))
                    if clean is None and value is not None and table.columns[column] in {"text", "character varying"}:
                        clean = ""
                    if table.columns[column] in {"json", "jsonb"} and clean is not None:
                        clean = Jsonb(clean)
                    values.append(sql.Literal(clean))
                query = sql.SQL("INSERT INTO {}.{} ({}) VALUES ({});\n").format(
                    sql.Identifier(schema), sql.Identifier(name), sql.SQL(",").join(map(sql.Identifier, row)), sql.SQL(",").join(values))
                pieces.append(query.as_string(self.connection))
        # Preserve the Resource revision floor after a selected archive restore.
        # pg_dump --schema-only does not carry sequence state.
        if ('resource_registry','registry_collections') in self.tables:
            floor=max([1,*[row['revision'] for (schema,_table),records in selected.items()
                if schema=='resource_registry' for row in records
                if 'collection' in row and type(row.get('revision')) is int]])
            pieces.append(sql.SQL("SELECT setval('resource_registry.registry_revision_seq',{},true);").format(sql.Literal(floor)).as_string(self.connection))
        # Explicit imported bigint keys must never be reused by a fresh writer.
        if ('agent', 'sequence_members') in self.tables:
            for table, column in (('payloads','payload_key'), ('segments','segment_key'),
                                  ('sequences','sequence_key'), ('sequences','tail_key')):
                seq = ("'agent.sequence_block_ids'" if column == 'tail_key' else
                       f"pg_get_serial_sequence('agent.{table}','{column}')")
                pieces.append(f"SELECT setval({seq},coalesce(max({column}),1),count(*)>0) FROM agent.{table};")
        pieces.append(ddl["post-data"])
        if ("agent", "chat_transform_sources") in self.tables:
            pieces.append("SELECT agent.backfill_chat_transform_sources();")
        result = "\n".join(pieces)
        for logical, actual in sorted(self.schemas.items(), key=lambda item: len(item[1]), reverse=True):
            if logical != actual:
                result = re.sub(r"\b" + re.escape(actual) + r"\b", logical, result)
        return result


def _archive_pre_data(ddl):
    # Rebase the target-local Workspace fence advisory key in generated DDL.
    return ddl.replace(
        f'"{_database_schema("directory_lifecycle")}".cleanup:paths',
        '"directory_lifecycle".cleanup:paths',
    )


@contextmanager
def read_snapshot():
    with pooled_connection(portal_database_url(), row_factory=dict_row) as connection:
        connection.execute("BEGIN TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        yield DatabaseSnapshot(connection)
