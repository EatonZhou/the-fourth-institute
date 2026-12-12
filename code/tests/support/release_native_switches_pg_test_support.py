"""Shared test fixtures for release native switches pg."""

from contextlib import contextmanager, ExitStack, nullcontext
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import psycopg
from psycopg.rows import dict_row
from management_common.instance.manifest import load
from management_portal.distribution.initialization import initialize, _TargetDatabase
from tests.support.instance_test_support import write_instance


PG_BIN = os.environ.get('TFI_NATIVE_SWITCH_TEST_PG_BIN') or os.environ.get('PORTAL_TEST_POSTGRES_BIN')


@unittest.skipUnless(PG_BIN, 'independent PostgreSQL binaries required')
class NativeTargetFixture:
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory(prefix='tfi-native-switch-')
        cls.root = Path(cls.temp.name).resolve()
        cls.pg = Path(PG_BIN)
        if 'TFI_NATIVE_SWITCH_TEST_PG_BIN' in os.environ:
            library = os.environ.get('TFI_NATIVE_SWITCH_TEST_PG_LIB', '')
            share = os.environ.get('TFI_NATIVE_SWITCH_TEST_PG_SHARE')
        else:
            library = os.environ.get('PORTAL_TEST_POSTGRES_LIB', '')
            bundled_share = cls.pg.parent / 'share'
            share = str(bundled_share) if bundled_share.is_dir() else None
        cls.env = {'PATH': '/usr/bin:/bin', 'HOME': str(cls.root), 'LANG': 'C.UTF-8',
                   'LD_LIBRARY_PATH': library}
        cls.socket = cls.root / 's'
        cls.socket.mkdir()
        init = [str(cls.pg / 'initdb'), '-D', str(cls.root / 'pg'), '-U', 'tfi', '-A', 'trust', '--no-locale', '--encoding=UTF8']
        if share:
            init += ['-L', share]
        subprocess.run(init, env=cls.env, check=True, capture_output=True)
        subprocess.run([str(cls.pg / 'pg_ctl'), '-D', str(cls.root / 'pg'), '-l', str(cls.root / 'pg.log'),
                        '-o', f"-k {cls.socket} -p 56439 -c listen_addresses=''", '-w', 'start'],
                       env=cls.env, check=True, capture_output=True)
        cls.addClassCleanup(cls.cleanup_cluster)
        cls.c = psycopg.connect(f'host={cls.socket} port=56439 user=tfi dbname=postgres', autocommit=True, row_factory=dict_row)
        cls.addClassCleanup(cls.c.close)
        assert cls.c.execute('SHOW data_directory').fetchone()['data_directory'] == str(cls.root / 'pg')
        cls.evidence = {'scope': 'independent PG component integration; no full_test run created',
                        'data_directory': str(cls.root / 'pg'), 'socket': str(cls.socket),
                        'listen_addresses': cls.c.execute('SHOW listen_addresses').fetchone()['listen_addresses'],
                        'postgres_version': cls.c.execute('SELECT version() AS version').fetchone()['version'],
                        'source_services_called': False, 'checks': {}}
        cls.instance = load(write_instance(cls.root / 'instance'))
        cls.environment = patch.dict(os.environ, {'PORTAL_INSTANCE_ROOT': str(cls.instance.root),
                                                  'PORTAL_DATABASE_URL': cls.c.info.dsn,
                                                  'PYTHONDONTWRITEBYTECODE': '1'})
        cls.environment.start()
        cls.addClassCleanup(cls.environment.stop)

    @classmethod
    def cleanup_cluster(cls):
        subprocess.run([str(cls.pg / 'pg_ctl'), '-D', str(cls.root / 'pg'), '-m', 'fast', '-w', 'stop'],
                       env=cls.env, check=True, capture_output=True)
        cls.temp.cleanup()
        if os.environ.get('TFI_NATIVE_SWITCH_EVIDENCE') and hasattr(cls, 'evidence'):
            cls.evidence['cluster_stopped'] = True
            cls.evidence['root_removed'] = not cls.root.exists()
            Path(os.environ['TFI_NATIVE_SWITCH_EVIDENCE']).write_text(json.dumps(cls.evidence, ensure_ascii=False, indent=2))

    def setUp(self):
        from management_portal.society_service import program_work_storage
        self.c.execute('DROP SCHEMA IF EXISTS distribution_installation CASCADE')
        self.c.execute('DROP SCHEMA IF EXISTS society CASCADE')
        self.c.execute('CREATE SCHEMA society')
        self.c.execute('CREATE TABLE society.lineages(lineage_id text PRIMARY KEY)')
        self.c.execute('CREATE TABLE society.lineage_nodes(node_id text PRIMARY KEY,lineage_id text,node_type text)')
        self.c.execute('CREATE TABLE society.lineage_components(node_id text PRIMARY KEY,config_json jsonb)')
        with _TargetDatabase(self.c, 'society').transaction() as cur:
            program_work_storage.create_schema(cur)
        self.c.execute("INSERT INTO society.lineages VALUES('local_lineage')")
        self.configs = {'event_a': {'event_type': 'manual.triggered'}, 'event_b': {'event_type': 'time.reached',
                        'schedule_mode': 'at', 'scheduled_at': '2000-01-01T00:00:00Z'}, 'effect_a': {}}
        for cid, cfg in self.configs.items():
            self.c.execute('INSERT INTO society.lineage_nodes VALUES(%s,%s,%s)',
                           (cid, 'local_lineage', 'effect' if cid.startswith('effect') else 'event_source'))
            self.c.execute('INSERT INTO society.lineage_components VALUES(%s,%s)', (cid, json.dumps(cfg)))
        self.site = self.instance.root / 'site.json'
        self.site.write_text(json.dumps({'keep': {'value': 1}, 'deployment': {'pulse': {'other': 'retained'},
                              'development_projection': {'other': 'retained'}}}))

    def actions(self, enabled):
        from management_portal.society_service.shared.portal_feature_switches import installation_mapping
        site = {'deployment': {'pulse': {'lineage_id': 'local_lineage', 'event_source_ids': ['event_a','event_b']},
                'development_projection': {'lineage_id': 'local_lineage', 'architecture_audit_effect_id': 'effect_a'}}}
        rows = {('society', t): self.c.execute(f'SELECT * FROM society.{t}').fetchall()
                for t in ('lineages','lineage_nodes','lineage_components')}
        result = []
        for name in ('pulse','architecture_audit'):
            m = installation_mapping(name, site_config=site, selected_lineage_ids=['local_lineage'], definition_rows=rows)
            assert m['readiness'] == 'ready'
            result.append({'id': name, 'adapter': 'native_component_switch', 'binding': m['binding'],
                           'site_config': m['site_config'], 'effective_enabled': enabled, 'missing_requirements': []})
        return result

    def initialize(self, enabled, actions=None):
        actions = actions if actions is not None else self.actions(enabled)
        return initialize({'feature_resolution': {'valid': True, 'initialization': {'actions': actions}}},
                          self.c, self.instance, site_config_path=self.site)

    def checkpoints(self):
        return {kind: self.c.execute("SELECT * FROM society.lineage_program_work WHERE collection=%s ORDER BY key",
                                     (kind,)).fetchall()
                for kind in ('event_sources', 'component_states')}

    @contextmanager
    def native_runtime(self):
        from management_portal.society_service.shared import portal_feature_switches as switches
        from management_portal.society_service.graph import runtime as cr; from management_portal.society_service.lineage import program_runtime as rt, aggregate as lineage_aggregate; from management_portal.society_service import program_work_storage as storage, system_workflow_switches
        from management_common.postgres.database import PostgresDatabase
        from management_common.tasks import schema as task_schema

        database = PostgresDatabase(self.c.info.dsn, schema='society')
        tasks = PostgresDatabase(self.c.info.dsn, schema=task_schema.schema_name())
        with tasks.install_schema() as connection:
            task_schema.install_schema(connection)
        @contextmanager
        def transaction(lid):
            with storage.transaction(database, lid) as state:
                yield state
        def read_object(lid, field, key):
            with database.transaction() as cursor:
                return storage.read_object(cursor, lid, field, key)
        def views(lid, actor, *, component_id):
            kind = 'effect' if component_id.startswith('effect') else 'event_source'
            state = read_object(lid, 'component_states' if kind == 'effect' else 'event_sources', component_id) or {}
            return [{'component_id': component_id, 'kind': kind, 'paused': bool(state.get('paused'))}]
        with ExitStack() as stack:
            for obj, key, value in [(rt, '_runtime_transaction', transaction), (rt, '_read_object', read_object),
                (cr, '_plan', lambda lid, actor: {'event_sources': {k:{**v, 'kind':'event_source'} for k,v in self.configs.items() if k.startswith('event')},
                                                  'effects': {'effect_a': {}}}),
                (cr, 'views', views), (lineage_aggregate, 'execution_authority', lambda lid: nullcontext()),
                (system_workflow_switches, 'project_after_commit', lambda lid: None),
                (switches, 'read_site_config', lambda: json.loads(self.site.read_text()))]:
                stack.enter_context(patch.object(obj, key, value))
            yield switches, cr, rt


class NativeTargetHarness(NativeTargetFixture, unittest.TestCase):
    """Standalone harness for distribution-level verification."""
