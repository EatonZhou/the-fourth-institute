from __future__ import annotations

import json
import logging
import threading
import time
from collections.abc import Callable, Iterable, Mapping, MutableMapping
from contextlib import AbstractContextManager
from typing import Any

from management_common.portal.database import portal_database
from .family import relay_storage
from .graph import path_storage as trigger_path_storage; from .family import chat_storage, storage as family_storage; from .resident import storage as resident_storage, execution_storage as resident_execution_storage; from . import program_work_storage, domain_work_storage, relation_work_storage
from .resident import delivery_storage as resident_delivery_storage, prepared_input_storage as resident_prepared_input_storage
from . import blackboard_storage, workspace_dependencies
from .graph import graph_storage, duty_storage; from . import definition_collections; from .lineage import metadata_storage as lineage_metadata_storage
from .graph import delivery_storage as wire_delivery_storage
from .lineage import release_snapshot as lineage_release_snapshot
from .lineage import data_definitions as lineage_data_definitions, data_effect_cleanup as lineage_data_effect_cleanup, data_executions as lineage_data_executions, data_mailbox as lineage_data_mailbox, data_notifications as lineage_data_notifications, data_project_graphs as lineage_data_project_graphs, data_projection_outbox as lineage_data_projection_outbox, data_residents as lineage_data_residents, data_runtime as lineage_data_runtime
from management_portal.tools import application_targets
from .runtime_read_models import create_runtime_read_models


LOGGER = logging.getLogger(__name__)


LINEAGE_DATA_SCHEMA = "tfi.lineage-data.v66"
LINEAGE_TIMER_LEASE_KEY = "lineage_timer_lease"
DEFINITION_COLUMN_FIELDS = frozenset({
    "schema",
    "schema_version",
    "lineage_id",
    "lineage_membership",
    "project_id",
    "title",
    "description",
    "leader_resident_id",
    "revision",
    "layout_revision",
    "created_at",
    "updated_at",
    "graph_updated_at",
    "layout_updated_at",
    "created_by",
})

FORBIDDEN_FORK_IDENTITY_FIELDS = frozenset({
    "fork_id",
    "fork_type",
    "fork_status",
    "forks",
    "is_fork",
    "source_fork_id",
    "view",
})

LINEAGE_DATA_COLUMNS = {
    "instruction_executions": (
        "instruction_id", "instruction", "scope_kind", "scope_id", "caller", "entry",
        "request_key", "fingerprint", "status", "created_at", "updated_at",
        "references_json", "error_json", "recovery_key",
    ),
    "instruction_retry_guards": ("request_digest", "expired_at"),
    "effect_recovery_cleanup": ("lineage_id", "activation_key", "instructions_json", "instructions_identity", "created_at"),
    "resident_workspace_transfers": ("resident_id", "operation_id", "source_lineage_id", "target_lineage_id", "instruction_id"),
    "lineage_meta": ("key", "value"),
    "lineage_snapshot_versions": ("lineage_id", "domain", "bucket", "version"),
    **program_work_storage.COLUMNS,
    **wire_delivery_storage.COLUMNS,
    **domain_work_storage.COLUMNS,
    **relation_work_storage.COLUMNS,
    **lineage_metadata_storage.COLUMNS,
    **graph_storage.COLUMNS,
    **definition_collections.COLUMNS,
    **application_targets.COLUMNS,
    "portal_human_notifications": ("singleton", "notifications_json"),
    "lineage_layout_positions": ("lineage_id", "object_id", "x", "y"),
    **{table: ("resident_id", *[column for column in resident_storage.columns(fields) if column != "resident_id"])
       for table, fields in resident_storage.DOMAIN_TABLES.items()},
    "workspace_move_scopes": ("operation_id", "workspace_ids", "relations"),
    "resident_workspace_bindings": ("resident_id", "workspace_id", "purpose"),
    relay_storage.TABLE: relay_storage.FIELDS,
    **family_storage.COLUMNS,
    **duty_storage.COLUMNS,
    **trigger_path_storage.COLUMNS,
    "resident_execution_work": resident_execution_storage.COLUMNS,
    "resident_execution_release_work": ("execution_id","resident_id","actor"),
    "resident_delivery_work": resident_delivery_storage.COLUMNS,
    "resident_mailbox": (
        "resident_id", "message_id", "place", "position", "group_id",
        "author_id", "accepted_at", "updated_at", "message_json", "item_json",
    ),
    "resident_resource_projection_outbox": (
        "resident_id", "revision", "payload_json", "enqueued_at",
        "attempt_count", "available_at", "lease_token", "lease_until",
        "last_error",
    ),
    "resident_lifecycle_operations": (
        "operation_id", "resident_id", "payload_json", "available_at",
        "last_error",
    ),
    "conversation_states": (
        "resident_id", "cursor", "state_json", "activity_json", "runtime_settings_json",
    ),
    "conversation_input_states": (
        "resident_id", "message_id", "state", "error_json", "updated_at", "group_id", "group_position",
    ),
    "conversation_events": (
        "resident_id", "cursor", "event_type", "subject_id",
        "occurred_at", "payload_json",
    ),
    "conversation_event_delivery": ("sequence", "resident_id", "cursor"),
}
from . import blackboard_storage, user_pending_question_storage

