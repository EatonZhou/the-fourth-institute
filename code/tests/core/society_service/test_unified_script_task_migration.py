"""Native run, service invocation and distribution history in the offline cutover."""

from datetime import datetime, timedelta, timezone

from psycopg.rows import dict_row
import pytest

from management_common.portal.database import _database_schema
from management_common.tasks.store import read_task
from management_portal.society_service.script_runs import store, tasks
from management_portal.society_service import service_invocation_tasks as invocation
from management_portal.distribution import tasks as distribution
from scripts.migrations.unified_tasks_scripts import migrate


@pytest.mark.isolated_storage_shape
def test_mixed_history_survives_cutover_and_retry():
    now = datetime.now(timezone.utc) - timedelta(days=3)
    with store.domain().transaction() as db:
        c = db.raw
        c.row_factory = dict_row
        script = f'"{_database_schema("script_runs")}"'
        release = f'"{_database_schema("distribution")}".runs'
        service = f'"{_database_schema("service_invocations")}".service_invocations'
        c.execute(f"""ALTER TABLE {script}.runs ADD status text, ADD started_at timestamptz,
                   ADD finished_at timestamptz, ADD cancel_requested boolean, ADD notified boolean""")
        c.execute(f"CREATE TABLE {script}.worker_lease(singleton int)")
        c.execute(
            f"""INSERT INTO {script}.runs(script_run_id,lineage_id,caller_id,status,started_at,finished_at,
                   error_code,notified) VALUES('previous','lineage','actor','lost',%s,%s,'unit gone',false),
                   ('current','lineage','actor','running',%s,NULL,'',false)""",
            (now, now, now),
        )
        c.execute(
            f"ALTER TABLE {release} DROP task_id, ADD state text, ADD created_at timestamptz, ADD updated_at timestamptz"
        )
        c.execute(
            f"""INSERT INTO {release}(run_id,actor,request_key,request_hash,snapshot,provenance,mode,tau_validation,
                   responsible_resident_id,supervisor_resident_id,result,state,created_at,updated_at)
                   VALUES('r','actor','original','hash','{{}}','{{}}','publish',false,'member','','{{}}',
                   'needs_configuration',%s,%s)""",
            (now, now),
        )
        c.execute(f"ALTER TABLE {service} ADD cancel_requested boolean, ADD status text")
        c.execute(f"""INSERT INTO {service}(actor,surface,search_id,generation,batches_json,status,cancel_requested)
                  VALUES ('actor','knowledge','lookup',3,'[{{"batch_id":"old","status":"prepared"}}]','prepared',false)""")
        # Any unmappable outcome must roll back both the history and its DDL.
        c.execute(f"UPDATE {release} SET state='unknown'")
        with pytest.raises(ValueError, match="Unknown release state"):
            migrate(c)
        assert read_task(c, tasks.RUN, "previous") is None
        assert (
            c.execute(f"SELECT status FROM {script}.runs WHERE script_run_id='previous'").fetchone()["status"]
            == "lost"
        )
        c.execute(f"UPDATE {release} SET state='needs_configuration'")
        migrate(c)
        migrate(c)
        history = read_task(c, tasks.RUN, "previous")
        assert (
            history["state"],
            history["progress"]["step"],
            history["last_error"],
            history["created_at"],
            history["ended_at"],
        ) == ("failed", "lost", "unit gone", now, now)
        assert read_task(c, tasks.DELIVERY, "previous")["state"] == "queued"
        assert read_task(c, tasks.RETENTION, "previous")["next_attempt_at"] == now + timedelta(days=7)
        assert read_task(c, tasks.RUN, "current")["state"] == "queued"
        assert (
            c.execute("SELECT to_regclass(%s) AS lease", (script + ".worker_lease",)).fetchone()["lease"]
            is None
        )
        assert read_task(c, distribution.KIND, "r")["state"] == "failed"
        key = ("actor", "knowledge", "lookup", 3)
        assert read_task(c, invocation.KIND, invocation.identifier(key))["payload"] == invocation.payload(key)
