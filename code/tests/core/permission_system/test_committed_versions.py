"""Local read-after-commit and rollback alongside the shared PostgreSQL listener."""
import pytest

from management_common.portal.database import portal_database
from management_portal.permission_system.access.portal_access_control import PortalCredentialStore
from management_portal.permission_system.engine.store import Store
from management_portal.permission_system.versions import VersionReader


def test_password_changes_advance_account_revision_only_on_commit():
    credentials = PortalCredentialStore()
    original = credentials.state.revision()
    with pytest.raises(RuntimeError, match="rollback"):
        with credentials.state.transaction():
            credentials.set_password("credential-owner", "CredentialTest9!")
            assert credentials.state.revision() > original
            raise RuntimeError("rollback")
    assert credentials.state.revision() == original
    credentials.set_password("credential-owner", "CredentialTest9!")
    assert credentials.state.revision() > original
    assert "credential-owner" in credentials.usernames()


def test_permission_write_in_foreign_owner_transaction_advances_local_version_after_commit():
    store = Store()
    store.install()
    reader = VersionReader(store.database, "permission", store._read_versions)
    reader.get()
    before = reader.local.generation
    foreign_owner = portal_database(schema="portal_identity")
    with pytest.raises(ValueError, match="rollback"):
        with foreign_owner.transaction() as connection:
            store.bump(connection)
            assert reader.local.generation == before
            raise ValueError("rollback")
    assert reader.local.generation == before
    with foreign_owner.transaction() as connection:
        store.bump(connection)
        assert reader.local.generation == before
    assert reader.local.generation > before


def test_path_only_writes_refresh_warm_readers_without_waiting_for_listen(monkeypatch):
    from concurrent.futures import ThreadPoolExecutor

    from management_common.state.notifications import GenerationClock
    from management_portal.permission_system import versions

    # Keep a valid notification token without delivering NOTIFY. The local
    # post-commit guarantee must hold even if the listener thread is delayed.
    clock = GenerationClock()
    clock._healthy()
    monkeypatch.setattr(versions, "generations", lambda dsn: clock)
    store = Store()
    store.install()
    with store.transaction() as conn:
        store.place(conn, "P", "reader", ["group"])
        store.place(conn, "R", "item", ["parent-a"])
    reader = Store(store.database)
    version_reads = []
    read_versions = reader._read_versions

    def count_read():
        version_reads.append(None)
        return read_versions()

    monkeypatch.setattr(reader, "_read_versions", count_read)

    def path():
        return reader.snapshot("reader", ["item"]).resources.get("item")

    grant_version = store.version()
    with ThreadPoolExecutor(1) as thread:
        def observed():
            return thread.submit(path).result(timeout=5)

        assert observed() == ["parent-a", "item"]
        copy = reader.snapshot("reader", ["item"])
        copy.principal.clear()
        copy.resources["item"].clear()
        copy.resources.clear()
        assert observed() == ["parent-a", "item"]
        assert reader.snapshot("reader", ["item"]).principal == ["group", "reader"]
        assert len(version_reads) == 1
        with pytest.raises(ValueError, match="rollback"):
            with store.transaction() as conn:
                store.place(conn, "R", "item", ["parent-b"])
                assert path() == ["parent-b", "item"]
                assert observed() == ["parent-a", "item"]
                raise ValueError("rollback")
        assert observed() == ["parent-a", "item"]
        assert len(version_reads) == 1
        foreign = portal_database(schema="portal_identity")
        with foreign.transaction() as conn:
            store.place(conn, "R", "item", ["parent-c"])
            assert observed() == ["parent-a", "item"]
        assert observed() == ["parent-c", "item"]
        assert len(version_reads) == 2
        with store.transaction() as conn:
            store.update_nodes(conn, [("R", "item", "parent-d", "", ["parent-d", "item"])])
        assert observed() == ["parent-d", "item"]
        with store.transaction() as conn:
            store.remove(conn, "R", "item")
        assert observed() is None
        with store.transaction() as conn:
            store.insert_nodes(conn, [("R", "item", "parent-e", "", ["parent-e", "item"])])
        assert observed() == ["parent-e", "item"]
        scoped = reader.scoped("copy")
        assert scoped.snapshot("reader", ["item"]).resources == {}
        with store.transaction() as conn:
            store.copy_to(conn, "copy")
        assert scoped.snapshot("reader", ["item"]).resources["item"] == ["parent-e", "item"]
        with store.transaction() as conn:
            scoped.drop(conn)
        assert scoped.snapshot("reader", ["item"]).resources == {}
        with store.transaction() as conn:
            store.delete_nodes(conn, [("R", "item")])
        assert observed() is None
    assert store.version() == grant_version