POSTGRES_LINEAGE_DATA_COLUMNS = {
    "collaboration_projection_work": ("resource_id", "lease_token", "available_at"),
    "family_membership_versions": ("family_id", "resident_id", "revision"),
    **LINEAGE_DATA_COLUMNS,
    **user_pending_question_storage.TABLE_COLUMNS,
    **blackboard_storage.TABLE_COLUMNS,
    "input_scopes": (
        "resident_id", "message_id", "actor", "descriptor",
    ),
    "resident_prepared_inputs": ("message_id", "resident_id", "issuer", "intent_json", "intent_identity", "approval_json", "status",
                                 "created_at", "settled_at"),
}

def create_lineage_data_schema(connection: Any) -> None:
    lineage_metadata_storage.create_schema(connection)
    graph_storage.create_schema(connection)
    duty_storage.create_schema(connection)
    definition_collections.create_schema(connection)
    connection.executescript('\n        CREATE TABLE lineage_meta (\n            key TEXT PRIMARY KEY,\n            value TEXT NOT NULL\n        );\n\n        CREATE TABLE lineage_layout_positions (\n            lineage_id TEXT NOT NULL REFERENCES lineages(lineage_id),\n            object_id TEXT NOT NULL, x DOUBLE PRECISION NOT NULL, y DOUBLE PRECISION NOT NULL,\n            PRIMARY KEY(lineage_id,object_id)\n        );\n\n        ')
    program_work_storage.create_schema(connection)
    wire_delivery_storage.create_schema(connection)
    domain_work_storage.create_schema(connection)
    relation_work_storage.create_schema(connection)
    resident_storage.create_schema(connection)
    relay_storage.install(connection)
    application_targets.create_schema(connection)
    # Human notifications that belong to no Lineage (lineage_human_notifications.py).
    connection.execute(
        "CREATE TABLE portal_human_notifications (singleton INTEGER PRIMARY KEY CHECK(singleton=1), "
        "notifications_json JSONB NOT NULL)"
    )
    resident_execution_storage.create_schema(connection)
    resident_delivery_storage.create_schema(connection)
    connection.executescript(
        """
        CREATE TABLE resident_resource_projection_outbox (
            resident_id TEXT PRIMARY KEY,
            revision BIGINT NOT NULL,
            payload_json JSONB NOT NULL,
            enqueued_at TIMESTAMPTZ,
            attempt_count BIGINT NOT NULL DEFAULT 0,
            available_at TIMESTAMPTZ NOT NULL DEFAULT 'epoch',
            lease_token TEXT NOT NULL DEFAULT '',
            lease_until TIMESTAMPTZ,
            last_error TEXT NOT NULL DEFAULT ''
        );
        CREATE INDEX resident_resource_projection_outbox_available_idx
            ON resident_resource_projection_outbox(
                available_at, lease_until, resident_id
            );

        CREATE TABLE conversation_states (
            resident_id TEXT PRIMARY KEY,
            cursor BIGINT NOT NULL DEFAULT 0,
            state_json JSONB NOT NULL DEFAULT '{}',
            activity_json JSONB NOT NULL DEFAULT '[]',
            runtime_settings_json JSONB,
            FOREIGN KEY (resident_id) REFERENCES residents(resident_id)
                ON DELETE CASCADE
        );

        CREATE TABLE conversation_input_states (
            resident_id TEXT NOT NULL,
            message_id TEXT NOT NULL,
            state TEXT NOT NULL CHECK (
                state IN ('queued','running','completed','failed','cancelled')
            ),
            error_json JSONB NOT NULL DEFAULT '{}',
            updated_at TIMESTAMPTZ NOT NULL,
            group_id TEXT, group_position INTEGER,
            PRIMARY KEY (resident_id, message_id),
            FOREIGN KEY (resident_id) REFERENCES conversation_states(resident_id)
                ON DELETE CASCADE
        );
        CREATE INDEX conversation_input_states_group_idx ON conversation_input_states(resident_id,group_id,group_position) WHERE group_id IS NOT NULL;
        CREATE INDEX conversation_input_states_state_idx
            ON conversation_input_states(resident_id, state, updated_at);

        CREATE TABLE conversation_events (
            routing_obsolete BOOLEAN NOT NULL DEFAULT FALSE,
            resident_id TEXT NOT NULL,
            cursor BIGINT NOT NULL,
            event_type TEXT NOT NULL,
            subject_id TEXT NOT NULL,
            occurred_at TIMESTAMPTZ NOT NULL,
            payload_json JSONB COMPRESSION lz4 NOT NULL,
            PRIMARY KEY (resident_id, cursor),
            FOREIGN KEY (resident_id) REFERENCES conversation_states(resident_id)
                ON DELETE CASCADE
        );
        ALTER TABLE conversation_events ALTER COLUMN subject_id SET (n_distinct = -0.32);
        CREATE INDEX conversation_events_type_idx
            ON conversation_events(resident_id, event_type, subject_id, cursor);
        """
    )
    from .resident import conversation_settings
    conversation_settings.install(connection)
    _create_resident_lifecycle_schema(connection)
    from .resident.workspace_storage import create_workspace_deletion_binding
    create_workspace_deletion_binding(connection)
    trigger_path_storage.create_schema(connection)
    for statement in MAILBOX_DDL:
        connection.execute(statement)
    create_instruction_operation_schema(connection)
    create_runtime_read_models(connection)
    connection.execute(
        "CREATE TABLE input_scopes ("
        "resident_id TEXT NOT NULL, message_id TEXT NOT NULL, "
        "actor TEXT NOT NULL, descriptor JSONB NOT NULL, "
        "PRIMARY KEY(resident_id,message_id), "
        "FOREIGN KEY (resident_id) REFERENCES residents(resident_id) ON DELETE CASCADE)"
    )
    connection.execute(
        "INSERT INTO lineage_meta(key, value) VALUES ('schema', %s)",
        (LINEAGE_DATA_SCHEMA,),
    )


