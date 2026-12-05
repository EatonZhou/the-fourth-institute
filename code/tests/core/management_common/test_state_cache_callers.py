"""Reader and stream behavior across PostgreSQL commits, rollbacks and reconnects."""
from contextlib import contextmanager
from types import SimpleNamespace
from time import monotonic, sleep
from unittest.mock import patch

import psycopg
import pytest

from management_common.portal.database import portal_database, _database_schema
from management_common.state.notifications import generations
from management_common.state.registry import StateDeclaration, install_notifications
from management_portal.resources.state_declaration import REGISTRY_REVISION, WORKSPACE_HINT
from management_portal.resources.registry_store import RegistryStore
from management_portal.resources.workspace.store import get_workspace_store
from management_portal.society_service.read_snapshot import read_snapshot_scope
from management_portal.society_service.family import roster, storage as family_storage
from management_portal.society_service.graph import graph_storage, duty_storage
from management_portal.society_service.lineage import data_definitions, metadata_storage, snapshot_cache
from management_portal.society_service.lineage.data_residents import ResidentRecords
from management_portal.society_service.resident import storage as resident_storage
from management_portal.society_service import watch_state
from management_portal.society_service.isa import definition, blackboard, runs
from tests.support.feature_storage_installation_support import runtime, configured

RID = "resident_000000000001"
LID = "lineage_000000000001"
WID = "workspace_000000000001"
FID = "fbi_000000000001"


def until(fn, timeout=8):
    end = monotonic() + timeout
    while monotonic() < end:
        result = fn()
        if result:
            return result
        sleep(.01)
    raise AssertionError("Timed out waiting for a committed state change")


@contextmanager
def observed(clock, key):
    before = until(lambda: clock.snapshot(key))
    yield
    until(lambda: not clock.current(before))


@pytest.fixture
def domains(configured):
    db = portal_database(schema="society")
    for schema in ("workspace", "resource_registry", "agent"):
        owner = portal_database(schema=schema)
        with owner.install_schema() as c:
            if schema == "workspace":
                c.execute("CREATE TABLE workspaces (workspace_id text primary key, path text, title text, summary text, owner_id text, created_at timestamptz, updated_at timestamptz)")
                c.execute("INSERT INTO workspaces VALUES (%s,%s,'Folder','','user',now(),now())",
                          (WID, str(configured.instance.root / "work")))
                install_notifications(c, (StateDeclaration("resource", notifications=(WORKSPACE_HINT,)),))
            elif schema == "resource_registry":
                c.execute("CREATE TABLE registry_collections(collection text primary key, revision bigint)")
                c.execute("INSERT INTO registry_collections VALUES ('project_registry',1)")
                install_notifications(c, (StateDeclaration("resource", notifications=(REGISTRY_REVISION,)),))
            else:
                from management_portal.execution.agent_data.current_execution import COLUMNS
                from management_portal.execution.state import AGENT_CACHE
                c.execute("CREATE TABLE agents (agent_id text, trace_sequence_key bigint, " +
                          ",".join(f"current_{col} {typ}" for col,typ in COLUMNS) + ")")
                install_notifications(c, (StateDeclaration("execution", notifications=tuple(
                    rule for rule in AGENT_CACHE.notifications if rule.table == "agent.agents")),))
    with db.install_schema() as c:
        metadata_storage.create_schema(c)
        graph_storage.create_schema(c)
        duty_storage.create_schema(c)
        resident_storage.create_schema(c)
        for stmt in (
            "CREATE TABLE lineage_layout_positions(lineage_id text,object_id text,x float,y float)",
            "CREATE TABLE resident_creation_operations(lineage_id text,creation_key text,operation_json jsonb)",
            "CREATE TABLE workspace_handoff_work(lineage_id text,edge_id text,kind text,progress_json jsonb)",
            "CREATE TABLE conversation_input_states(resident_id text,message_id text,state text,updated_at timestamptz,error_json jsonb)",
            "CREATE TABLE trigger_paths(trigger_path_id text,lineage_id text,revision bigint,status text)",
            "CREATE TABLE trigger_path_work(trigger_path_id text,lineage_id text,checkpoint_json jsonb)",
            "CREATE TABLE blackboard_entries(board_id text,seq bigint)",
        ):
            c.execute(stmt)
        snapshot_cache.install(c, db.schema)
        install_notifications(c, (watch_state.SOCIETY_STATE,))
        c.execute("INSERT INTO lineages(lineage_id,title,revision) VALUES (%s,'Home',1)", (LID,))
        c.execute("INSERT INTO lineage_nodes(node_id,lineage_id,node_type) VALUES (%s,%s,'resident')", (RID,LID))
        c.execute("INSERT INTO residents(resident_id,owned_workspace_id,title) VALUES (%s,%s,'Alice')", (RID,WID))
    clock = generations(db.dsn)
    until(lambda: clock.snapshot(db.schema + ":resident:" + RID))
    return db, clock


