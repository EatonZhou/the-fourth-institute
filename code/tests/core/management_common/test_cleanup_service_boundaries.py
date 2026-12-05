"""Deletion steps across a signed service socket and independently permissioned databases."""

from contextlib import contextmanager
from dataclasses import replace
from multiprocessing import get_context
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4
import socketserver
import tempfile

import psycopg
from psycopg import sql
from psycopg.conninfo import make_conninfo
import pytest

from management_common.portal.database import portal_database, _database_schema
from management_common.runtime_configuration import using_configuration
from management_common.state import cleanup_rpc, deletions
from management_common.tasks import store
from management_common.tasks.attempts import attempt_scope
from management_portal.hatg.kernel import register_kernel
from management_portal.hatg.store import ExecutionStore
pytest_plugins = ["tests.support.feature_storage_installation_support"]

RID = "resident_000000000001"
EDGE = "edge_000000000001"


def register_receipts(service):
    from management_portal.hatg.receipt_schema import SERVICE_SCHEMAS

    db = portal_database(schema=SERVICE_SCHEMAS[service])
    register_kernel(
        SimpleNamespace(
            owner="lineage" if service == "society" else service,
            store=ExecutionStore(db),
        )
    )


def socket_worker(config, pipe):
    from management_common.rpc_auth import RpcAuthenticator
    from contextlib import ExitStack
    from functools import partial

    service = "web" if config.component == "dev-web" else config.component
    with using_configuration(config), ExitStack() as fixture:
        register_receipts(service)
        if service == "execution":
            from management_portal.execution.service import (
                _ExecutionRequestHandler as handler,
            )
        elif service == "web":
            from management_portal.web.web_instruction_server import _Handler as handler
        elif service == "society":
            from management_portal.society_service.server import (
                _LineageRequestHandler as handler,
            )
            from management_portal.society_service import (
                principal_hierarchy_domain as ama,
            )

            # The User fixture owns no Lineage. Keep the actual deleted-identity check and principal lock.
            fixture.enter_context(
                patch.object(
                    ama.lineage_aggregate,
                    "lineage_catalog_store",
                    return_value=SimpleNamespace(listing_records=lambda: []),
                )
            )
        else:
            from management_portal.resources.server import (
                _ResourceRequestHandler as handler,
                ResourceServiceServer,
            )
            from management_portal.resources.service import ResourceService
            from management_portal.resources import runtime as resources
            from management_common.resource.identity import get_resource_type_registry

            local = ResourceService.__new__(ResourceService)
            local._identity = get_resource_type_registry()
            fixture.enter_context(patch.object(resources, "_SERVICE", local))
        path = config.service_socket(service)
        with socketserver.UnixStreamServer(str(path), handler) as server:
            server.rpc_auth = RpcAuthenticator(path)
            if service == "resource":
                server.service = local
                server._rpc_auth_required = True
                server._rpc_signing_key = server.rpc_auth.key
                server.authenticate = partial(
                    ResourceServiceServer.authenticate, server
                )
                server.dispatch = partial(ResourceServiceServer.dispatch, server)
            pipe.send("ready")
            server.timeout = 0.05
            while not pipe.poll():
                server.handle_request()


@contextmanager
def serving(config):
    context = get_context("spawn")
    parent, child = context.Pipe()
    worker = context.Process(target=socket_worker, args=(config, child))
    worker.start()
    try:
        assert parent.poll(15) and parent.recv() == "ready"
        yield
    finally:
        parent.send("stop")
        worker.join(10)
        if worker.is_alive():
            worker.terminate()
            worker.join()
        child.close()
        parent.close()


def claim(owner):
    kind = "deletion-cleanup." + deletions.SERVICES[owner]
    with store.database().transaction() as c:
        return store.claim(
            c,
            "worker",
            [kind],
            expired=False,
            owner_service=owner,
            limit=1,
            lease_seconds=120,
        )[0]


def run(job):
    with attempt_scope(job):
        deletions.run_cleanup(job["task_id"], job["payload"])


def retry(job):
    with store.database().transaction() as c:
        assert store.finish(c, job, delay=0.001, error="retry")
        c.execute(
            f"UPDATE {store.schema()}.tasks SET next_attempt_at=now() WHERE task_id=%s",
            (job["task_id"],),
        )
    return claim(job["owner_service"])


