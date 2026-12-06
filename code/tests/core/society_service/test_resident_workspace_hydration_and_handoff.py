"""Resident v30 hydrates Workspace facts once and from one committed view.

:module: resident.workspace-memory
"""
import threading

from management_portal.society_service.resident import workspace_registration
from management_portal.society_service.resident import catalog as resident_catalog, domain as resident_domain
from management_portal.society_service.resident import workspace_storage as resident_workspace_storage; from management_portal.society_service import resource_client
from management_portal.resources.workspace.store import get_workspace_store
from tests.support.resident_creation_test_support import _new_session_payload
from tests.support.rpc_test_support import socket_rpc_authenticator
from tests.support.resident_workspace_binding_identity_test_support import future_creation_store, resident_creation_store


def test_list_hydrates_bindings_and_descriptor_paths_in_one_batch(future_creation_store, monkeypatch):
    """批量读取 Resident 时 Workspace 绑定和路径各查询一次，表中不存路径列"""
    records = [resident_domain.register_resident(_new_session_payload(f"Workspace batch {index}"), "sample_admin")
               for index in range(2)]
    catalog = resident_catalog.get_catalog()
    binding_calls, path_calls = [], []
    read_bindings = resident_workspace_storage.bindings_for_residents
    read_paths = workspace_registration.registered_paths

    def bindings(connection, resident_ids):
        ids = list(resident_ids)
        binding_calls.append(ids)
        return read_bindings(connection, ids)

    def paths(workspace_ids, *, connection=None, include_deleted=False):
        ids = list(workspace_ids)
        path_calls.append(ids)
        assert connection is not None and include_deleted is True
        return read_paths(ids, connection=connection, include_deleted=include_deleted)

    monkeypatch.setattr(resident_workspace_storage, "bindings_for_residents", bindings)
    monkeypatch.setattr(workspace_registration, "registered_paths", paths)
    requested = [record["resident_id"] for record in records]
    loaded = catalog.get_many(requested)
    assert [record["resident_id"] for record in loaded] == requested
    assert len(binding_calls) == len(path_calls) == 1
    assert set(binding_calls[0]) == set(requested)
    assert set(path_calls[0]) == {
        binding["workspace_id"] for record in records for binding in [record["owned_workspace"], *record["workspace_bindings"]]
    }
    for record in loaded:
        assert resident_catalog.default_cwd_path(record) == record["default_cwd"]
    with catalog.state_store.database.read() as connection:
        columns = connection.execute(
            "SELECT table_name,column_name FROM information_schema.columns WHERE table_schema=%s "
            "AND table_name IN ('residents','resident_workspace_bindings')", (catalog.state_store.database.schema,),
        ).fetchall()
    assert not ({"path", "workspace_path", "workspace_root", "profile_json", "present_fields_json"}
                & {row["column_name"] for row in columns})


def test_list_keeps_resident_and_workspace_paths_in_one_snapshot(future_creation_store, tmp_path, monkeypatch):
    """读取 Resident 时身份与 Workspace 路径来自同一快照，并发提交的新值下次读取才可见"""
    old_code, new_code = tmp_path / "before-code", tmp_path / "after-code"
    old_code.mkdir()
    new_code.mkdir()
    payload = _new_session_payload("Workspace snapshot before")
    payload["workspace_paths"] = [str(old_code)]
    record = resident_domain.register_resident(payload, "sample_admin")
    resident_id = record["resident_id"]
    workspace_id = next(binding["workspace_id"] for binding in record["workspace_bindings"]
                        if binding["path"] == str(old_code))
    catalog = resident_catalog.get_catalog()
    workspaces = get_workspace_store()
    original_read_paths = workspace_registration.registered_paths
    updated = []

    def commit_new_facts():
        try:
            def write(connection):
                connection.execute("UPDATE residents SET title=%s WHERE resident_id=%s",
                                   ("Workspace snapshot after", resident_id))
                workspaces.ensure(workspace_id, str(new_code), move=True, connection=connection)
            catalog.state_store.database.write(write)
            updated.append(True)
        except BaseException as error:
            updated.append(error)

    def paths_after_concurrent_commit(workspace_ids, *, connection=None, include_deleted=False):
        if not updated:
            worker = threading.Thread(target=commit_new_facts)
            worker.start()
            worker.join(timeout=5)
            assert not worker.is_alive(), "Concurrent test writer did not finish"
            assert updated == [True], updated
        assert connection is not None and include_deleted is True
        return original_read_paths(workspace_ids, connection=connection, include_deleted=include_deleted)

    monkeypatch.setattr(workspace_registration, "registered_paths", paths_after_concurrent_commit)
    loaded = catalog.get_many([resident_id])[0]
    assert loaded["title"] == "Workspace snapshot before"
    assert str(old_code) in loaded["workspace_paths"]
    later = catalog.get_many([resident_id])[0]
    assert later["title"] == "Workspace snapshot after"
    assert str(new_code) in later["workspace_paths"]