# A Resident's Mailbox: every message it accepted that is not in its trace
# yet (decision_15f7df737ed5).  ``place`` says where it waits: ``queue`` (a
# top-level queue item, at ``position``), ``group`` (a member of the waiting
# group ``group_id``, at ``position`` in it), ``info`` (a held info, at
# ``position``) or ``pending`` (accepted, in no queue: a facade request the
# Router has not shown yet, a round that left the queue and is not delivered
# yet).  ``message_json`` is the message; ``item_json`` the queue item without
# its members (and without ``input_message`` when that is the message itself),
# or for an info when it was held.  A message leaves when it enters the trace,
# when it is withdrawn, or when its input ends.
MAILBOX_DDL = (
    """
    CREATE TABLE resident_mailbox (
        resident_id TEXT NOT NULL,
        message_id TEXT NOT NULL,
        place TEXT NOT NULL CHECK (place IN ('pending','queue','group','info')),
        position BIGINT NOT NULL DEFAULT 0,
        group_id TEXT NOT NULL DEFAULT '',
        author_id TEXT NOT NULL DEFAULT '',
        accepted_at TIMESTAMPTZ NOT NULL,
        updated_at TIMESTAMPTZ NOT NULL,
        message_json JSONB NOT NULL,
        item_json JSONB NOT NULL DEFAULT '{}',
        PRIMARY KEY (resident_id, message_id),
        FOREIGN KEY (resident_id) REFERENCES residents(resident_id)
            ON DELETE CASCADE
    )
    """,
    "CREATE INDEX resident_mailbox_place_idx ON resident_mailbox(resident_id, place, group_id, position)",
)


# A queue item's input_message equal to the message the Mailbox keeps is
# stored once, in message_json; the item says so.
STORED_INPUT_MESSAGE = lineage_data_mailbox.STORED_INPUT_MESSAGE


def _create_resident_lifecycle_schema(connection: Any) -> None:
    connection.execute("""
        CREATE TABLE IF NOT EXISTS resident_lifecycle_operations (
            operation_id TEXT PRIMARY KEY,
            resident_id TEXT NOT NULL UNIQUE,
            payload_json JSONB NOT NULL,
            available_at TIMESTAMPTZ NOT NULL DEFAULT 'epoch',
            last_error TEXT NOT NULL DEFAULT ''
        )
    """)
    # The coordinator polls this predicate every second. PostgreSQL maintains
    # the readiness key even for older writers that only update the JSON.
    connection.execute("""
        CREATE INDEX IF NOT EXISTS resident_lifecycle_ready_idx ON resident_lifecycle_operations
            ((COALESCE(payload_json ->> 'status', '') <> 'failed'), available_at, operation_id)
    """)