def _move_in_separate_process(dsn, schema, parent, commit):
    from contextlib import closing, nullcontext
    from management_common.postgres.database import PostgresDatabase

    with closing(PostgresDatabase(dsn, schema=schema)) as db:
        store = Store(db)
        with nullcontext() if commit else pytest.raises(RuntimeError, match="discard remote move"):
            with store.transaction() as conn:
                store.place(conn, "R", "remote-item", [parent])
                path = store.snapshot("reader", ["remote-item"]).resources["remote-item"]
                if not commit:
                    raise RuntimeError("discard remote move")
        return path


def test_remote_path_change_refreshes_after_committed_postgres_notification():
    import multiprocessing
    from concurrent.futures import ProcessPoolExecutor
    from time import monotonic, sleep
    from management_common.runtime_configuration import bind_configuration, configuration
    from management_common.state.notifications import generations

    store = Store()
    store.install()
    db = store.database
    clock = generations(db.dsn)
    key = f"{db.schema}:permission:*"
    end = monotonic() + 5
    while clock.snapshot(key) is None and monotonic() < end:
        sleep(0.01)
    initial = clock.snapshot(key)
    assert initial is not None
    with store.transaction() as conn:
        store.place(conn, "R", "remote-item", ["parent-a"])
    assert clock.wait(initial, timeout=5)
    with ProcessPoolExecutor(1, mp_context=multiprocessing.get_context("spawn"),
                             initializer=bind_configuration, initargs=(configuration(),)) as worker:
        def move(parent, commit):
            return worker.submit(_move_in_separate_process, db.dsn, db.schema, parent, commit).result(timeout=15)

        def path():
            return store.snapshot("reader", ["remote-item"]).resources["remote-item"]

        assert path() == ["parent-a", "remote-item"]
        token = clock.snapshot(key)
        assert token is not None
        assert move("parent-b", False) == ["parent-b", "remote-item"]
        assert clock.current(token)
        assert path() == ["parent-a", "remote-item"]
        assert move("parent-c", True) == ["parent-c", "remote-item"]
        assert clock.wait(token, timeout=5)
        assert path() == ["parent-c", "remote-item"]


def test_listener_outage_rechecks_committed_path_version(monkeypatch):
    from management_common.state.notifications import GenerationClock
    from management_portal.permission_system import versions

    clock = GenerationClock()
    clock._healthy()
    monkeypatch.setattr(versions, "generations", lambda dsn: clock)
    store = Store()
    store.install()
    with store.transaction() as conn:
        store.place(conn, "R", "offline-item", ["parent-a"])

    def path():
        return store.snapshot("reader", ["offline-item"]).resources["offline-item"]

    assert path() == ["parent-a", "offline-item"]
    # A SQL writer exercises the real path_version trigger independently of
    # the Python callback. The listener is unavailable for both commits.
    clock._reset()
    for parent in ("parent-b", "parent-c"):
        with store.transaction() as conn:
            store.execute(conn, "UPDATE {s}.scheme_nodes SET parent=%s,path=%s "
                                "WHERE scheme_id=%s AND tree='R' AND id='offline-item'",
                          (parent, [parent, "offline-item"], store.scheme_id))
        assert path() == [parent, "offline-item"]


def test_custom_scheme_revision_reloads_after_creation_and_removal(monkeypatch):
    from management_common.state.notifications import GenerationClock
    from management_portal.permission_system import versions
    from management_portal.permission_system.scheme.repository import Schemes

    clock = GenerationClock()
    clock._healthy()
    monkeypatch.setattr(versions, "generations", lambda dsn: clock)
    store = Store()
    store.install()
    schemas = Schemes(store)
    document = schemas.get("default")["rules"]
    document["scheme_id"] = "cache_test"
    reader = store.scoped("cache_test")
    with store.transaction() as conn:
        store.place(conn, "R", "scheme-cache-anchor", ["anchor"])
    assert reader.snapshot("reader", []).scheme_version == 0
    schemas.create(document, actor="test")
    assert reader.snapshot("reader", []).scheme_version == 1
    schemas.delete("cache_test", expected_version=1)
    assert reader.snapshot("reader", []).scheme_version == 0
