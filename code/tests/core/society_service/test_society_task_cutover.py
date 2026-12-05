"""Recover frozen Society work through the same store and handlers as the service."""
import psycopg
from psycopg import sql
from psycopg.rows import dict_row

from management_common.portal.database import _database_schema, portal_database_url
from management_common.tasks import store
from management_common.tasks.attempts import attempt_scope
from management_portal.society_service import background_tasks as tasks
from management_portal.society_service.family import maintenance, maintenance_store as duties, resource_projection
from management_portal.society_service.state_store import get_lineage_data_store
from management_portal.society_service.user_pending_question_storage import Pending
from scripts.migrations import state_cutover_society_tasks as migration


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
        migration.verify(c)
        c.execute("""
            CREATE TABLE effect_recovery_cleanup(lineage_id text, activation_key text, instructions_json jsonb,
                                                  instructions_identity text, created_at timestamptz);
            INSERT INTO effect_recovery_cleanup VALUES ('cutover-l','act','{"caller":["first"]}','{}','2025-01-01');
            CREATE TABLE user_pending_request_repairs(resident_id text,message_id text);
            INSERT INTO user_pending_request_repairs VALUES ('resident_0123456789ab','msg');
            CREATE TABLE collaboration_projection_work(resource_id text,lease_token text,available_at timestamptz);
            INSERT INTO collaboration_projection_work VALUES ('cutover-l','projection-lease',now()+interval '1 hour');
            CREATE TABLE family_input_duties(family_id text,resident_id text,message_id text,kind text,status text,
                attempts integer,review_until timestamptz,due_at timestamptz,expires_at timestamptz,frozen_notice jsonb,lease text);
            INSERT INTO family_input_duties VALUES ('cutover-f','r','m','recovery','open',2,NULL,now()-interval '1 minute',
                now()+interval '3 days','{"message_id":"held"}','duty-lease'),
                ('cutover-f','r','review','review','reviewed',0,now(),NULL,now()+interval '4 days',NULL,'');
            CREATE TABLE family_recovery_notices(family_id text,resident_id text,message_id text,notice_id text,
                steward text,attempt integer,expires_at timestamptz,brief text);
            INSERT INTO family_recovery_notices VALUES ('cutover-f','r','m','notice','steward',2,
                now()+interval '3 days','original');
        """)
        migration.migrate(c)
        migration.verify(c)
        migration.migrate(c)
        duty = tasks.current(c, tasks.DUTY, ('cutover-f','r','m','recovery'))
        assert (duty["state"], duty["lease_owner"], duty["attempts"]) == ("running", "duty-lease", 2)
        assert duty["payload"]["frozen_notice"] == {"message_id":"held"}
        assert c.execute(f"SELECT deadline_at=now()+interval '3 days' AS exact FROM {tasks.table()} "
                         "WHERE task_id=%s", (duty["task_id"],)).fetchone()["exact"]
        reviewed = c.execute(f"SELECT state FROM {tasks.table()} WHERE kind=%s AND payload->>'status'='reviewed'",
                             (tasks.DUTY,)).fetchone()
        assert reviewed["state"] == "succeeded"
        projection = c.execute(f"SELECT * FROM {tasks.table()} WHERE kind=%s AND subject='cutover-l'",
                               (resource_projection.KIND,)).fetchone()
        assert projection["state"] == "running" and projection["lease_owner"] == "projection-lease"
        c.execute("CREATE TEMP TABLE family_residents (family_id text,resident_id text,role text) ON COMMIT DROP")
        c.execute("INSERT INTO family_residents VALUES ('cutover-f','r','member'),('cutover-f','other','member')")
        duties.install_membership_cleanup(c)
        assert duties.enqueue(c, "cutover-f", "other", "queued", "queue", 120)
        assert not duties.enqueue(c, "cutover-f", "other", "queued", "queue", 120)
        extra = tasks.current(c, tasks.DUTY, ("cutover-f","other","queued","queue"))
        c.execute("DELETE FROM family_residents WHERE resident_id='other'")
        assert store.read_task(c, tasks.DUTY, extra["task_id"])["state"] == "cancelled"
        assert duties.reserve(c, 'cutover-f','other','m2','n2','steward',1,'new') is None
        assert duties.reserve(c, 'cutover-f','r','m','notice','steward',2,'replacement')["brief"] == "original"
        Pending("resident_0123456789ab", "msg", None).write(c)
        repair = tasks.current(c, tasks.REPAIR, ("resident_0123456789ab","msg"))
        assert c.execute(f"SELECT count(*) AS n FROM {tasks.table()} WHERE kind=%s AND subject=%s",
                         (tasks.REPAIR, "resident_0123456789ab")).fetchone()["n"] == 1
    society.enqueue_effect_cleanup("cutover-l", "act", {"caller":["second"]})
    effect = society.effect_cleanup_task("cutover-l", "act")
    assert effect["instructions"] == {"caller":["first","second"]}
    assert not society.complete_effect_cleanup("cutover-l", "act", expected_instructions={"caller":["first"]})
    assert society.effect_cleanup_tasks(lineage_id="cutover-l") == [effect]
    assert society.complete_effect_cleanup("cutover-l", "act", expected_instructions=effect["instructions"])
    for job, callback in ((duty, maintenance.run), (repair, tasks.repair)):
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
    society.database.write(lambda c: resource_projection.enqueue(c, "family_000000000123", task_id="retired"))
    assert run_inline(resource_projection.KIND, "retired", resource_projection.publish)
    with store.database().read() as c:
        assert store.read_task(c, resource_projection.KIND, "retired")["state"] == "succeeded"


def test_facade_replays_one_frozen_queue_message():
    from unittest.mock import Mock, patch
    from unittest import TestCase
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
            raise InstructionError("instruction.unknown", "reply lost")
    with (patch.object(maintenance.conversation_stream, "get_repository", return_value=repo),
          patch.object(maintenance,"send",side_effect=send),
          patch.object(maintenance,"task_text",side_effect=lambda f,k,fields: str(fields["queue_length"]))):
        with TestCase().assertRaisesRegex(InstructionError, "reply lost"):
            run_inline(tasks.DUTY, job["task_id"], maintenance.run)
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
