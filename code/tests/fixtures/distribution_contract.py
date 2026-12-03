"""Small declared distribution scenario, materialized by current schema owners.

This is test input, not a shipped seed or a captured instance export. Four Fork
modes, two Family facades, an observer, a timer and a system event exercise the
historical restore contracts without depending on a developer's private graph.
"""
from dataclasses import replace
from functools import lru_cache
from pathlib import Path
import json
import subprocess


def owner_schema(dsn):
    from management_common.runtime_configuration import configuration, using_configuration
    from tests.support.runtime_owner_support import reset_process_owners
    # Registry is a process singleton: never reuse another fixture's DSN.
    reset_process_owners()
    try:
        with using_configuration(replace(configuration(), database_url=dsn, database_namespace='')):
            from management_portal.resources.storage import install_resource_storage
            from management_portal.society_service.startup import install as install_society
            # Resource also installs Directory, Permission and Workbench.
            # Leave directory readiness to the real installation composition.
            install_resource_storage()
            install_society()
    finally:
        reset_process_owners()


def populate(dsn):
    import psycopg
    from psycopg.types.json import Jsonb
    from management_portal.distribution.features import SYSTEM
    from management_common.directory.dependencies import prepare_write
    with psycopg.connect(dsn) as c:
        # Use the current writer contract; guards retain dirty projections until
        # the installer certifies both Resource and Society directory sources.
        prepare_write(c)
        def put(table, **values):
            from psycopg import sql
            c.execute(sql.SQL('INSERT INTO {} ({}) VALUES ({})').format(
                sql.Identifier(*table.split('.')), sql.SQL(',').join(map(sql.Identifier, values)),
                sql.SQL(',').join(sql.Placeholder() for _ in values)),
                [Jsonb(v) if isinstance(v, (dict, list)) else v for v in values.values()])
        lid = 'lineage_000000000101'
        for identity in (lid, SYSTEM):
            put('society.lineages', lineage_id=identity, title='Fixture', project_id='Fixture',
                directory_json={'owner_id':identity}, revision=1, layout_revision=1)
        for i, mode in enumerate(('full', 'compacted', 'recent', 'message'), 1):
            rid=f'resident_{i:012x}';wid=f'workspace_{i:012x}'
            put('workspace.workspaces',workspace_id=wid,path=f'projects:Fixture/agents/{lid}/residents/{rid}/workspace',
                title='Fixture workspace',owner_id=rid,created_at='2026-01-01Z',updated_at='2026-01-01Z')
            put('society.residents',resident_id=rid,title='Fixture resident',owned_workspace_id=wid,
                directory_json={'owner_id':rid},backend='codex',created_at='2026-01-01Z',updated_at='2026-01-01Z')
            put('society.resident_derivations',resident_id=rid,fork_mode=mode,recent_rounds=2 if mode=='recent' else None)
            put('society.lineage_nodes',node_id=rid,lineage_id=lid,node_type='resident')
            put('society.lineage_resident_nodes',node_id=rid)
            if i <= 2:
                fid=f'fbi_{i:012x}';title=('开发团队','Portal 开发')[i-1]
                put('society.lineage_nodes',node_id=fid,lineage_id=lid,node_type='function_block')
                put('society.function_blocks',function_block_id=fid,lineage_id=lid,title=title,
                    created_at='2026-01-01Z',updated_at='2026-01-01Z',created_by='fixture',updated_by='fixture')
                put('society.families',family_id=fid,lineage_id=lid,title=title,goal='Fixture',
                    resource_id=f'family_{i:012x}',created_at='2026-01-01Z',updated_at='2026-01-01Z')
                put('society.family_residents',family_id=fid,resident_id=rid,role='facade')
        for i, kind in enumerate(('resident.message_received','resident.message_received','resident.completed','time.reached','manual.triggered'),1):
            event=f'event_source_{i:012x}';lineage=SYSTEM if i==5 else lid
            put('society.lineage_nodes',node_id=event,lineage_id=lineage,node_type='event_source')
            put('society.lineage_components',node_id=event,title='Fixture event',config_json=json.dumps({'event_type':kind}))
            put('society.event_source_progress',lineage_id=lineage,source_id=event,checkpoint_json=json.dumps({'paused':True}))
            if i<=2:
                put('society.lineage_edges',edge_id=f'edge_{i:012x}',lineage_id=lid,edge_type='watch',
                    source_node_id=event,source_port='watch',target_node_id=f'resident_{i:012x}')
        documents=[('project_registry','projects',{'schema_version':1,'projects':[
            {'id':'Fixture','path':'projects:Fixture','directory':{'owner_id':'Fixture'}}]}),
            ('article','article_000000000001',{'id':'article_000000000001','roots':[
                {'path':'projects:Fixture/articles/article_000000000001','owner_id':'article_000000000001'}]}),
            ('repo','repo_000000000001',{'id':'repo_000000000001','checkouts':[
                {'path':'projects:Fixture/codes/repo_000000000001','owner_id':'repo_000000000001'}]})]
        # Installation fixture carries schema facts, not a previous instance's maintenance receipts.
        c.execute("DELETE FROM resource_registry.registry_meta WHERE key <> 'schema'")
        for col, identity, doc in documents:
            put('resource_registry.registry_documents',collection=col,document_id=identity,revision=1,document_json=doc)


@lru_cache(maxsize=1)
def sql_text():
    from tests.core.management_common.postgres_test_database import start_disposable_cluster, _binary, _postgres_environment
    dsn=start_disposable_cluster()
    owner_schema(dsn)
    populate(dsn)
    return subprocess.check_output([str(_binary('pg_dump')),dsn,'--no-owner','--no-privileges','--no-comments'],
                                   env=_postgres_environment(),text=True)


def seed(root):
    root=Path(root);(root/'database').mkdir(parents=True,exist_ok=True)
    (root/'database/distribution.sql').write_text(sql_text())
    manifest={'run_id':'synthetic-distribution-contract','history_freeze':{'event_sources_paused':True},
        'database':{'path':'database/distribution.sql'},
        'directory_mappings':[{'placeholder':'${code_root}','root':'code_root','path':'.'}],
        'feature_resolution':{'valid':True,'initialization':{'actions':[]}}}
    (root/'manifest.json').write_text(json.dumps({'engineering':manifest}))
    return root