def owned_role(conn, name, *, writable, readable):
    role = name + uuid4().hex[:10]
    conn.execute(sql.SQL("CREATE ROLE {} LOGIN").format(sql.Identifier(role)))
    for schema in set(writable) | set(readable):
        ns, who = sql.Identifier(_database_schema(schema)), sql.Identifier(role)
        conn.execute(sql.SQL("GRANT USAGE ON SCHEMA {} TO {}").format(ns, who))
        privileges = (
            sql.SQL("SELECT,INSERT,UPDATE,DELETE")
            if schema in writable
            else sql.SQL("SELECT")
        )
        conn.execute(
            sql.SQL("GRANT {} ON ALL TABLES IN SCHEMA {} TO {}").format(
                privileges, ns, who
            )
        )
    return role


def install_receipts(*schemas):
    for schema in schemas:
        ExecutionStore(portal_database(schema=schema)).install()


def test_society_execution_failure_then_lost_reply(configured, monkeypatch):
    store.install()
    install_receipts("society", "execution_instructions")
    with portal_database(schema="resource_registry").install_schema() as c:
        deletions.initialize(c)
    with portal_database(schema="society").transaction() as c:
        for table in ("wire_delivery_budgets", "wire_delivery_receipts"):
            c.execute(f"CREATE TABLE {table}(lineage_id text, wire_id text)")
            c.execute(f"INSERT INTO {table} VALUES ('home',%s)", (EDGE,))
    with portal_database(schema="execution_runtime").install_schema() as c:
        c.execute("CREATE TABLE execution_actor_dispatch_state(actor text)")
        c.execute("CREATE TABLE execution_store_meta(key text)")
        c.execute("INSERT INTO execution_actor_dispatch_state VALUES (%s)", (RID,))
    with portal_database(schema="agent").install_schema() as c:
        c.execute("CREATE TABLE provider_bindings(binding_id text)")
        c.execute("INSERT INTO provider_bindings VALUES (%s)", ("resident:" + RID,))
    with psycopg.connect(configured.database_url, autocommit=True) as admin:
        society = owned_role(
            admin,
            "soc",
            writable=("society", "business_tasks", "resource_registry"),
            readable=(),
        )
        execution = owned_role(
            admin,
            "exe",
            writable=("execution_runtime", "execution_instructions", "agent"),
            readable=("business_tasks", "resource_registry"),
        )
        # Fail inside the real Execution callback after an earlier DELETE.
        admin.execute(
            sql.SQL("REVOKE DELETE ON {}.provider_bindings FROM {}").format(
                sql.Identifier(_database_schema("agent")), sql.Identifier(execution)
            )
        )
        with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
            path = Path(tmp) / "execution.sock"
            common = replace(
                configured,
                socket_paths=(("execution", path),),
                signing_key_path=Path(tmp) / "key",
            )
            sender = replace(
                common,
                component="society",
                database_url=make_conninfo(common.database_url, user=society),
            )
            receiver = replace(
                common,
                component="execution",
                database_url=make_conninfo(common.database_url, user=execution),
            )
            with serving(receiver), using_configuration(sender):
                register_receipts("society")
                # This installation declares two participant services; only the local callback is needed here.
                routes = {
                    k: v
                    for k, v in deletions.cleanup_routes().items()
                    if k in ("SocietyService:edge", "execution:resident")
                }
                monkeypatch.setattr(deletions, "cleanup_routes", lambda: routes)
                from management_portal.society_service import state_store

                db = portal_database(schema="society")
                monkeypatch.setattr(
                    state_store,
                    "get_lineage_data_store",
                    lambda: SimpleNamespace(database=db),
                )
                with db.transaction() as c:
                    for kind, rid in (("resident", RID), ("edge", EDGE)):
                        deletions.record(
                            c,
                            kind,
                            rid,
                            cause="remove",
                            deleted_by="owner",
                            parent_id="home",
                        )
                    deletions.enqueue_cleanup(
                        c,
                        "SocietyService",
                        "remove",
                        objects=[
                            dict(kind="resident", resource_id=RID),
                            dict(kind="edge", resource_id=EDGE),
                        ],
                        actor="owner",
                        subject=RID,
                    )
                routes.pop(
                    "execution:resident"
                )  # The leased worker has no Execution callback or manifest.
                job = claim("SocietyService")
                with pytest.raises(Exception, match="out of order"):
                    cleanup_rpc.dispatch(job, "execution:resident", "ExecutionService")
                with pytest.raises(Exception, match="permission denied"):
                    run(job)
                with db.transaction() as c:
                    assert store.read_task(c, job["kind"], "remove")["progress"][
                        "completed"
                    ] == ["SocietyService:edge"]
                    assert not c.execute(
                        "SELECT * FROM wire_delivery_budgets"
                    ).fetchall()
                    c.execute(
                        "INSERT INTO wire_delivery_budgets VALUES ('home',%s)", (EDGE,)
                    )

                def external_count(schema, table):
                    return admin.execute(
                        sql.SQL("SELECT count(*) FROM {}.{}").format(
                            sql.Identifier(_database_schema(schema)),
                            sql.Identifier(table),
                        )
                    ).fetchone()[0]

                assert (
                    external_count(
                        "execution_runtime", "execution_actor_dispatch_state"
                    )
                    == 1
                )
                admin.execute(
                    sql.SQL("GRANT DELETE ON {}.provider_bindings TO {}").format(
                        sql.Identifier(_database_schema("agent")),
                        sql.Identifier(execution),
                    )
                )
                next_job = retry(job)
                with db.transaction() as c:
                    c.execute(
                        f"UPDATE {deletions.table()} SET cause='other' WHERE kind='resident'"
                    )
                with pytest.raises(Exception, match="marker does not match"):
                    cleanup_rpc.dispatch(
                        next_job, "execution:resident", "ExecutionService"
                    )
                with db.transaction() as c:
                    c.execute(
                        f"UPDATE {deletions.table()} SET cause='remove' WHERE kind='resident'"
                    )
                with pytest.raises(Exception, match="live task generation"):
                    cleanup_rpc.dispatch(job, "execution:resident", "ExecutionService")
                from management_common.service_rpc import exchange

                with pytest.raises(Exception, match="live task generation"):
                    exchange(
                        "execution",
                        (path,),
                        cleanup_rpc.METHOD,
                        dict(
                            cause="remove",
                            kind=job["kind"],
                            attempt=next_job["attempts"],
                            step="execution:resident",
                        ),
                        actor="web-service",
                        timeout=5,
                        restart_wait=0,
                    )

                def lose_reply(*args, **kwargs):
                    exchange(*args, **kwargs)
                    raise ConnectionError("lost committed reply")

                with (
                    patch.object(cleanup_rpc, "exchange", lose_reply),
                    pytest.raises(ConnectionError),
                ):
                    run(next_job)
                assert external_count("agent", "provider_bindings") == 0
                assert (
                    external_count(
                        "execution_runtime", "execution_actor_dispatch_state"
                    )
                    == 0
                )
                admin.execute(
                    sql.SQL("INSERT INTO {}.provider_bindings VALUES (%s)").format(
                        sql.Identifier(_database_schema("agent"))
                    ),
                    ("resident:" + RID,),
                )
                final = retry(next_job)
                run(final)
                assert external_count("agent", "provider_bindings") == 1
                assert external_count("society", "wire_delivery_budgets") == 1
                with db.transaction() as c:
                    done = store.read_task(c, job["kind"], "remove")["progress"][
                        "completed"
                    ]
                    assert done == ["SocietyService:edge", "execution:resident"]
                    assert store.finish(c, final)