def test_registry_workspace_disconnect_and_rollback(domains):
    db, clock = domains
    registry = RegistryStore()
    space = get_workspace_store()
    key = registry.database.schema + ":registry:project_registry"
    workspace_key = space.database.schema + ":workspace:" + WID
    read = lambda: registry.revision("project_registry")
    assert read() == 1
    with patch.object(registry, "_read_revisions", side_effect=AssertionError("warm reader issued SQL")):
        assert read() == 1
    with pytest.raises(ValueError, match="rollback"), registry.database.transaction() as c:
        c.execute("UPDATE registry_collections SET revision=8")
        assert read() == 8
        raise ValueError("rollback")
    assert read() == 1
    assert space.descriptors([WID])[WID]["title"] == "Folder"
    with observed(clock, workspace_key), space.database.transaction() as c:
        c.execute("UPDATE workspaces SET title='Renamed'")
        assert space.descriptors([WID], connection=c)[WID]["title"] == "Renamed"
    assert space.descriptors([WID])[WID]["title"] == "Renamed"
    # Observe the actual connection loss and change the owner during the
    # unsubscribe/reconnect gap; the old value must be discarded on recovery.
    from management_common.state import notifications as notices
    with psycopg.connect(db.dsn, autocommit=True) as admin:
        token = clock.snapshot(key)
        original = notices._Listener._session
        from threading import Event
        gate = Event()
        def held(listener, conn):
            gate.wait(6)
            return original(listener, conn)
        with patch.object(notices._Listener, "_session", held):
            try:
                assert admin.execute("""SELECT pg_terminate_backend(pid) FROM pg_stat_activity
                    WHERE application_name='portal-state-listener' AND datname=current_database()""").fetchone()[0]
                until(lambda: not clock.available)
                assert not clock.current(token)
                with registry.database.transaction() as c:
                    c.execute("UPDATE registry_collections SET revision=9")
                assert read() == 9
                with registry.database.transaction() as c:
                    c.execute("UPDATE registry_collections SET revision=10")
                assert read() == 10
            finally:
                gate.set()
            until(lambda: clock.available)
        assert read() == 10
        assert not clock.current(token)


def test_resident_family_and_lineage_display(domains, monkeypatch):
    db, clock = domains
    records = ResidentRecords(db, project_graphs=None, outbox=None)
    definitions = data_definitions.LineageDefinitions(db, project_graphs=None)
    monkeypatch.setattr(roster, "get_lineage_data_store", lambda: SimpleNamespace(database=db))
    with read_snapshot_scope():
        resident = lambda: records.resident_record(RID)
        assert resident()["title"] == "Alice"
        assert roster.relay_target_ids({"resident_id": RID}) == []
        graph, runtime = definitions.lineage_snapshot(LID)
        assert graph["title"] == "Home"
        with patch.object(db, "snapshot", side_effect=AssertionError("warm SQL")):
            assert resident()["title"] == "Alice"
            assert definitions.lineage_snapshot(LID)[0] == graph
        with pytest.raises(ValueError, match="rollback"), db.transaction() as c:
            c.execute("UPDATE residents SET title='Transient'")
            assert resident()["title"] == "Transient"
            raise ValueError("rollback")
        assert resident()["title"] == "Alice"
        workspace = get_workspace_store()
        with observed(clock, workspace.database.schema + ":workspace:" + WID), workspace.database.transaction() as c:
            c.execute("UPDATE workspaces SET path=path || '-moved'")
        assert resident()["owned_workspace"]["path"].endswith("-moved")
        with observed(clock, db.schema + ":lineage:" + LID), db.transaction() as c:
            c.execute("UPDATE lineages SET title='Moved',revision=2")
        assert resident()["lineage_title"] == "Moved"
        assert definitions.lineage_snapshot(LID)[0]["title"] == "Moved"
        with observed(clock, db.schema + ":resident:" + RID), db.transaction() as c:
            c.execute("INSERT INTO families(family_id,lineage_id,title,goal,resource_id,created_at,updated_at) VALUES (%s,%s,'F','','family_000000000001',now(),now())", (FID,LID))
            c.execute("INSERT INTO family_residents VALUES (%s,%s,'facade')", (FID,RID))
        assert resident()["family"]["family_id"] == FID
        member = "resident_000000000002"
        with observed(clock, db.schema + ":family:" + FID), db.transaction() as c:
            c.execute("INSERT INTO residents(resident_id,deleted_at) VALUES (%s,now())", (member,))
            c.execute("INSERT INTO family_residents VALUES (%s,%s,'member')", (FID,member))
        assert roster.relay_target_ids({"resident_id": RID}) == [member]
        with patch.object(roster.facade_members,"read_rosters", side_effect=AssertionError("warm roster SQL")):
            assert roster.relay_target_ids({"resident_id": RID}) == [member]
        key = _database_schema("agent") + ":observation:" + RID
        with observed(clock, key), portal_database(schema="agent").transaction() as c:
            c.execute("INSERT INTO agents(agent_id,current_execution_id,current_status,current_version) VALUES (%s,'x','running',1)", (RID,))
        assert definitions.lineage_snapshot(LID)[1]["nodes"][RID]["status"] == "running"


