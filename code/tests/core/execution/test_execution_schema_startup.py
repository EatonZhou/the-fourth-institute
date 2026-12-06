"""Existing execution storage is usable without global schema admission.

All mutations below are confined to the test's isolated PostgreSQL namespace.


:module: execution.service
"""
import uuid
from types import SimpleNamespace

import pytest
from psycopg.errors import UndefinedColumn, UndefinedTable

from management_portal.execution.agent_data.data_store import AgentDataStore
from tests.support.database_test_support import connect


from management_common.portal.database import portal_database
from management_common.runtime_configuration import configuration
from tests.support.runtime_configuration_support import configure_runtime
from tests.support.runtime_owner_support import drop_test_database_schemas
from management_portal.execution.accounts.accounts import ExecutionAccounts
from management_portal.execution.agent_data.data_tables import initialize_agent_data
from management_portal.execution.scheduler.schema import initialize_execution_store
from management_portal.execution.service_settings import ExecutionSettings


def install(schema, installer):
    with portal_database(schema=schema).install_schema() as connection:
        installer(connection)


@pytest.fixture(autouse=True)
def isolated_storage_namespace():
    # Explicitly build the initial shape of each case in its own namespace.
    configure_runtime(database_namespace=f"{configuration().database_namespace[:24]}_{uuid.uuid4().hex[:12]}")
    try:
        yield
    finally:
        drop_test_database_schemas(configuration().database_url, configuration().database_namespace)


@pytest.mark.parametrize("change", [
    "ALTER TABLE agents ADD COLUMN future_optional TEXT",
    "DROP TABLE operation_positions CASCADE",
    "ALTER TABLE executions DROP COLUMN provider_turn_id",
])
def test_agent_existing_storage_does_not_gate_unrelated_operations(change):
    install("agent", initialize_agent_data)
    first = AgentDataStore()
    expected = first.ensure_agent("resident_schema_survivor")
    with connect(first) as connection:
        connection.execute(change)
    reopened = AgentDataStore()
    actual = reopened.ensure_agent("resident_schema_survivor")
    assert {key: actual[key] for key in expected} == expected
    assert reopened.ensure_agent("resident_schema_new")["agent_id"] == "resident_schema_new"
    # Initialization must not rewrite a metadata row, fill a missing column or
    # repair a table as a side effect of another feature's successful access.
    with connect(reopened) as connection:
        if change.startswith("DROP TABLE"):
            table = change.split()[2]
            assert connection.execute("SELECT to_regclass(%s)", (table,)).fetchone()[0] is None
        elif change.startswith("ALTER TABLE executions"):
            with pytest.raises(UndefinedColumn, match="provider_turn_id"):
                connection.execute("SELECT provider_turn_id FROM executions")


def test_agent_missing_core_table_fails_at_its_actual_operation():
    install("agent", initialize_agent_data)
    first = AgentDataStore()
    with connect(first) as connection:
        connection.execute("DROP TABLE agents CASCADE")
    reopened = AgentDataStore()
    with pytest.raises(UndefinedTable, match="agent_trace_ids"):
        reopened.ensure_agent("resident_needs_missing_table")


def test_agent_completely_empty_schema_is_created():
    install("agent", initialize_agent_data)
    store = AgentDataStore()
    assert store.ensure_agent("resident_new_database")["agent_id"] == "resident_new_database"
    with connect(store) as connection:
        assert connection.execute("SELECT to_regclass('execution_inputs')").fetchone()[0]










@pytest.mark.parametrize("change", [
    "ALTER TABLE executions ADD COLUMN future_optional TEXT",
    "DROP INDEX executions_schedule_idx",
    "DROP TABLE execution_input_controls",
    "ALTER TABLE executions DROP COLUMN usage_accounted_json",
])
def test_scheduler_existing_storage_opens_without_repair_or_metadata_gate(change):
    from management_portal.execution.scheduler.service import Scheduler

    install("execution_runtime", initialize_execution_store)
    first = Scheduler(accounts=ExecutionAccounts(()))
    with connect(first) as connection:
        connection.execute(change)
        before = connection.execute(
            "SELECT oid, tgname, tgenabled FROM pg_trigger "
            "WHERE tgrelid IN (SELECT oid FROM pg_class WHERE relnamespace=current_schema()::regnamespace) "
            "AND NOT tgisinternal ORDER BY tgname"
        ).fetchall()
    reopened = Scheduler(accounts=ExecutionAccounts(()))
    assert reopened.latest_runtime_root(["unknown-binding"]) == ""
    with connect(reopened) as connection:
        after = connection.execute(
            "SELECT oid, tgname, tgenabled FROM pg_trigger "
            "WHERE tgrelid IN (SELECT oid FROM pg_class WHERE relnamespace=current_schema()::regnamespace) "
            "AND NOT tgisinternal ORDER BY tgname"
        ).fetchall()
        assert after == before
        if change.startswith("DROP TABLE"):
            table = change.split()[2]
            assert connection.execute("SELECT to_regclass(%s)", (table,)).fetchone()[0] is None
        elif change.startswith("DROP INDEX"):
            assert connection.execute("SELECT to_regclass('executions_schedule_idx')").fetchone()[0] is None
        elif "DROP COLUMN" in change:
            with pytest.raises(UndefinedColumn, match="usage_accounted_json"):
                connection.execute("SELECT usage_accounted_json FROM executions")
    if change == "DROP TABLE execution_input_controls":
        with pytest.raises(UndefinedTable, match="execution_input_controls"):
            reopened.input_control("unknown-control")