@pytest.mark.parametrize("telepus_installed", [False, True])
def test_delete_user_uses_installed_owners(configured, monkeypatch, telepus_installed):
    from management_portal.features import registry
    from management_portal.features.telepus import contacts_store
    from management_portal.identity import avatar_database, presentation_store
    from management_portal.permission_system.access import (
        access_audit_store,
        identity_store,
    )
    from management_portal.permission_system.access.portal_access_control import (
        PortalAccessStore,
    )
    from management_portal import permission_system
    from management_common.directory.cleanup_store import get_directory_cleanup_store
    from management_common.directory.retention import RetentionStore
    from management_common.state import reads
    import management_portal.permission_system.runtime_ports as ports

    user = "cleanup-user"
    store.install()
    install_receipts("web_instructions", "resource_instructions", "society")
    identity_store.install()
    access_audit_store.install()
    with portal_database(schema="resource_registry").install_schema() as c:
        deletions.initialize(c)
    get_directory_cleanup_store().install()
    RetentionStore().install()
    reads.database().install()
    avatar_database.install()
    presentation_store.install()
    if telepus_installed:
        from management_portal.features.telepus import postgres as telepus_postgres

        deployment_setting = telepus_postgres.setting
        monkeypatch.setattr(
            telepus_postgres,
            "setting",
            lambda name: (
                _database_schema("telepus")
                if name == "database_schema"
                else deployment_setting(name)
            ),
        )
        contacts_store.install()
        with contacts_store.database().transaction() as c:
            c.execute(
                "INSERT INTO telegram_contacts VALUES ('fixture','Fixture',%s)", (user,)
            )
    else:
        monkeypatch.setattr(
            registry,
            "FEATURES",
            tuple(f for f in registry.FEATURES if f.key != "telepus"),
        )
    registry.contributions.cache_clear()
    # Isolate authorization-tree and retained-path projections from user credential and cleanup tests.
    monkeypatch.setattr(permission_system, "sync_user", lambda *a, **kw: None)
    monkeypatch.setattr(
        ports,
        "resource_facts",
        lambda: SimpleNamespace(registered_paths=lambda **kw: []),
    )
    with (
        tempfile.TemporaryDirectory(dir="/tmp") as tmp,
        psycopg.connect(configured.database_url, autocommit=True) as admin,
    ):
        common = replace(
            configured,
            socket_paths=tuple(
                (k, Path(tmp) / (k + ".sock")) for k in ("society", "resource")
            ),
            signing_key_path=Path(tmp) / "key",
        )
        society = owned_role(
            admin,
            "soc",
            writable=("society",),
            readable=("resource_registry", "business_tasks", "portal_identity"),
        )
        resource = owned_role(
            admin,
            "res",
            writable=("resource_instructions",),
            readable=("resource_registry", "business_tasks"),
        )
        with (
            serving(
                replace(
                    common,
                    component="society",
                    database_url=make_conninfo(common.database_url, user=society),
                )
            ),
            serving(
                replace(
                    common,
                    component="resource",
                    database_url=make_conninfo(common.database_url, user=resource),
                )
            ),
            using_configuration(replace(common, component="web")),
        ):
            register_receipts("web")
            users = PortalAccessStore()
            users.upsert_user(user, actor="owner")
            presentation_store.update_preferences(user, lambda _: {"flag": True})
            presentation_store.set_favorite(user, "sample", "id", True)
            with reads.database().transaction() as c:
                reads.set_position(c, user, "wall:sample", 42)
                reads.set_position(c, "other", "wall:sample", 7)
            users.delete_user(user, actor="owner")
            job = claim("Web")
            steps = [
                "SocietyService:user",
                "reading:user",
                "resource:*",
                *(["telepus:user"] if telepus_installed else []),
                "web:user",
            ]
            assert job["payload"]["steps"] == steps and users.is_deleted(user)
            writable = [
                "web_instructions",
                "business_tasks",
                "portal_ui",
                "portal_avatars",
            ]
            if telepus_installed:
                writable.append("telepus")
            web = owned_role(
                admin, "web", writable=writable, readable=("resource_registry",)
            )
            with using_configuration(
                replace(
                    common,
                    component="web",
                    database_url=make_conninfo(common.database_url, user=web),
                )
            ):
                from management_portal.web import web_accounts

                monkeypatch.setattr(
                    web_accounts, "_PORTAL_USER_UPLOAD_ROOTS", (Path(tmp) / "uploads",)
                )
                register_receipts("web")
                if not telepus_installed:
                    favorites = sql.Identifier(
                        _database_schema("portal_ui"), "favorites"
                    )
                    admin.execute(
                        sql.SQL("REVOKE DELETE ON {} FROM {}").format(
                            favorites, sql.Identifier(web)
                        )
                    )
                    with pytest.raises(psycopg.errors.InsufficientPrivilege):
                        run(job)
                    assert presentation_store.preferences(user) == {"flag": True}
                    with store.database().transaction() as c:
                        assert (
                            store.read_task(c, job["kind"], job["task_id"])["progress"][
                                "completed"
                            ]
                            == steps[:-1]
                        )
                    admin.execute(
                        sql.SQL("GRANT DELETE ON {} TO {}").format(
                            favorites, sql.Identifier(web)
                        )
                    )
                    job = retry(job)
                run(job)
            with store.database().transaction() as c:
                assert (
                    store.read_task(c, job["kind"], job["task_id"])["progress"][
                        "completed"
                    ]
                    == steps
                )
                assert store.finish(c, job)
            assert presentation_store.preferences(user) == {}
            assert presentation_store.favorite_ids(user, "sample") == []
            with reads.database().read() as c:
                assert reads.get_position(c, user, "wall:sample") is None
                assert reads.get_position(c, "other", "wall:sample") == 7
            if telepus_installed:
                with contacts_store.database().read() as c:
                    assert not contacts_store.contacts(c)
            assert not users.is_configured(user)
            for schema in ("society", "resource_instructions", "web_instructions"):
                assert admin.execute(
                    sql.SQL(
                        "SELECT 1 FROM {}.instruction_executions WHERE "
                        "instruction='ApplyDeletionCleanup' AND status='committed'"
                    ).format(sql.Identifier(_database_schema(schema)))
                ).fetchone()
    registry.contributions.cache_clear()