@pytest.mark.parametrize("kind", ("lineage", "path", "board"))
def test_watch_waits_without_queries_and_resumes_held_cursor(domains, monkeypatch, kind):
    """Exercise the ISA generator, actual table triggers, shared listener and cursor."""
    from concurrent.futures import ThreadPoolExecutor
    from contextvars import copy_context
    from threading import Event
    db, clock = domains
    calls = []
    read = Event()
    bid = "board_test"
    pid = "path_test"
    args = dict(after_cursor=1, lineage_id=LID, board_id=bid, trigger_path_id=pid)
    inv = SimpleNamespace(argument=args.get, caller=RID)
    def scalar(statement):
        with db.read() as c:
            value = c.execute(statement).fetchone()[0]
        calls.append(value)
        read.set()
        return int(value)
    if kind == "lineage":
        monkeypatch.setattr(definition, "lineage_state", lambda: SimpleNamespace(
            _ensure_visible=lambda *_: None, lineage_access_projection=lambda lid: lid))
        monkeypatch.setattr(definition, "lineage_revision", lambda lid: scalar("SELECT revision FROM lineages"))
        stream = definition.watch_lineage(inv)
        update = "UPDATE lineages SET revision={}"
    elif kind == "path":
        with db.transaction() as c:
            c.execute("INSERT INTO trigger_paths(trigger_path_id,revision,status) VALUES (%s,1,'running')", (pid,))
        monkeypatch.setattr(runs, "_observe", lambda *a, **kw: {"path": {
            "cursor": scalar("SELECT revision FROM trigger_paths"), "status": "running"}})
        stream = runs.watch_trigger_path(inv)
        update = "UPDATE trigger_paths SET revision={}"
    else:
        with db.transaction() as c:
            c.execute("INSERT INTO blackboard_entries VALUES (%s,1)", (bid,))
        monkeypatch.setattr(blackboard, "store", lambda: SimpleNamespace(database=db))
        monkeypatch.setattr(blackboard.blackboard_storage,"board_record", lambda *_: {})
        monkeypatch.setattr(blackboard,"_require_access", lambda *_: None)
        def page(conn, *, cursor, **kw):
            rows = conn.execute("SELECT seq FROM blackboard_entries ORDER BY seq").fetchall()
            last = rows[-1]["seq"]
            calls.append(last)
            read.set()
            return {"entries":[{"seq":row["seq"]} for row in rows if row["seq"] > int(cursor)],
                    "latest_seq":last,"earliest_seq":1,"next_cursor":""}
        monkeypatch.setattr(blackboard.blackboard_storage, "list_entries", page)
        stream = blackboard.watch_board(inv)
        update = "INSERT INTO blackboard_entries VALUES ('board_test',{})"
    with ThreadPoolExecutor(1) as pool:
        future = pool.submit(copy_context().run, next, stream)
        assert read.wait(3)
        sleep(.12)
        n = len(calls)
        # An unrelated object hint cannot wake this watcher.
        with db.transaction() as c:
            c.execute("SELECT pg_notify('tfi_changes',%s)", (db.schema + ":" + kind + ":other",))
        sleep(.15)
        assert len(calls) == n and not future.done()
        with db.transaction() as c:
            c.execute(update.format(2))
        assert future.result(timeout=3)[0]["cursor"] == 2
        # The consumer is holding its yielded batch when the next change commits.
        with db.transaction() as c:
            c.execute(update.format(3))
        assert pool.submit(copy_context().run, next, stream).result(timeout=3)[0]["cursor"] == 3
    stream.close()