def assert_scheduler_triggers(connection):
    rows = connection.execute(
        "SELECT c.relname,t.tgname,t.tgenabled FROM pg_trigger t JOIN pg_class c ON c.oid=t.tgrelid "
        "WHERE c.relnamespace=current_schema()::regnamespace AND NOT t.tgisinternal"
    )
    tables = {"executions", "execution_workers", "capacity_dispatch_state", "capacity_settings",
              "execution_input_controls"}
    assert {(r["relname"], r["tgname"], r["tgenabled"]) for r in rows} == {
        (name, name + "_scheduler_change", "O") for name in tables
    }


@pytest.mark.parametrize("change", [
    "DROP TRIGGER executions_scheduler_change ON executions",
    "ALTER TABLE executions DISABLE TRIGGER executions_scheduler_change",
])
def test_scheduler_does_not_install_or_reenable_existing_notifications(change):
    from management_portal.execution.scheduler.service import Scheduler

    install("execution_runtime", initialize_execution_store)
    first = Scheduler(accounts=ExecutionAccounts(()))
    with connect(first) as connection:
        # A fresh schema still has its normal notification triggers.
        assert_scheduler_triggers(connection)
        connection.execute(change)
    reopened = Scheduler(accounts=ExecutionAccounts(()))
    assert reopened.latest_runtime_root(["unknown-binding"]) == ""
    with connect(reopened) as connection:
        trigger = connection.execute("SELECT tgenabled FROM pg_trigger "
            "WHERE tgrelid='executions'::regclass AND tgname='executions_scheduler_change'").fetchone()
        assert trigger is None if change.startswith("DROP") else trigger[0] == "D"


def test_scheduler_first_install_after_execution_settings_preserves_settings():
    from management_portal.execution.scheduler.service import Scheduler

    install("execution_runtime", ExecutionSettings.install_tables)
    settings = ExecutionSettings()
    settings.update(False)
    before = settings.get()
    install("execution_runtime", initialize_execution_store)
    scheduler = Scheduler(accounts=ExecutionAccounts(()))
    assert scheduler.latest_runtime_root(["unknown-binding"]) == ""
    assert ExecutionSettings().get() == before
    with connect(scheduler) as connection:
        assert_scheduler_triggers(connection)


@pytest.mark.parametrize("state", ["core_missing", "capacity_only", "workers_only"])
def test_scheduler_missing_core_fails_only_on_actual_access(state):
    from management_portal.execution.scheduler.service import Scheduler

    if state == "core_missing":
        install("execution_runtime", initialize_execution_store)
        first = Scheduler(accounts=ExecutionAccounts(()))
        with connect(first) as connection:
            connection.execute("DROP TABLE executions CASCADE")
    else:
        with portal_database(schema="execution_runtime").install_schema() as connection:
            connection.execute(
                "CREATE TABLE capacity_settings (capacity_key TEXT PRIMARY KEY)" if state == "capacity_only"
                else "CREATE TABLE execution_workers (worker_id TEXT PRIMARY KEY)")
    reopened = Scheduler(accounts=ExecutionAccounts(()))
    with connect(reopened) as connection:
        assert connection.execute("SELECT to_regclass('executions')").fetchone()[0] is None
        if state != "core_missing":
            assert connection.execute(
                "SELECT count(*) FROM information_schema.tables WHERE table_schema=current_schema()"
            ).fetchone()[0] == 1
    with pytest.raises(UndefinedTable, match="executions"):
        reopened.latest_runtime_root(["unknown-binding"])
