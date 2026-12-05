"""Generation-bound Resource cleanup and offline retirement use the same owners."""
from types import SimpleNamespace

import psycopg
import pytest
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from management_common.portal.database import portal_database_url
from management_common.state import deletions
from management_common.state.registry import physical_name
from management_common.tasks import store
from management_portal.resources.creation import creation_operation_key
from management_portal.resources.registry_store import get_registry_store
from management_portal.resources.service import ResourceService
from scripts.migrations import plan211_resource_cleanup as migration

DEAD = 'resident_097654321abc'
LIVE = 'resident_097654321abd'
PROJECT = 'RetiredExample'


def seed(conn):
    creations = physical_name(migration.CREATED)
    for rid in (DEAD, LIVE, PROJECT):
        conn.execute(f"""INSERT INTO {creations}(operation_id,resource_id,actor,payload,scope_id,
            artifacts,completed,cleanup_complete) VALUES (%s,%s,'creator','{{}}','','[]',true,true)""",
                     (creation_operation_key('creator', rid), rid))
    auth = physical_name(migration.AUTHORIZED)
    for rid in (DEAD, LIVE):
        conn.execute(f"""INSERT INTO {auth}(resident_id,message_id,a_node,r_node,authorization_id,
            scheme_id,credential_id,issuer,source_digest,source_resident_id,bound_input_message_id,execution_id)
            VALUES (%s,'msg','@viewer','target','request','scheme',%s,'issuer','source',%s,'msg','exec')""",
                     (rid, 'receipt-' + rid, DEAD))
    for table, collection in ((migration.DESCRIPTORS, 'resident'), (migration.SOURCES, 'domain_live_sources')):
        conn.execute(f"""INSERT INTO {physical_name(table)}(collection,document_id,revision,document_json)
            VALUES (%s,%s,1,%s)""", (collection, DEAD, Jsonb({'resource_id': DEAD})))
    for kind, rid in (('project', PROJECT), ('resident', DEAD)):
        deletions.record(conn, kind, rid, cause='deleted-' + rid, deleted_by='owner')


def assert_clean(conn):
    for table, key in ((migration.CREATED, 'resource_id'), (migration.AUTHORIZED, 'resident_id')):
        rows = conn.execute(f'SELECT {key} AS id FROM {physical_name(table)} WHERE {key}=ANY(%s)',
                            ([DEAD, LIVE, PROJECT],)).fetchall()
        assert [row['id'] for row in rows] == [LIVE]
    for table in (migration.DESCRIPTORS, migration.SOURCES):
        assert not conn.execute(f'SELECT 1 FROM {physical_name(table)} WHERE document_id=%s', (DEAD,)).fetchone()
    job = store.read_task(conn, 'resource-creation', creation_operation_key('creator', DEAD))
    assert job['result_ref'] == {'retired': True, 'deletion_cause': 'deleted-' + DEAD}
    assert (job['actor'], job['subject'], job['state']) == ('creator', DEAD, 'succeeded')


def test_reviewed_source_commit_replay_and_wrong_target(isolated_portal_case):
    with isolated_portal_case(), psycopg.connect(portal_database_url(), row_factory=dict_row) as conn:
        database = conn.info.dbname
        with conn.transaction():
            seed(conn)
        def run(mode, reviewed=None):
            with conn.transaction():
                return migration.run(conn, mode, database, reviewed)
        initial = run('dry-run')
        with pytest.raises(ValueError, match='Unresolved creation'), conn.transaction():
            conn.execute(f"UPDATE {physical_name(migration.CREATED)} SET operation_id='unknown' WHERE resource_id=%s",
                         (PROJECT,))
            migration.inspect(conn)
        assert initial['counts'] == {migration.CREATED: 2, migration.AUTHORIZED: 1,
                                     migration.DESCRIPTORS: 1, migration.SOURCES: 1}
        knowledge = 'thinking_097654321abc'
        with get_registry_store().writer('knowledge') as writer:
            writer.put('knowledge', knowledge, {'id': knowledge})
        with pytest.raises(ValueError, match='Conflicting deletion'), conn.transaction():
            conn.execute(f"UPDATE {physical_name(migration.CREATED)} SET resource_id=%s WHERE resource_id=%s",
                         (knowledge, PROJECT))
            deletions.record(conn, 'thinking', knowledge, cause='conflict', deleted_by='owner')
            migration.inspect(conn)
        with pytest.raises(ValueError, match='identity differs'):
            run('apply', {**initial, 'identity': {}})
        with conn.transaction():
            conn.execute(f"UPDATE {physical_name(migration.CREATED)} SET payload=%s WHERE resource_id=%s",
                         (Jsonb({'new': 'version'}), PROJECT))
        with pytest.raises(ValueError, match='versions changed'):
            run('apply', initial)
        current = run('dry-run')
        assert run('apply', current)['verified']
        assert run('verify', current)['verified']
        assert run('apply', current)['verified']
        assert_clean(conn)
        project = store.read_task(conn, 'resource-creation', creation_operation_key('creator', PROJECT))
        assert project['result_ref']['creation']['payload'] == {'new': 'version'}
        conn.commit()
        with conn.transaction():
            conn.execute(f"UPDATE {physical_name(migration.DELETED)} SET cause='later' WHERE resource_id=%s",
                         (PROJECT,))
        with pytest.raises(ValueError, match="generations changed"):
            run('verify', current)