def test_cascade_and_pending_route_migration(configured):
    from psycopg.rows import dict_row
    from management_portal.resources.directory.registrations import record_removal
    from scripts.migrations.state_cutover_resource import _freeze_cleanup_routes

    store.install()
    db = portal_database(schema="resource_registry")
    with db.install_schema() as c:
        deletions.initialize(c)
    with deletions.operation("SocietyService", "cascade"), db.transaction() as c:
        record_removal(c, "edge", EDGE, actor="owner")
        record_removal(c, "resident", RID, actor="owner")
        job = store.read_task(c, "deletion-cleanup.society", "cascade")
        assert job["payload"]["routes"] == deletions.routes_for(["edge", "resident"])
        assert job["payload"]["steps"] == sorted(job["payload"]["routes"])
    with db.transaction() as c:
        deletions.enqueue_cleanup(
            c,
            "Web",
            "partial",
            objects=[dict(kind="user", resource_id="test")],
            actor="owner",
            subject="test",
        )
        c.execute(f"""UPDATE {store.schema()}.tasks SET payload=jsonb_set(payload-'routes','{{steps}}','["web:user"]'),
                      progress='{{"completed":["web:user"]}}' WHERE task_id='partial'""")
    with psycopg.connect(configured.database_url, row_factory=dict_row) as connection:
        with connection.cursor() as c:
            _freeze_cleanup_routes(c)
            _freeze_cleanup_routes(c)
        connection.commit()
    with db.read_current() as c:
        job = store.read_task(c, "deletion-cleanup.web", "partial")
        assert job["payload"]["routes"] == deletions.routes_for(["user"])
        assert job["progress"] == {"completed": ["web:user"]}


