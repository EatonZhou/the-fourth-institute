"""Recover frozen Society work through the same store and handlers as the service."""
import psycopg
from psycopg import sql
from psycopg.rows import dict_row

from management_common.portal.database import _database_schema, portal_database_url
from management_common.tasks import store
from management_common.tasks.attempts import attempt_scope
from management_portal.society_service import background_handlers, background_tasks as tasks
from management_portal.society_service.family import maintenance, maintenance_store as duties, projection_tasks, resource_projection
from management_portal.society_service.state_store import get_lineage_data_store
from management_portal.society_service.user_pending_questions import Pending


def test_recovery_through_owner_store():
    from management_portal.execution.agent_data.data_store import get_agent_data_store
    from management_portal.execution.agent_data.data_tables import initialize_agent_data
    from management_portal.society_service.resident import conversation_stream
    from unittest.mock import patch
    society = get_lineage_data_store()
    agent = get_agent_data_store()
    with agent.database.install_schema() as c:
        initialize_agent_data(c)
    repository = conversation_stream.ResidentConversationRepository(society, agent)
    store.install()
    society.install()
    with psycopg.connect(portal_database_url(), row_factory=dict_row) as c:
        c.execute(sql.SQL("SET LOCAL search_path TO {}").format(sql.Identifier(_database_schema("society"))))
        c.execute("CREATE TEMP TABLE family_residents (family_id text,resident_id text,role text) ON COMMIT DROP")
        c.execute("INSERT INTO family_residents VALUES ('cutover-f','r','member'),('cutover-f','other','member')")
        duties.install_membership_cleanup(c)
        assert duties.enqueue(c, "cutover-f", "r", "m", "recovery", frozen_notice={"message_id": "held"})
        duty = tasks.current(c, tasks.DUTY, ("cutover-f", "r", "m", "recovery"))
        duties.reserve(c, "cutover-f", "r", "m", "notice", "steward", 2, "original")
        assert duties.enqueue(c, "cutover-f", "other", "queued", "queue", 120)
        assert not duties.enqueue(c, "cutover-f", "other", "queued", "queue", 120)
        extra = tasks.current(c, tasks.DUTY, ("cutover-f","other","queued","queue"))
        c.execute("DELETE FROM family_residents WHERE resident_id='other'")
        assert store.read_task(c, tasks.DUTY, extra["task_id"])["state"] == "cancelled"
        assert duties.reserve(c, 'cutover-f','other','m2','n2','steward',1,'new') is None
        assert duties.reserve(c, 'cutover-f','r','m','notice','steward',2,'replacement')["brief"] == "original"
        Pending("resident_0123456789ab", {"message_id": "msg"}, None).write(c)
        repair = tasks.current(c, tasks.REPAIR, ("resident_0123456789ab","msg"))
        assert c.execute(f"SELECT count(*) AS n FROM {tasks.table()} WHERE kind=%s AND subject=%s",
                         (tasks.REPAIR, "resident_0123456789ab")).fetchone()["n"] == 1
    society.enqueue_effect_cleanup("cutover-l", "act", {"caller":["first"]})
    society.enqueue_effect_cleanup("cutover-l", "act", {"caller":["second"]})
    effect = society.effect_cleanup_task("cutover-l", "act")
    assert effect["instructions"] == {"caller":["first","second"]}
    assert not society.complete_effect_cleanup("cutover-l", "act", expected_instructions={"caller":["first"]})
    assert society.effect_cleanup_tasks(lineage_id="cutover-l") == [effect]
    assert society.complete_effect_cleanup("cutover-l", "act", expected_instructions=effect["instructions"])
    for job, callback in ((duty, maintenance.run), (repair, background_handlers.repair)):
        with store.database().transaction() as c:
            claim = store.claim_one(c, "cutover-worker", job["kind"], job["task_id"],
                                    owner_service="SocietyService", lease_seconds=90)
        assert claim
        with attempt_scope(claim), patch.object(conversation_stream, "get_repository", return_value=repository):
            callback(claim["task_id"], claim["payload"])
        with store.database().read() as c:
            assert store.read_task(c, job["kind"], job["task_id"])["state"] == "succeeded"


def test_concurrent_family_slot_and_deleted_projection():
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    from management_common.state import deletions
    from management_common.portal.database import portal_database
    from management_portal.society_service.publication_tasks import run_inline

    store.install()
    society = get_lineage_data_store()
    society.install()
    rendezvous = Barrier(2)

    def reserve(rid):
        with psycopg.connect(portal_database_url(), row_factory=dict_row) as c:
            c.execute("CREATE TEMP TABLE family_residents(family_id text,resident_id text)")
            c.execute("INSERT INTO family_residents VALUES ('race','left'),('race','right')")
            rendezvous.wait(timeout=5)
            return duties.reserve(c, 'race', rid, 'm', rid+'-notice', 'steward', 1, rid+'-brief')

    with ThreadPoolExecutor(max_workers=2) as pool:
        slots = list(pool.map(reserve, ("left", "right")))
    assert sum(slot is not None for slot in slots) == 1
    with portal_database(schema="resource_registry").install_schema() as c:
        deletions.initialize(c)
        deletions.record(c, "family", "family_000000000123", cause="retire", deleted_by="test")
    society.database.write(lambda c: projection_tasks.enqueue(c, "family_000000000123", task_id="retired"))
    assert run_inline(resource_projection.KIND, "retired", resource_projection.publish)
    with store.database().read() as c:
        assert store.read_task(c, resource_projection.KIND, "retired")["state"] == "succeeded"