def test_permissions_identity_directory_and_migration(domains):
    from management_portal.permission_system.engine.store import Store
    from management_portal.permission_system.access import identity_store
    from management_portal.permission_system.access.portal_access_control import PortalAccessStore
    from management_portal.execution.accounts import registration_store as accounts
    from management_portal.execution.providers import model_api_store
    from management_portal.resources import lifecycle_record_store
    from management_common.directory import dependencies
    from scripts.migrations import state_cutover_cache

    db, clock = domains
    store = Store()
    store.install()
    with store.database.transaction() as c:
        c.execute("INSERT INTO state(singleton,version) VALUES(true,1) ON CONFLICT(singleton) DO UPDATE SET version=1")
    view = lambda: store.snapshot("reader", (), active=True)
    current = view()
    with patch.object(store, "_read_snapshot", side_effect=AssertionError("warm permission SQL")):
        assert view() == current
    with pytest.raises(ValueError), store.database.transaction() as c:
        c.execute("UPDATE state SET version=9")
        assert view() != current
        raise ValueError("rollback")
    assert view() == current
    with observed(clock, store.schema + ":permission:*"), store.database.transaction() as c:
        c.execute("UPDATE state SET version=2")
    assert view() != current

    identity_store.install()
    identity = PortalAccessStore()
    userdb = identity_store.database().database
    with userdb.transaction() as c:
        c.execute("""INSERT INTO user_accounts VALUES
            ('reader','Reader','','active',1,now(),now(),'admin','member')""")
    until(lambda: identity.is_configured("reader"))
    assert identity.is_active("reader")
    with pytest.raises(ValueError), userdb.transaction() as c:
        c.execute("UPDATE user_accounts SET status='disabled'")
        assert not identity.is_active("reader")
        raise ValueError("rollback")
    assert identity.is_active("reader")
    with observed(clock, userdb.schema + ":account:*"), userdb.transaction() as c:
        c.execute("UPDATE user_accounts SET status='disabled'")
    assert not identity.is_active("reader")

    accounts.database().install()
    model_api_store.database().install()
    from management_portal.execution.state import CATALOG_STATE
    with accounts.database().database.transaction() as c:
        install_notifications(c, (StateDeclaration("execution", notifications=tuple(
            rule for rule in CATALOG_STATE.notifications if rule.table == "execution_accounts.registrations")),))
    with portal_database(schema="agent").transaction() as c:
        c.execute("CREATE TABLE sequences(sequence_id text,chat_revision bigint,projected_chat_revision bigint)")
    registry = RegistryStore()
    with registry.database.transaction() as c:
        lifecycle_record_store.initialize_collection(c, registry.database.schema, "project_registry")
    directory = portal_database(schema="directory_lifecycle")
    with directory.install_schema() as c:
        dependencies.initialize(c)
    # Exercise the migration with a plain psycopg connection and arbitrary search_path.
    with psycopg.connect(db.dsn) as c:
        # Reproduce the old source trigger/function identity for migration.
        c.execute(f"""CREATE FUNCTION "{db.schema}".snapshot_lineages_insert() RETURNS trigger
            LANGUAGE plpgsql AS $$ BEGIN PERFORM 1 FROM "{db.schema}".lineage_snapshot_versions; RETURN NULL; END $$""")
        c.execute(f'CREATE TRIGGER snapshot_lineages_insert AFTER INSERT ON "{db.schema}".lineages '
                  f'FOR EACH STATEMENT EXECUTE FUNCTION "{db.schema}".snapshot_lineages_insert()')
        c.commit()
        state_cutover_cache.migrate(c)
        state_cutover_cache.verify(c)
        c.rollback()
        assert len(state_cutover_cache._legacy(c, db.schema)) == 1
        state_cutover_cache.migrate(c)
        state_cutover_cache.verify(c)
        c.commit()
        state_cutover_cache.migrate(c)
        state_cutover_cache.verify(c)

    with observed(clock, directory.schema + ":directory_dependencies:*"), directory.transaction() as c:
        assert not dependencies.available(c)
        c.execute("UPDATE directory_dependency_state SET ready=true")
        dependencies.require_ready(c)
        c.execute("INSERT INTO directory_dependency_dirty VALUES ('workspace','x')")
        with pytest.raises(dependencies.DirectoryDependenciesMissing):
            dependencies.require_ready(c)

    key = registry.database.schema + ":project:alpha"
    with observed(clock, key), registry.database.transaction() as c:
        c.execute("""INSERT INTO project_registration_records VALUES
            ('project_registry','projects',1,'{"projects":[{"id":"alpha"},{"id":"beta"}]}')""")
    beta = clock.snapshot(registry.database.schema + ":project:beta")
    with observed(clock, key), registry.database.transaction() as c:
        c.execute("""UPDATE project_registration_records SET document_json='{"projects":[{"id":"beta"}]}'""")
    assert clock.current(beta)

    accountdb = accounts.database().database
    with observed(clock, accountdb.schema + ":account_catalog:fixture"), accountdb.transaction() as c:
        c.execute("""INSERT INTO registrations(account_id,provider,kind,route_id,config,max_concurrency,enabled,
                  version,created_at,created_by,updated_at,updated_by) VALUES
                  ('fixture','provider','profile','route','{}',1,true,1,now(),'actor',now(),'actor')""")
    assert accounts.registration("fixture")["enabled"]
    assert accounts.registrations("provider")[0]["enabled"]
    with db.transaction(), patch.object(accounts.database(), "read", side_effect=AssertionError("warm SQL")):
        rows = accounts.registrations("provider")
        rows[0]["enabled"] = False
        assert accounts.registrations("provider")[0]["enabled"]
    with pytest.raises(ValueError), accountdb.transaction() as c:
        c.execute("UPDATE registrations SET enabled=false")
        assert not accounts.registration("fixture")["enabled"]
        raise ValueError("rollback")
    assert accounts.registration("fixture")["enabled"]
    with observed(clock, accountdb.schema + ":account_catalog:fixture"), accountdb.transaction() as c:
        c.execute("UPDATE registrations SET enabled=false")
    assert not accounts.registration("fixture")["enabled"]