@pytest.mark.parametrize("component", ["web", "dev-web"])
def test_remote_web_cleans_resident_tokens_and_reading(configured, monkeypatch, component):
    from management_common.state import reads

    store.install()
    install_receipts("web_instructions")
    reads.database().install()
    with portal_database(schema="portal_identity").install_schema() as c:
        from management_portal.identity.agent_token_auth import TOKEN_DDL
        c.executescript(TOKEN_DDL)
        c.execute("INSERT INTO agent_tokens(agent_id,token_lookup) VALUES (%s,'')", (RID,))
    with portal_database(schema="resource_registry").install_schema() as c:
        deletions.initialize(c)
        deletions.record(c, "resident", RID, cause="retire", deleted_by="owner")
        web_routes = {
            k: v
            for k, v in deletions.cleanup_routes().items()
            if v.service == "Web" and v.kind == "resident"
        }
        monkeypatch.setattr(deletions, "cleanup_routes", lambda: web_routes)
        deletions.enqueue_cleanup(
            c,
            "SocietyService",
            "retire",
            objects=[dict(kind="resident", resource_id=RID)],
            actor="owner",
            subject=RID,
        )
    with reads.database().transaction() as c:
        for actor, key in (
            (RID, "resident:other"),
            ("reader", "resident:" + RID),
            ("reader", "resident:other"),
        ):
            reads.lock_data(c, actor, key)
    with (
        psycopg.connect(configured.database_url, autocommit=True) as admin,
        tempfile.TemporaryDirectory(dir="/tmp") as tmp,
    ):
        web = owned_role(
            admin,
            "web",
            writable=("web_instructions", "portal_ui", "portal_identity"),
            readable=("business_tasks", "resource_registry"),
        )
        common = replace(
            configured,
            socket_paths=(("web", Path(tmp) / "web.sock"),),
            signing_key_path=Path(tmp) / "key",
        )
        with (
            serving(
                replace(
                    common,
                    component=component,
                    database_url=make_conninfo(common.database_url, user=web),
                )
            ),
            using_configuration(replace(common, component="society")),
        ):
            job = claim("SocietyService")
            run(job)
            with store.database().transaction() as c:
                assert store.read_task(c, job["kind"], "retire")["progress"][
                    "completed"
                ] == ["identity:resident", "reading:resident"]
            with portal_database(schema="portal_identity").read_current() as c:
                assert not c.execute("SELECT 1 FROM agent_tokens").fetchone()
            with reads.database().read() as c:
                assert [
                    (r["actor"], r["conversation_key"])
                    for r in c.execute(
                        "SELECT actor,conversation_key FROM conversation_states"
                    )
                ] == [("reader", "resident:other")]