def test_facade_replays_one_frozen_queue_message():
    from unittest.mock import Mock, patch
    from management_portal.society_service.publication_tasks import run_inline

    society = get_lineage_data_store()
    store.install()
    society.install()
    from management_portal.resources.workspace.store import WorkspaceStore
    from management_common.portal.database import portal_database
    from management_common.state import deletions
    workspaces = WorkspaceStore()
    workspaces.install()
    with portal_database(schema="resource_registry").install_schema() as c:
        deletions.initialize(c)
    roster = {role: f"resident_{i:012x}" for i, role in enumerate(("facade","steward","router","member"), 1)}
    family = "fbi_000000000456"
    rid = roster["member"]

    def seed(c):
        c.execute("INSERT INTO lineages(lineage_id) VALUES ('lineage_000000000456')")
        c.execute("""INSERT INTO families(family_id,lineage_id,title,goal,resource_id,created_at,updated_at)
                  VALUES (%s,'lineage_000000000456','test','test','family_000000000456',now(),now())""", (family,))
        for role, resident in roster.items():
            workspace = resident.replace("resident_", "workspace_")
            c.execute("SELECT set_config('tfi.directory_dependency_writer','v1',true)")
            c.execute(f"INSERT INTO {workspaces.table}(workspace_id,path,title,owner_id,created_at,updated_at) "
                      "VALUES (%s,%s,'test',%s,now(),now())", (workspace,'projects:'+workspace,resident))
            c.execute("INSERT INTO residents(resident_id,owned_workspace_id) VALUES (%s,%s)", (resident,workspace))
            c.execute("INSERT INTO family_residents(family_id,resident_id,role) VALUES (%s,%s,%s)", (family,resident,role))
        duties.observe_queue(c, rid, [{"message_id":"head"},{"message_id":"next"}])
        return tasks.current(c, tasks.DUTY, (family,rid,"head","queue"))
    job = society.database.write(seed)
    repo = Mock()
    count = 2
    repo.state_snapshots.side_effect = lambda ids: {i:{"state":{"queued_count":count}} for i in ids}
    repo.message_business_ref.return_value = ""
    from management_portal.hatg.contracts import InstructionError
    sent = []
    def send(family, target, ref, envelope):
        sent.append(envelope)
        if len(sent) == 1:
            raise InstructionError("instruction.unknown", "reply lost", retryable=True)
    with (patch.object(maintenance.conversation_stream, "get_repository", return_value=repo),
          patch.object(maintenance,"send",side_effect=send),
          patch.object(maintenance,"task_text",side_effect=lambda f,k,fields: str(fields["queue_length"]))):
        assert run_inline(tasks.DUTY, job["task_id"], maintenance.run)
        with society.database.read() as c:
            current = tasks.current(c, tasks.DUTY, (family,rid,"head","queue"))
            assert current["last_error"] == "instruction.unknown: reply lost"
            assert "attempts" not in current["payload"]
            assert "status" not in current["payload"]
        count = 9
        society.database.write(lambda c: duties.wake(c, (family,rid,"head","queue")))
        assert run_inline(tasks.DUTY, job["task_id"], maintenance.run)
    assert len(sent) == 2 and sent[0] == sent[1]
    assert sent[0]["content_parts"][0]["text"] == "2"

    def permanent(c):
        duties.enqueue(c, family, rid, "invalid", "queue")
        return tasks.current(c, tasks.DUTY, (family,rid,"invalid","queue"))
    invalid = society.database.write(permanent)
    with patch.object(maintenance, "process", side_effect=InstructionError("instruction.invalid", "bad input")):
        assert run_inline(tasks.DUTY, invalid["task_id"], maintenance.run)
        assert not run_inline(tasks.DUTY, invalid["task_id"], maintenance.run)
    with society.database.read() as c:
        terminal = store.read_task(c, tasks.DUTY, invalid["task_id"])
        assert (terminal["state"], terminal["last_error"]) == ("failed", "instruction.invalid: bad input")


def test_registered_program_resume_only_polls_the_claimed_lineage(monkeypatch):
    import pytest
    from management_common.tasks import runtime
    from management_portal.society_service import startup
    from management_portal.society_service.lineage import domain, program_polling

    callbacks = {}

    def collect(kind, run, expired, *, on_cancel=None):
        assert kind not in callbacks
        callbacks[kind] = (run, expired, on_cancel)

    monkeypatch.setattr(runtime, "register", collect)
    startup.register_business_tasks()
    resume, _, _ = callbacks[tasks.PROGRAM]
    _, expire, cancel = callbacks[tasks.DUTY]
    assert expire is cancel is background_handlers.release_duty_slot
    ports = object()
    monkeypatch.setattr(domain, "_program_polling_ports", lambda: ports)
    results = iter([{"retry_lineage_ids": ["elsewhere"]}, {"retry_lineage_ids": ["mine"]},
                    {"failure_samples": [{"error": "resume failed"}]}])

    def poll(**options):
        assert options == {"ports": ports, "recovery_only": True, "only_lineage": "mine"}
        return next(results)

    monkeypatch.setattr(program_polling, "poll_all_system_events", poll)
    assert resume("task", {"lineage_id": "mine"}) is None
    assert resume("task", {"lineage_id": "mine"}) == 5
    with pytest.raises(RuntimeError, match="resume failed"):
        resume("task", {"lineage_id": "mine"})