def create_effect_cleanup_schema(connection: Any) -> None:
    """Recovery acknowledgements outlive the graph that scheduled them."""
    connection.execute("CREATE TABLE IF NOT EXISTS effect_recovery_cleanup ("
                       "lineage_id TEXT NOT NULL, activation_key TEXT NOT NULL, "
                       "instructions_json JSONB NOT NULL, instructions_identity TEXT NOT NULL, created_at TIMESTAMPTZ NOT NULL, "
                       "PRIMARY KEY(lineage_id,activation_key))")
    connection.execute("CREATE INDEX IF NOT EXISTS effect_recovery_cleanup_created_idx "
                       "ON effect_recovery_cleanup(created_at,lineage_id,activation_key)")


def create_instruction_operation_schema(connection: Any) -> None:
    """Instruction recovery, Effect cleanup and Workspace transfer ownership."""

    create_effect_cleanup_schema(connection)

    connection.execute("""
        CREATE TABLE resident_workspace_transfers (
            resident_id TEXT PRIMARY KEY,
            operation_id TEXT NOT NULL UNIQUE,
            source_lineage_id TEXT NOT NULL,
            target_lineage_id TEXT NOT NULL,
            instruction_id TEXT NOT NULL
        )
    """)


def install_input_binding_fence(connection, schema):
    """Mirror admission, retry and terminal state into Execution's transactional binding port."""
    from management_common.terminal_status import TERMINAL_STATUS_SQL
    from .execution_client import install_input_binding_port

    port = install_input_binding_port(connection)
    inputs = f'"{schema}".conversation_input_states'
    connection.execute(f'''CREATE OR REPLACE FUNCTION "{schema}".update_input_binding()
        RETURNS trigger LANGUAGE plpgsql AS $body$
        BEGIN
            IF TG_OP='DELETE' THEN
                PERFORM {port}.end_input_binding(OLD.resident_id, OLD.message_id);
            ELSIF NEW.state IN {TERMINAL_STATUS_SQL} THEN
                PERFORM {port}.end_input_binding(NEW.resident_id, NEW.message_id);
            ELSE
                PERFORM {port}.open_input_binding(NEW.resident_id, NEW.message_id);
            END IF;
            RETURN NULL;
        END $body$''')
    trigger = "conversation_input_binding"
    if connection.execute(
        "SELECT 1 FROM pg_trigger WHERE tgrelid=%s::regclass AND tgname=%s", (inputs, trigger),
    ).fetchone():
        return
    # Installing the trigger locks out input writers until the existing grants are seeded.
    connection.execute(f"CREATE TRIGGER {trigger} AFTER INSERT OR UPDATE OF state OR DELETE ON {inputs} "
                       f'FOR EACH ROW EXECUTE FUNCTION "{schema}".update_input_binding()')
    connection.execute(f"""DO $seed$ BEGIN
        PERFORM {port}.open_input_binding(resident_id, message_id) FROM {inputs}
        WHERE state NOT IN {TERMINAL_STATUS_SQL};
    END $seed$""")


def install_resident_deletion_view(connection: Any) -> None:
    # A subquery keeps the view read-only while allowing index lookups
    # and FOR SHARE NOWAIT to reach the selected owner row.
    connection.execute("""
        CREATE OR REPLACE VIEW resident_deletion_facts WITH (security_invoker = true) AS
        SELECT subject_id, row_version, raw FROM (
            SELECT r.resident_id AS subject_id, r.xmin::text AS row_version, to_jsonb(r)::text AS raw
            FROM residents r
        ) AS owner_facts
    """)