def test_remote_cleanup_checks_generation_and_preserves_source_resident(isolated_portal_case):
    with isolated_portal_case():
        registry = get_registry_store()
        index = SimpleNamespace(project_unregistered=lambda kind, rid, guard: None)
        service = ResourceService(index_provider=lambda: index)
        with registry.database.transaction() as conn:
            seed(conn)
        kind = 'deletion-cleanup.resource'
        for cause in ('superseded', 'deleted-' + DEAD, 'deleted-' + PROJECT):
            target = PROJECT if cause.endswith(PROJECT) else DEAD
            with registry.database.transaction() as conn:
                deletions.enqueue_cleanup(conn, 'ResourceService', cause, objects=[
                    {'kind': 'project' if target == PROJECT else 'resident', 'resource_id': target}],
                    actor='owner', subject=target)
                job = store.claim_one(conn, 'worker', kind, cause, owner_service='ResourceService', lease_seconds=60)
            result = service.cleanup_deleted_resources(cause, kind=kind, attempt=job['attempts'], actor='resource-service')
            assert result['processed'] == int(cause != 'superseded')
            with registry.database.transaction() as conn:
                if cause == 'superseded':
                    assert conn.execute(f"SELECT 1 FROM {physical_name(migration.CREATED)} WHERE resource_id=%s",
                                        (DEAD,)).fetchone()
                assert store.finish(conn, job)
        with registry.database.read() as conn:
            assert_clean(conn)


def test_active_creation_writer_keeps_original_rows_until_retry(isolated_portal_case):
    from management_portal.resources.creation import _creation_lock_key, retire_deleted_creation

    with isolated_portal_case(), psycopg.connect(portal_database_url(), row_factory=dict_row) as conn:
        with conn.transaction():
            seed(conn)
        with psycopg.connect(portal_database_url(), autocommit=True) as writer:
            writer.execute("SELECT pg_advisory_lock(%s)", (_creation_lock_key(creation_operation_key('creator', DEAD)),))
            with pytest.raises(RuntimeError, match="writer is active"), conn.transaction():
                deletions._lock(conn, DEAD)
                retire_deleted_creation(conn, 'resident', DEAD, 'deleted-' + DEAD)
        with conn.transaction():
            row = conn.execute(f"SELECT actor FROM {physical_name(migration.CREATED)} WHERE resource_id=%s",
                               (DEAD,)).fetchone()
            assert row['actor'] == 'creator'
            assert not store.read_task(conn, 'resource-creation', creation_operation_key('creator', DEAD))
            deletions._lock(conn, DEAD)
            retire_deleted_creation(conn, 'resident', DEAD, 'deleted-' + DEAD)
            job = store.read_task(conn, 'resource-creation', creation_operation_key('creator', DEAD))
            assert job['result_ref'] == {'retired': True, 'deletion_cause': 'deleted-' + DEAD}


def test_state_inventory_tracks_typed_knowledge_and_article_creations():
    from management_common.knowledge.resource_types import KNOWLEDGE_TYPES
    from management_portal.features.article.state_inventory import STATE as article
    from management_portal.resources.state_inventory import CREATIONS, STATE

    tracked = {obj.kind for obj in (*STATE.objects, *article.objects) if CREATIONS in obj.derived}
    assert {'article', 'workspace', 'paper', 'project', *KNOWLEDGE_TYPES} <= tracked


def test_society_declares_creation_and_recipient_owned_rows():
    from management_common.state.registry import DerivedRows
    from management_portal.resources.state_inventory import CREATIONS
    from management_portal.society_service.state_inventory import STATE

    owners = {obj.kind: obj.derived for obj in STATE.objects}
    for kind in ('resident', 'lineage', 'family'):
        assert CREATIONS in owners[kind]
    assert [rule for rule in owners['resident'] if rule.table == 'permission.user_authorizations'] == [
        DerivedRows('permission.user_authorizations', 'resident_id')
    ]