def test_scheduler_waiter_reconnects_with_existing_waiters(domains):
    from management_portal.execution.scheduler.changes import SchedulerChanges, SCHEDULER_CHANGE_CHANNEL
    from management_common.state import notifications as notices
    from threading import Event
    db, clock = domains
    changes = SchedulerChanges(db)
    with changes.change_notifications(), psycopg.connect(db.dsn, autocommit=True) as admin:
        until(lambda: changes.listening)
        before = changes.change_generation("control")
        gate = Event()
        original = notices._Listener._session
        def held(listener, conn):
            gate.wait(6)
            return original(listener, conn)
        with patch.object(notices._Listener, "_session", held):
            try:
                admin.execute("""SELECT pg_terminate_backend(pid) FROM pg_stat_activity
                    WHERE application_name='portal-state-listener' AND datname=current_database()""")
                until(lambda: not clock.available and not changes.listening)
                assert changes.change_generation("control") > before
                lost = changes.change_generation("control")
                admin.execute("SELECT pg_notify(%s,%s)", (SCHEDULER_CHANGE_CHANNEL, db.schema + ":control"))
            finally:
                gate.set()
            until(lambda: changes.listening)
        assert changes.change_generation("control") > lost
        renewed = changes.change_generation("control")
        admin.execute("SELECT pg_notify(%s,%s)", (SCHEDULER_CHANGE_CHANNEL, db.schema + ":control"))
        until(lambda: changes.change_generation("control") > renewed)
        changes.stop_waits()