class LineageDataStore:
    """Single persistence authority for SocietyService domain data.

    One database and one part per kind of data it keeps. The methods below
    are the parts' operations; schema initialization, the timer lease and
    health read the store's own metadata.
    """

    effect_work = domain_work_storage.repository("effect_work")
    lineage_drafts = domain_work_storage.repository("lineage_drafts")
    lineage_move_operations = domain_work_storage.repository("lineage_move_operations")
    resident_creation_operations = domain_work_storage.repository("resident_creation_operations")
    resident_mailbox_progress = domain_work_storage.repository("resident_mailbox_progress")
    lineage_shared_state = domain_work_storage.repository("lineage_shared_state")
    lineage_human_notifications = domain_work_storage.repository("lineage_human_notifications")
    lineage_deletion_operations = domain_work_storage.repository("lineage_deletion_operations")
    lineage_resource_projection = domain_work_storage.repository("lineage_resource_projection")

    def __init__(self, database: Any | None = None) -> None:
        self.database = database if database is not None else portal_database(schema="society")
        self.family_relays = relay_storage.RelayRepository(self.database)
        self.database_identity = self.database.identity
        self.project_graphs = lineage_data_project_graphs.ProjectGraphs(self.database)
        self.runtimes = lineage_data_runtime.LineageRuntimes(self.database)
        self.definitions = lineage_data_definitions.LineageDefinitions(
            self.database, project_graphs=self.project_graphs, deletions=self.lineage_deletion_operations,
        )
        self.notifications = lineage_data_notifications.HumanNotificationRecords(self.database)
        self.effect_cleanup = lineage_data_effect_cleanup.EffectCleanupQueue(self.database)
        self.projection_outbox = lineage_data_projection_outbox.ResidentProjectionOutbox(self.database)
        self.residents = lineage_data_residents.ResidentRecords(
            self.database, project_graphs=self.project_graphs, outbox=self.projection_outbox,
        )
        self.executions = lineage_data_executions.ResidentExecutions(self.database)
        self.mailboxes = lineage_data_mailbox.ResidentMailboxes(self.database)

    def install(self) -> None:
        from management_portal.hatg.receipt_schema import create_schema as install_receipts

        with self.database.install_schema() as connection:
            self._initialize(connection)
            from . import terminal_outbox
            terminal_outbox.install(connection)
            from . import followup_tasks
            followup_tasks.install(connection)
            install_receipts(connection)
            lineage_release_snapshot.install(connection, self.database.schema)
            from .lineage import snapshot_cache
            snapshot_cache.install(connection, self.database.schema)
            install_resident_deletion_view(connection)
            install_input_binding_fence(connection, self.database.schema)

    def transaction(self, operation: Callable[[], Any]) -> Any:
        return self.database.write(lambda _connection: operation())

    def membership_transaction(self, operation: Callable[[], Any]) -> Any:
        return self.project_graphs.membership_transaction(operation)

    @staticmethod
    def _initialize(connection: Any) -> None:
        connection.execute(
            "SELECT pg_advisory_xact_lock("
            "hashtextextended(current_schema() || ':schema-init', 0))"
        )
        has_any_table = connection.execute(
            "SELECT 1 AS present FROM information_schema.tables "
            "WHERE table_schema=current_schema() LIMIT 1"
        ).fetchone() is not None
        if not has_any_table:
            create_lineage_data_schema(connection)
        elif connection.execute(
            "SELECT 1 FROM information_schema.columns WHERE table_schema=current_schema() "
            "AND table_name='conversation_events' AND column_name='routing_obsolete'"
        ).fetchone() is None:
            connection.execute(
                "ALTER TABLE IF EXISTS conversation_events ADD COLUMN routing_obsolete BOOLEAN NOT NULL DEFAULT FALSE"
            )
        if has_any_table:
            relay_storage.install(connection)
        chat_storage.migrate_mute_columns(connection)
        family_storage.install_membership_versions(connection)
        family_storage.install_projection_queue(connection)
        workspace_dependencies.install_workspace_binding_fence(connection)
        workspace_dependencies.install_workspace_move_fence(connection)
        if connection.execute("SELECT to_regclass('conversation_question_closures')").fetchone()[0] is None:
            connection.execute("""CREATE TABLE conversation_question_closures (
                resident_id TEXT NOT NULL REFERENCES residents(resident_id) ON DELETE CASCADE,
                answer_message_id TEXT NOT NULL, closed_by TEXT NOT NULL, closed_at TIMESTAMPTZ NOT NULL,
                PRIMARY KEY (resident_id, answer_message_id))""")
            # Move only synthetic answer-slot markers. Actual cancelled inputs keep their history.
            connection.execute("""WITH markers AS (
                DELETE FROM conversation_input_states WHERE state='cancelled'
                AND error_json->>'code'='question_set_closed'
                RETURNING resident_id,message_id,error_json,updated_at)
                INSERT INTO conversation_question_closures
                SELECT resident_id,message_id,COALESCE(error_json->>'closed_by',''),updated_at FROM markers""")
        user_pending_question_storage.create_schema(connection)
        # Blackboards joined the store after installation; their tables are created when absent.
        from .family import maintenance_store
        maintenance_store.install(connection)
        blackboard_storage.ensure_schema(connection)
        graph_storage.install_decision_nodes(connection)
        resident_prepared_input_storage.ensure_schema(connection)
        # Existing data is used by its owners. A metadata tag or an unrelated
        # table/column difference must not disable every Resident. Operations
        # requiring absent structures report their actual database error.

    # Read inside their own transaction by lineage_state and resident_record_domain.
    @staticmethod
    def _lineage_definition_from_connection(connection: Any, lineage_id: str) -> dict[str, Any]:
        return lineage_data_definitions.definition_from_connection(connection, lineage_id)

    # Held by resident_conversation_stream while it admits a message.
    @staticmethod
    def _lock_active_resident(connection: Any, resident_id: str) -> None:
        lineage_data_mailbox.lock_active_resident(connection, resident_id)

    def lineage_listing_records(self) -> list[dict[str, Any]]:
        return self.definitions.lineage_listing_records()

    def lineage_listing_graph_summaries(self, lineage_ids: Iterable[str]) -> dict[str, dict[str, Any]]:
        return self.definitions.lineage_listing_graph_summaries(lineage_ids)

    def all_lineages(self) -> list[dict[str, Any]]:
        return self.definitions.all_lineages()

    def lineage_definition(self, lineage_id: str) -> dict[str, Any]:
        return self.definitions.lineage_definition(lineage_id)

    def lock_lineage_definition(self, lineage_id: str) -> dict[str, Any] | None:
        return self.definitions.lock_lineage_definition(lineage_id)

    def lineage_id_for_object(self, object_id: str) -> str:
        return self.definitions.lineage_id_for_object(object_id)

    def lineage_revision(self, lineage_id: str) -> int:
        return self.definitions.lineage_revision(lineage_id)

    def lineage_access_records(self, lineage_ids: Iterable[str] | None = None) -> list[dict[str, Any]]:
        return self.definitions.lineage_access_records(lineage_ids)

    def program_resident_observers(self, resident_id: str, event_type: str) -> dict[str, list[str]]:
        return self.definitions.program_resident_observers(resident_id, event_type)

    def upsert_layout_positions(self, lineage_id: str, positions: Iterable[Mapping[str, Any]], *, updated_at: str) -> dict[str, Any]:
        return self.definitions.upsert_layout_positions(lineage_id, positions, updated_at=updated_at)

    def put_lineage_definition(self, lineage_id: str, value: MutableMapping[str, Any], initial_runtime: Mapping[str, Any]) -> None:
        return self.definitions.put_lineage_definition(lineage_id, value, initial_runtime)

    def remove_lineage(self, lineage_id: str, *, deleted_by: str) -> None:
        return self.definitions.remove_lineage(lineage_id, deleted_by=deleted_by)

    def lineage_ids_for_resident(self, resident_id: str) -> list[str]:
        return self.definitions.lineage_ids_for_resident(resident_id)

    def held_duties(self, holder_id: str) -> list[dict[str, Any]]:
        return self.definitions.held_duties(holder_id)

    def lineage_snapshot(self, lineage_id: str) -> tuple[dict[str, Any], dict[str, Any]]:
        return self.definitions.lineage_snapshot(lineage_id)

    def put_lineage_runtime(self, lineage_id: str, value: Mapping[str, Any]) -> None:
        return self.runtimes.put_lineage_runtime(lineage_id, value)

    def put_lineage_runtime_changes(self, lineage_id: str, base: Mapping[str, Any], candidate: Mapping[str, Any]) -> dict[str, Any]:
        return self.runtimes.put_lineage_runtime_changes(lineage_id, base, candidate)

    def put_lineage_runtime_cas(self, lineage_id, expected, candidate):
        return self.runtimes.put_lineage_runtime_cas(lineage_id, expected, candidate)

    def human_notification_records(self, lineage_ids: Iterable[str] | None = None) -> list[dict[str, Any]]:
        return self.notifications.human_notification_records(lineage_ids)

    def portal_human_notifications(self) -> AbstractContextManager[dict[str, Any]]:
        return self.notifications.portal_human_notifications()

    def enqueue_effect_cleanup(self, lineage_id: str, activation_key: str, instructions: dict[str, list[str]]) -> None:
        return self.effect_cleanup.enqueue_effect_cleanup(lineage_id, activation_key, instructions)

    def effect_cleanup_task(self, lineage_id: str, activation_key: str) -> dict[str, Any] | None:
        return self.effect_cleanup.effect_cleanup_task(lineage_id, activation_key)

    def effect_cleanup_tasks(self, *, lineage_id: str | None = None, limit: int = 100, after_key: tuple[str, str, str] | None = None) -> list[dict[str, Any]]:
        return self.effect_cleanup.effect_cleanup_tasks(lineage_id=lineage_id, limit=limit, after_key=after_key)

    def complete_effect_cleanup(self, lineage_id: str, activation_key: str, *, expected_instructions: dict[str, list[str]]) -> bool:
        return self.effect_cleanup.complete_effect_cleanup(lineage_id, activation_key, expected_instructions=expected_instructions)

    def all_residents(self) -> list[dict[str, Any]]:
        return self.residents.all_residents()

    def resident_record(self, resident_id: str, *, include_deleted: bool = False) -> dict[str, Any]:
        return self.residents.resident_record(resident_id, include_deleted=include_deleted)

    def resident_usage_memberships(self, resident_ids: Iterable[str]) -> list[dict[str, str]]:
        return self.residents.resident_usage_memberships(resident_ids)

    def resident_identity_records(self, resident_ids: Iterable[str]) -> list[dict[str, Any]]:
        return self.residents.resident_identity_records(resident_ids)

    def resident_work_ids(self) -> list[str]:
        return self.residents.resident_work_ids()

    def residents_by_id(self, resident_ids: Iterable[str]) -> list[dict[str, Any]]:
        return self.residents.residents_by_id(resident_ids)

    def live_resident_ids(self, resident_ids: Iterable[str]) -> set[str]:
        return self.residents.live_resident_ids(resident_ids)

    def residents_for_lineage(self, lineage_id: str) -> list[dict[str, Any]]:
        return self.residents.residents_for_lineage(lineage_id)

    def put_resident_record(self, resident_id: str, value: Mapping[str, Any], *, commit_configuration: bool = False, commit_intake: bool = False) -> str:
        return self.residents.put_resident_record(resident_id, value, commit_configuration=commit_configuration, commit_intake=commit_intake)

    def read_resident_execution_settings(self, resident_id: str) -> dict[str, Any] | None:
        return self.residents.read_resident_execution_settings(resident_id)

    def write_resident_reporting(self, resident_id: str, reporting: Mapping[str, Any]) -> None:
        self.residents.write_resident_reporting(resident_id, reporting)

    def write_resident_execution_settings(self, resident_id: str, settings: Mapping[str, Any]) -> dict[str, Any]:
        return self.residents.write_resident_execution_settings(resident_id, settings)

    def remove_residents(self, tombstones: Iterable[Mapping[str, Any]]) -> list[str]:
        return self.residents.remove_residents(tombstones)

    def resident_deletion(self, resident_id: str) -> dict[str, Any] | None:
        return self.residents.resident_deletion(resident_id)

    def enqueue_resident_resource_projection(self, resident_id: str, value: Mapping[str, Any]) -> int:
        return self.projection_outbox.enqueue_resident_resource_projection(resident_id, value)

    def claim_resident_resource_projections(self, *, limit: int = 50, lease_seconds: float = 90.0, resident_id: str = "") -> list[dict[str, Any]]:
        return self.projection_outbox.claim_resident_resource_projections(limit=limit, lease_seconds=lease_seconds, resident_id=resident_id)

    def resident_resource_projection_pending(self, resident_id: str) -> bool:
        return self.projection_outbox.resident_resource_projection_pending(resident_id)

    def ensure_resident_registration_projection(self, resident_id: str) -> None:
        return self.projection_outbox.ensure_resident_registration_projection(resident_id)

    def complete_resident_resource_projections(self, claims: Iterable[Mapping[str, Any]]) -> dict[str, Any]:
        return self.projection_outbox.complete_resident_resource_projections(claims)

    def fail_resident_resource_projections(self, claims: Iterable[Mapping[str, Any]], error: object) -> int:
        return self.projection_outbox.fail_resident_resource_projections(claims, error)

    def resident_resource_projection_health(self) -> dict[str, Any]:
        return self.projection_outbox.resident_resource_projection_health()

    def resident_execution_records(self, resident_ids):
        return self.executions.resident_execution_records(resident_ids)

    def resident_execution_record_with_revision(self, resident_id):
        return self.executions.resident_execution_record_with_revision(resident_id)

    def resident_execution_control(self, resident_id):
        return self.executions.resident_execution_control(resident_id)

    def resident_execution_revision(self, resident_id):
        return self.executions.resident_execution_revision(resident_id)

    def request_resident_execution_stop(self, resident_id, execution_id, message_id, actor, now):
        return self.executions.request_resident_execution_stop(resident_id, execution_id, message_id, actor, now)

    def advance_resident_execution_cursor(self, resident_id, execution_id, cursor):
        return self.executions.advance_resident_execution_cursor(resident_id, execution_id, cursor)

    def put_resident_execution_record(self, resident_id, value, *, return_state=False, delivery_message_id=""):
        return self.executions.put_resident_execution_record(resident_id, value, return_state=return_state, delivery_message_id=delivery_message_id)

    def terminal_input_receipts(self, inputs: Iterable[tuple[str, str]]) -> dict[tuple[str, str], dict[str, Any]]:
        return self.executions.terminal_input_receipts(inputs)

    def acknowledge_resident_execution(self, resident_id, execution_id):
        return self.executions.acknowledge_resident_execution(resident_id, execution_id)

    def delete_resident_execution_record(self, resident_id):
        return self.executions.delete_resident_execution_record(resident_id)

    def resident_execution_record(self, resident_id: str) -> dict[str, Any]:
        return self.resident_execution_record_with_revision(resident_id)["state"]

    def mailbox_accept(self, resident_id: str, message: Mapping[str, Any], *, group_id: str = "", position: int = 0) -> tuple[dict[str, Any], bool]:
        return self.mailboxes.mailbox_accept(resident_id, message, group_id=group_id, position=position)

    def mailbox_entries(self, resident_ids: Iterable[str], *, message_ids: Iterable[str] | None = None, places: Iterable[str] | None = None, author: str = "") -> list[dict[str, Any]]:
        return self.mailboxes.mailbox_entries(resident_ids, message_ids=message_ids, places=places, author=author)

    def mailbox_entries_by_author(self, author: str) -> list[dict[str, Any]]:
        return self.mailboxes.mailbox_entries_by_author(author)

    def mailbox_holds(self, requests: Iterable[tuple[str, str]]) -> dict[tuple[str, str], bool]:
        return self.mailboxes.mailbox_holds(requests)

    def mailbox_actor_activity(self, author: str, *, excluded_business_ref: str = "") -> dict[str, str]:
        return self.mailboxes.mailbox_actor_activity(author, excluded_business_ref=excluded_business_ref)

    def mailbox_forget(self, resident_id: str, message_ids: Iterable[str], *, places: Iterable[str] = ("pending", "info"), connection: Any | None = None) -> list[str]:
        return self.mailboxes.mailbox_forget(resident_id, message_ids, places=places, connection=connection)

    def mailbox_hold_info(self, resident_id: str, message: Mapping[str, Any], *, held_at: str, limit: int, first: bool = False, item: Mapping[str, Any] | None = None) -> bool:
        return self.mailboxes.mailbox_hold_info(resident_id, message, held_at=held_at, limit=limit, first=first, item=item)

    def mailbox_entry(self, resident_id: str, message_id: str) -> dict[str, Any] | None:
        rows = self.mailbox_entries([resident_id], message_ids=[message_id])
        return rows[0] if rows else None

    def hold_lineage_timer_lease(self, holder: str, ttl_seconds: float) -> bool:
        """Acquire or renew the lease to run Lineage timers; True while ``holder`` owns it.

        Dev and Release share Lineage data, so one coordinator at a time wakes
        Lineages for due time sources.  A lease that is not renewed expires,
        and then another coordinator takes over.
        """

        clean_holder = str(holder or "").strip()
        if not clean_holder:
            return False
        now = time.time()

        def write(connection: Any) -> bool:
            row = connection.execute(
                "SELECT value FROM lineage_meta WHERE key=%s FOR UPDATE", (LINEAGE_TIMER_LEASE_KEY,),
            ).fetchone()
            try:
                current = json.loads(str(row["value"])) if row else {}
            except ValueError:
                current = {}
            owner = str(current.get("holder") or "")
            if owner and owner != clean_holder and float(current.get("expires_at") or 0) > now:
                return False
            connection.execute(
                "INSERT INTO lineage_meta(key, value) VALUES (%s, %s) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (LINEAGE_TIMER_LEASE_KEY, json.dumps({"holder": clean_holder, "expires_at": now + float(ttl_seconds)})),
            )
            return True

        return bool(self.database.write(write))

    def health(self) -> dict[str, Any]:
        with self.database.read() as connection:
            exists = connection.execute(
                "SELECT to_regclass(current_schema() || '.lineage_meta') AS table_name"
            ).fetchone()["table_name"]
            schema = connection.execute(
                "SELECT value FROM lineage_meta WHERE key='schema'"
            ).fetchone() if exists else None
        return {
            "schema": str(schema["value"] if schema else ""),
            "database": self.database.display_name,
        }


_STORE: LineageDataStore | None = None
_STORE_LOCK = threading.Lock()


def get_lineage_data_store() -> LineageDataStore:
    global _STORE
    identity = portal_database(schema="society").identity
    with _STORE_LOCK:
        if _STORE is None or _STORE.database_identity != identity:
            _STORE = LineageDataStore()
        return _STORE


def reset_lineage_data_store_for_tests() -> None:
    global _STORE
    with _STORE_LOCK:
        _STORE = None