def test_workspace_handoff_uses_same_workspace_identity_v30(future_creation_store):
    """v30 布局下 fork 出的 Resident 挂载来源 Workspace 时沿用同一 Workspace ID"""
    from tests.support.resident_creation_test_support import exercise_workspace_handoff_binding
    exercise_workspace_handoff_binding(future_creation_store)


def test_waiting_workspace_projection_returns_snapshot_session_to_pool(future_creation_store, monkeypatch):
    """目录解析等待期间，另一个读取者可以用同一物理 PostgreSQL 会话读取身份。"""
    from concurrent.futures import ThreadPoolExecutor
    from management_common.postgres.database import PostgresDatabase
    from management_portal.society_service.state_store import LineageDataStore

    record = resident_domain.register_resident(_new_session_payload('Concurrent projection'), 'sample_admin')
    rid = record['resident_id']
    source = resident_catalog.get_catalog().state_store.database
    db = PostgresDatabase(source.dsn, schema=source.schema, min_size=1, max_size=1)
    store = LineageDataStore(db)
    entered, release = threading.Event(), threading.Event()
    pids = []
    read_paths = workspace_registration.registered_paths
    project = resident_workspace_storage.project_records

    def capture_pid(*args, connection, **kwargs):
        pids.append(connection.execute('SELECT pg_backend_pid()').fetchone()[0])
        return read_paths(*args, connection=connection, **kwargs)

    def paused(*args):
        entered.set()
        assert release.wait(10)
        return project(*args)

    def read_identity():
        with db.snapshot() as connection:
            return tuple(connection.execute(
                "SELECT title, (SELECT pid=pg_backend_pid() OR state='idle' "
                "FROM pg_stat_activity WHERE pid=%s) AS released "
                'FROM residents WHERE resident_id=%s', (pids[0], rid),
            ).fetchone())

    monkeypatch.setattr(workspace_registration, 'registered_paths', capture_pid)
    monkeypatch.setattr(resident_workspace_storage, 'project_records', paused)
    try:
        with ThreadPoolExecutor(max_workers=2) as workers:
            reading = workers.submit(store.resident_record, rid)
            try:
                assert entered.wait(5)
                title, released = workers.submit(read_identity).result(timeout=3)
                # The physical pool is shared. Its scheduler can select the
                # released backend (active here) or another idle backend.
                assert title == record['title'] and released is True
                assert not reading.done()
            finally:
                release.set()
            assert reading.result(timeout=5)['owned_workspace'] == record['owned_workspace']
    finally:
        db.close()


def test_registered_resident_projection_through_local_and_signed_society(future_creation_store,
                                                                       socket_rpc_authenticator):
    import socketserver
    from tempfile import TemporaryDirectory
    from threading import Thread
    from types import SimpleNamespace

    from management_portal.society_service import server
    from management_portal.society_service.transport import SocietyServiceClient

    record = resident_domain.register_resident(_new_session_payload("Workspace RPC read"), "sample_admin")
    rid = record["resident_id"]
    local = server.LocalSocietyService().resident
    catalog = resident_catalog.get_catalog()
    wid = record["owned_workspace_id"]

    class ReadServer(socketserver.UnixStreamServer):
        dispatch = server.SocietyServiceServer.dispatch
        _domain_call = server.SocietyServiceServer._domain_call

    with TemporaryDirectory() as directory, ReadServer(
        directory + "/society.sock", server._LineageRequestHandler
    ) as endpoint:
        endpoint.rpc_auth = socket_rpc_authenticator(endpoint.server_address)
        endpoint.read_pool = SimpleNamespace(workers=1, call=server._execute_read_domain_call)
        thread = Thread(target=endpoint.serve_forever, kwargs={"poll_interval": 0.01})
        thread.start()
        try:
            remote = SocietyServiceClient(endpoint.server_address).resident

            def assert_readable():
                for reader in (local, remote):
                    projection = reader.get_resident_resource_projection(rid)
                    assert projection["resident_id"] == rid
                    assert projection["title"] == record["title"]

            assert_readable()
            assert catalog.get(rid)["default_cwd"] == record["owned_workspace"]["path"]
            from management_common.state import deletions
            from management_common.state.notifications import generations
            workspaces = get_workspace_store()
            clock = generations(workspaces.database.dsn)
            token = clock.snapshot(f"{workspaces.database.schema}:workspace:{wid}")

            with catalog.state_store.database.transaction() as connection:
                row = connection.execute(
                    f"DELETE FROM {get_workspace_store().table} WHERE workspace_id=%s RETURNING title,owner_id",
                    (wid,),
                ).fetchone()
                deletions.record(connection, "workspace", wid, cause="historical-read-test",
                                 owner_id=row["owner_id"], title=row["title"], deleted_by="sample_admin")
            if token is not None:
                assert clock.wait(token, timeout=5)
            retired = catalog.get(rid)
            assert retired["owned_workspace"] == {"workspace_id": wid, "path": ""}
            assert retired["default_cwd"] == ""
            assert_readable()
        finally:
            endpoint.shutdown()
            thread.join()