def test_chat_trace_source_change_and_transaction(domains):
    from management_portal.execution.agent_data.data_chat import ChatReads
    from management_portal.execution.state import AGENT_CACHE
    _society, clock = domains
    agent = portal_database(schema="agent")
    with observed(clock, agent.schema + ":trace:agent"), agent.transaction() as c:
        c.execute("""CREATE TABLE sequences (sequence_key bigint,sequence_id text,chat_revision bigint,
            projected_chat_revision bigint)""")
        install_notifications(c, (StateDeclaration("execution", notifications=tuple(
            rule for rule in AGENT_CACHE.notifications if rule.table == "agent.sequences")),))
        c.execute("INSERT INTO sequences VALUES (1,'one',1,1),(2,'two',2,2)")
        c.execute("INSERT INTO agents(agent_id,trace_sequence_key) VALUES ('agent',1)")
    chat = ChatReads(agent)
    read = lambda: chat.chat_traces(["agent"])
    assert read() == {"agent": "one"}
    with observed(clock, agent.schema + ":sequence:two"), agent.transaction() as c:
        c.execute("UPDATE sequences SET chat_revision=3,projected_chat_revision=3 WHERE sequence_key=2")
    with patch.object(agent, "read", side_effect=AssertionError("unrelated sequence invalidated warm trace")):
        assert read() == {"agent": "one"}
    with pytest.raises(ValueError), agent.transaction() as c:
        c.execute("UPDATE agents SET trace_sequence_key=2")
        assert read() == {"agent": "two"}
        raise ValueError("rollback")
    with observed(clock, agent.schema + ":trace:agent"), agent.transaction() as c:
        c.execute("UPDATE agents SET trace_sequence_key=2")
    assert read() == {"agent": "two"}
    with observed(clock, agent.schema + ":sequence:two"), agent.transaction() as c:
        c.execute("UPDATE sequences SET chat_revision=4 WHERE sequence_key=2")
    with patch.object(chat, "_bring_current") as repair:
        assert read() == {"agent": "two"}
        repair.assert_called_once_with(["two"])


def test_one_page_handlers_and_telepus_cursor(monkeypatch):
    from management_portal.society_service.isa import conversation
    from management_portal.features.telepus.portal_client import PortalClient
    calls = []
    def source(resident, actor, after, *, limit, input_message_id):
        calls.append((resident, actor, after, limit, input_message_id))
        return {"events": [{"cursor": i, "event_type": "message"} for i in range(after+1, min(after+limit,6)+1)],
                "cursor": 6}
    monkeypatch.setattr(conversation, "protocol", lambda: SimpleNamespace(get_resident_events=source))
    def call(actor, instruction, arguments):
        assert instruction == "GetConversationEvents"
        return conversation.HANDLERS[instruction](SimpleNamespace(argument=arguments.get, caller=actor))
    client = SimpleNamespace(call=call)
    events, next_cursor = PortalClient.events(client, RID, RID, 2, 2)
    assert [e["cursor"] for e in events] == [3,4]
    assert next_cursor == 4
    assert calls == [(RID, RID, 2, 2, "")]
    page = call(RID, "GetConversationEvents", {"resident_id": RID, "after_cursor": 20})
    assert page == {"events":[],"cursor":6,"high_watermark":6,"snapshot_required":True}


def test_watch_lineage_rereads_after_disconnected_commit(domains, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from contextvars import copy_context
    from threading import Event
    from management_common.state import notifications as notices

    db, clock = domains
    args = {"lineage_id": LID, "after_cursor": 1}
    checked = Event()
    offline_read = Event()
    allow_reconnect = Event()
    monkeypatch.setattr(definition, "lineage_state", lambda: SimpleNamespace(
        _ensure_visible=lambda *_: None, lineage_access_projection=lambda lid: lid))
    def revision(lid):
        with db.read() as c:
            revision = c.execute("SELECT revision FROM lineages WHERE lineage_id=%s", (lid,)).fetchone()[0]
        checked.set()
        if not clock.available:
            offline_read.set()
        return revision
    monkeypatch.setattr(definition, "lineage_revision", revision)
    stream = definition.watch_lineage(SimpleNamespace(argument=args.get, caller=RID))
    original = notices._Listener._session
    def reconnect(listener, conn):
        allow_reconnect.wait(8)
        original(listener, conn)
    with ThreadPoolExecutor(1) as pool, patch.object(notices._Listener, "_session", reconnect):
        try:
            future = pool.submit(copy_context().run, next, stream)
            assert checked.wait(3)
            with psycopg.connect(db.dsn, autocommit=True) as c:
                c.execute("""SELECT pg_terminate_backend(pid) FROM pg_stat_activity
                    WHERE application_name='portal-state-listener' AND datname=current_database()""")
            assert offline_read.wait(3)
            with db.transaction() as c:
                c.execute("UPDATE lineages SET revision=5")
            allow_reconnect.set()
            assert future.result(timeout=7) == [{"cursor":5, "lineage_id":LID}]
            until(lambda: clock.available)
            with observed(clock, db.schema + ":lineage:" + LID), db.transaction() as c:
                c.execute("UPDATE lineages SET revision=6")
            assert pool.submit(copy_context().run, next, stream).result(timeout=3)[0]["cursor"] == 6
        finally:
            allow_reconnect.set()
    stream.close()
