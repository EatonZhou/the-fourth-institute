"""Execution-owned durable state, catalog invalidation and Resident retirement."""
from management_common.tasks.kinds import TaskKind, cleanup_kind
from datetime import timedelta
from dataclasses import replace

from management_common.portal.database import _database_schema, portal_database
from management_common.state.registry import Notification, StateDeclaration, Stream, StreamSource, Table

from .agent_data.current_execution import COLUMNS

_CATALOG = (
    Notification("execution_accounts.registrations", "account_catalog", "account_id",
                 ("provider", "kind", "route_id", "config", "max_concurrency", "enabled", "version")),
    Notification("model_apis.apis", "account_catalog", "api_id", ("position", "version")),
    Notification("model_apis.routes", "account_catalog", "api_id", ("backend", "route_id")),
)


def cleanup_residents(objects, cause):
    ids = [item["resource_id"] for item in objects]
    if not ids:
        return
    bindings = [f"resident:{identity}" for identity in ids]
    agent = _database_schema("agent")
    with portal_database(schema="execution_runtime").transaction() as c:
        c.execute("DELETE FROM execution_actor_dispatch_state WHERE actor=ANY(%s)", (ids,))
        c.execute(f'DELETE FROM "{agent}".provider_bindings WHERE binding_id=ANY(%s) OR '
                  "(split_part(binding_id,':',1)='input' AND split_part(binding_id,':',2)=ANY(%s))",
                  (bindings, ids))


def _tables(schema, names, purpose, export):
    return tuple(Table(f"{schema}.{name}", purpose, export) for name in names.split())


CATALOG_STATE = StateDeclaration(
    owner="execution",
    tables=(
        Table("agent.agents", "history", "keep", tuple("current_" + name for name, _ in COLUMNS)),
        Table("agent.executions", "history", "keep", ("subscription_native_link", "provider_session_ref")),
        *_tables("agent", "agent_artifacts agent_operations chat_actor_activity chat_message_positions "
                 "chat_transform_sources compaction_items compaction_parts execution_inputs operation_positions "
                 "payloads segment_relations segments sequence_members sequence_prefixes sequences",
                 "history", "keep"),
        *_tables("agent", "provider_bindings provider_sessions tool_prompt_receipts", "runtime", "clear"),
        *_tables("execution_account_observations", "observations read_state", "history", "clear"),
        Table("execution_account_usage.daily_usage", "history", "clear"),
        Table("execution_accounts.login_states", "runtime", "clear"),
        *_tables("execution_runtime", "capacity_settings service_settings", "business", "clear"),
        *_tables("execution_runtime", "capacity_dispatch_state execution_actor_dispatch_state execution_input_controls "
                 "execution_workers executions harness_auto_policy_state", "runtime", "clear"),
        *_tables("execution_runtime", "execution_account_usage_hourly execution_token_usage_events", "history", "clear"),
        *_tables("model_apis", "apis routes relay_resources", "business", "omit"),
        Table("execution_accounts.registrations", "business", "omit"),
    ),
    notifications=(*_CATALOG,
                   Notification("execution_accounts.login_states", "account_status", "account_id", ("state",)),
                   Notification("execution_account_observations.read_state", "account_quota", "account_id", ("profile",)),
                   Notification("execution_runtime.capacity_settings", "account_quota", "capacity_key",
                                ("limit_value", "quota", "quota_threshold", "quota_credits",
                                 "dispatch_interval_min_seconds", "dispatch_interval_max_seconds")),
                   Notification("execution_runtime.executions", "account_status", "execution_id", ("status", "request_json"))),
    tasks={
        "execution.after_login": TaskKind("ExecutionService", timedelta(hours=1)),
        "execution.failed_session_binding": TaskKind("ExecutionService", timedelta(hours=1)),
        cleanup_kind("ExecutionService", directory=True): TaskKind("ExecutionService", timedelta(hours=168)),
        cleanup_kind("ExecutionService"): TaskKind("ExecutionService", timedelta(hours=168)),
    },
)


# These sources become available after the Agent owner installs its tables.
AGENT_CACHE = StateDeclaration(
    owner=CATALOG_STATE.owner,
    notifications=(
        Notification("agent.agents", "observation", "agent_id", ("current_version", "current_execution_id")),
        Notification("agent.chat_message_positions", "chat_position", "message_id",
                     ("sequence_key", "source_key", "source_kind", "ordinal", "author_agent",
                      "context_request", "display_request")),
        Notification("agent.segments", "chat_display", "segment_id", ("chat_display",)),
        Notification("agent.agent_artifacts", "chat_display", "operation_id", ("chat_display",)),
        Notification("agent.execution_inputs", "chat_input", "message_id", ("execution_id", "role")),
        Notification("agent.executions", "chat_execution", "execution_id",
                     ("agent_id", "status", "final_message_id", "usage_json", "created_at",
                      "provider", "provider_session_ref", "execution_completion", "execution_continuation")),
        Notification("agent.provider_sessions", "chat_route", "provider_session_ref", ("backend_route_id",)),
        Notification("agent.agents", "trace", "agent_id", ("trace_sequence_key",)),
        Notification("agent.sequences", "sequence", "sequence_id",
                     ("chat_revision", "projected_chat_revision"), "chat_revision"),
    ),
)

SUBAGENT_STEPS = StreamSource(
    "subagent-steps", "agent.sequences", "changes_subagent_steps", "UPDATE",
    condition="OLD.updated_at IS DISTINCT FROM NEW.updated_at OR OLD.chat_revision IS DISTINCT FROM NEW.chat_revision",
    body="""PERFORM {record}('subagent-steps','',split_part(a.agent_id,'/',1),true)
            FROM {source}.agents a WHERE a.trace_sequence_key=NEW.sequence_key
            AND a.sequence_kind='subagent_trace' AND position('/' in a.agent_id)>0;""",
)

EXECUTION_STATE = replace(CATALOG_STATE,
                          streams=(Stream("subagent-steps", "site", "resident_id"),),
                          stream_sources=(SUBAGENT_STEPS,),
                          notifications=(*CATALOG_STATE.notifications, *AGENT_CACHE.notifications))
