"""Execution schema owner and startup failure contracts against PostgreSQL."""
from dataclasses import replace
from uuid import uuid4

import pytest
from psycopg.errors import UndefinedTable

from management_common.portal.database import portal_database
from management_common.runtime_configuration import configuration, using_configuration
from management_portal.execution.accounts import registrations as account_registrations; from management_portal.execution import service
from management_portal.execution.agent_data.data_store import AgentDataStore
from management_portal.execution.harness.evolution import HarnessEvolutionStore
from management_portal.execution.scheduler.service import Scheduler
from management_portal.execution.schema import install_execution_schema


def test_constructor_and_read_leave_missing_tables_absent():
    with using_configuration(replace(configuration(), database_namespace="cold" + uuid4().hex[:8])):
        AgentDataStore()
        Scheduler(accounts=object())
        with pytest.raises(UndefinedTable):
            HarnessEvolutionStore().cells()


def test_install_and_repeat_preserve_data():
    with using_configuration(replace(configuration(), database_namespace="repeat" + uuid4().hex[:8])):
        install_execution_schema()
        with portal_database(schema="execution_runtime").transaction() as c:
            c.execute("UPDATE service_settings SET harness_retention_days=37")
        install_execution_schema()
        with portal_database(schema="execution_runtime").read() as c:
            assert c.execute("SELECT harness_retention_days FROM service_settings").fetchone()[0] == 37
        with portal_database(schema="harness_effectiveness").read() as c:
            assert c.execute("SELECT pg_typeof((SELECT signals_json FROM harness_observations LIMIT 1))::text").fetchone()[0] == 'jsonb'


def test_install_failure_precedes_consumers(monkeypatch):
    import sys
    monkeypatch.setattr(sys, "argv", ["execution"])
    monkeypatch.setattr(service, "default_execution_accounts", lambda: pytest.fail("accounts started"))
    monkeypatch.setattr(service, "ExecutionServiceServer", lambda *a, **kw: pytest.fail("server started"))
    with using_configuration(replace(configuration(), database_namespace="bad" + uuid4().hex[:8])):
        db = account_registrations.database()
        monkeypatch.setattr(db, "ddl", "SELECT * FROM nonexistent_execution_table")
        with pytest.raises(UndefinedTable):
            service.main()


def test_main_installs_before_listen(monkeypatch, tmp_path):
    import socket
    import sys
    from management_portal.execution.service_lifecycle import ServiceLifecycle

    def verify(lifecycle):
        server = lifecycle.server
        try:
            assert server.socket.getsockopt(socket.SOL_SOCKET, socket.SO_ACCEPTCONN)
            assert account_registrations.registrations() == []
        finally:
            server.server_close()
        return 0

    monkeypatch.setattr(ServiceLifecycle, "run", verify)
    monkeypatch.setattr(sys, "argv", ["execution", "--socket", str(tmp_path / "exec.sock")])
    with using_configuration(replace(configuration(), database_namespace="boot" + uuid4().hex[:8])):
        assert service.main() == 0


def test_ordinary_reads_issue_no_ddl(monkeypatch):
    from management_common.postgres.database import PostgresConnection
    from management_portal.execution.accounts.usage_store import AccountUsageStore
    from management_portal.execution.service_settings import ExecutionSettings

    with using_configuration(replace(configuration(), database_namespace="read" + uuid4().hex[:8])):
        install_execution_schema()
        seen = []
        execute = PostgresConnection.execute

        def observe(connection, statement, *args, **kwargs):
            seen.append(str(statement).strip().split()[0].upper())
            return execute(connection, statement, *args, **kwargs)

        monkeypatch.setattr(PostgresConnection, "execute", observe)
        monkeypatch.setattr(PostgresConnection, "executescript", lambda *args: pytest.fail("DDL script"))
        assert account_registrations.roles() == []
        assert HarnessEvolutionStore().cells() == []
        assert ExecutionSettings().get()["harness_retention_days"] == 30
        assert AccountUsageStore().read("codex", "missing") == {}
        assert "SELECT" in seen
        assert set(seen) <= {"SELECT", "SET"}


def test_jsonb_rejects_invalid_checkpoint_and_preserves_text_metadata():
    from psycopg.errors import InvalidTextRepresentation
    from management_portal.execution.scheduler.rows import metadata_object

    with using_configuration(replace(configuration(), database_namespace="types" + uuid4().hex[:8])):
        install_execution_schema()
        db = portal_database(schema="execution_runtime")
        with pytest.raises(InvalidTextRepresentation):
            with db.transaction() as c:
                c.execute("INSERT INTO executions(checkpoint_json) VALUES (%s)", ("",))
        with db.transaction() as c:
            row = c.execute(
                "INSERT INTO execution_store_meta(key,value) VALUES (%s,%s) RETURNING value",
                ("test", '{"sequence": 123}'),
            ).fetchone()
            assert metadata_object(row["value"]) == {"sequence": 123}
