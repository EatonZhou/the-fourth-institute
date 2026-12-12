"""Explicit disposable PostgreSQL integration; never attaches to a Portal DB.

Uses the formal pytest runner's PostgreSQL binaries or an explicit
TFI_NATIVE_SWITCH_TEST_PG_BIN (with optional PG_LIB/PG_SHARE). Runtime
authority/projection are test boundaries; native checkpoint storage, reducers,
admission and compensation execute against the real independent database.

:module: operations.deployment
"""
from contextlib import contextmanager, ExitStack, nullcontext
import json
import os
import shlex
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

from tests.support.release_native_switches_pg_test_support import NativeTargetFixture


class NativeTargetTests(NativeTargetFixture, unittest.TestCase):
    def test_fresh_off_on_native_admission_and_pause_preserves_work(self):
        from management_portal.society_service.lineage import program_effect_execution as effect
        from management_portal.society_service.lineage import program_occurrences as occurrences
        result = self.initialize(False)
        self.assertTrue(all(x['native_states'] and not x['actual_enabled'] for x in result['features']))
        self.assertEqual(json.loads(self.site.read_text())['deployment']['pulse']['other'], 'retained')
        # Existing work is not cancelled by a control change.
        self.c.execute("UPDATE society.lineage_program_work SET payload=payload || %s::jsonb WHERE collection='component_states'",
                       (json.dumps({'pending_deliveries': {'keep': {'value': 1}}, 'custom': 7}),))
        with self.native_runtime() as (switches, cr, rt):
            self.assertFalse(occurrences.claim_event_occurrence('local_lineage', 'event_a', 'closed')['accepted'])
            with self.assertRaises(effect._EffectPaused): effect._require_effect_open('local_lineage','effect_a')
            switches.set_enabled('pulse', True, 'test-admin')
            switches.set_enabled('architecture_audit', True, 'test-admin')
            self.assertTrue(occurrences.claim_event_occurrence('local_lineage','event_a','new-after-resume')['accepted'])
            effect._require_effect_open('local_lineage','effect_a')
            switches.set_enabled('architecture_audit', False, 'test-admin')
        states = self.checkpoints()
        effect_state = states['component_states'][0]['payload']
        self.assertEqual(effect_state['pending_deliveries'], {'keep': {'value': 1}})
        self.assertEqual(effect_state['custom'], 7)
        # Native resume consumes an already elapsed at-time instead of replaying it.
        timer = states['event_sources'][1]['payload']
        self.assertIn('time:2000-01-01T00:00:00Z', timer['consumed_cursors'])
        self.evidence['checks']['native_admission'] = {'paused_event_rejected': True, 'paused_effect_rejected': True,
            'resume_event_accepted': True, 'resume_effect_admitted': True, 'pending_work_preserved': effect_state['pending_deliveries'],
            'expired_time_consumed': timer['consumed_cursors']}


    def test_fresh_enabled_readback_and_ledger_retry_preserve_local_pause(self):
        from management_portal.hatg import installation_receipts
        result = self.initialize(True)
        with self.c.cursor() as cursor:
            original_receipts = installation_receipts.completed(cursor)
        self.assertIn('pulse', original_receipts)
        self.assertTrue(all(f['actual_enabled'] for f in result['features']))
        self.assertTrue(result['lineage_timer_required'])
        with self.native_runtime() as (switches, cr, rt): switches.set_enabled('pulse', False, 'test-admin')
        before = self.checkpoints()
        again = self.initialize(True)
        with self.c.cursor() as cursor:
            self.assertEqual(installation_receipts.completed(cursor), original_receipts)
        self.assertEqual(self.checkpoints(), before)
        self.assertEqual(again['features'][0]['status'], 'preserved_existing')
        self.assertFalse(again['lineage_timer_required'])
        self.evidence['checks']['fresh_and_retry'] = {'fresh_states': result['features'],
            'local_repause_preserved': True, 'retry_timer_required': again['lineage_timer_required']}


    def test_unready_enabled_default_is_rejected_before_state_writes(self):
        actions = self.actions(True)
        actions[0]['missing_requirements'] = ['local_runtime_requirement']
        with self.assertRaisesRegex(ValueError, 'Unready native switch'): self.initialize(True, actions=actions)
        self.assertEqual(self.checkpoints(), {'event_sources': [], 'component_states': []})


    def test_binding_preflight_rejects_wrong_kind_before_other_action_writes(self):
        incoming = self.actions(False)
        self.c.execute("UPDATE society.lineage_nodes SET node_type='effect' WHERE node_id='event_b'")
        before = self.site.read_bytes()
        with self.assertRaisesRegex(ValueError, 'conflict'): self.initialize(False, actions=incoming)
        self.assertEqual(self.checkpoints(), {'event_sources': [], 'component_states': []})
        self.assertEqual(self.site.read_bytes(), before)


    def test_target_transaction_failure_rolls_back_all_native_states_and_site(self):
        before = self.site.read_bytes()
        self.c.execute("""CREATE FUNCTION society.reject_second() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN IF NEW.collection='event_sources' AND NEW.key='event_b' THEN RAISE EXCEPTION 'injected target storage failure'; END IF;
            RETURN NEW; END $$""")
        self.c.execute('CREATE TRIGGER reject_second BEFORE INSERT ON society.lineage_program_work '
                       'FOR EACH ROW EXECUTE FUNCTION society.reject_second()')
        with self.assertRaisesRegex(psycopg.errors.RaiseException, 'target storage failure'):
            self.initialize(True)
        self.assertEqual(self.checkpoints(), {'event_sources': [], 'component_states': []})
        self.assertEqual(self.site.read_bytes(), before)
        self.assertIsNone(self.c.execute("SELECT to_regclass('distribution_installation.feature_initializations') AS table").fetchone()['table'])


    def test_multi_component_commit_then_failure_compensates_and_failed_recovery_is_visible(self):
        from management_portal.society_service import system_workflow_switches
        self.initialize(True)
        with self.native_runtime() as (switches, cr, rt):
            calls = []
            def fail_after_commit(lid):
                calls.append(lid)
                if len(calls) == 2: raise RuntimeError('post-commit projection failed')
            with patch.object(system_workflow_switches, 'project_after_commit', fail_after_commit):
                with self.assertRaisesRegex(RuntimeError, 'post-commit'): switches.set_enabled('pulse',False,'test-admin')
            self.assertEqual(len(calls), 4)
            self.assertTrue(all(not row['payload'].get('paused',False) for row in self.checkpoints()['event_sources']))
            native = cr.set_paused
            def fail_restore(lid, cid, paused, actor):
                if not paused and cid == 'event_b': raise RuntimeError('restore unavailable')
                answer = native(lid,cid,paused,actor)
                if paused and cid == 'event_b': raise RuntimeError('committed before failure')
                return answer
            with patch.object(cr, 'set_paused', fail_restore):
                with self.assertRaisesRegex(RuntimeError, '恢复未确认.*event_b'): switches.set_enabled('pulse',False,'test-admin')
            state = switches.status('pulse','test-admin')
            self.assertTrue(state['partial'] and state['enabled'])
            self.assertEqual([c['paused'] for c in state['components']], [False,True])
            self.evidence['checks']['compensation'] = {'commit_then_fail_calls': len(calls),
                'first_compensation_restored_all_open': True, 'failed_recovery_readback': state,
                'group_atomicity': False, 'runtime_permissions_and_projection': 'test boundary; real native checkpoint storage/reducers'}


    def test_installer_child_uses_explicit_target_and_returns_readback(self):
        # The real installer also initializes directory ownership. Supply a
        # complete empty Resident identity table and a valid Lineage identity,
        # rather than bypassing that initialization in the child process.
        lineage_id = 'lineage_0123456789ab'
        actions = json.loads(json.dumps(self.actions(False)).replace('local_lineage', lineage_id))
        self.c.execute('CREATE TABLE society.residents(resident_id text PRIMARY KEY, directory_json jsonb)')
        self.c.execute("ALTER TABLE society.lineages ADD COLUMN project_id text NOT NULL DEFAULT '', ADD COLUMN directory_json jsonb, ADD COLUMN title text NOT NULL DEFAULT 'Installer test'")
        self.c.execute('UPDATE society.lineages SET lineage_id=%s, directory_json=%s',
                       (lineage_id, json.dumps({'owner_id': lineage_id})))
        self.c.execute('UPDATE society.lineage_nodes SET lineage_id=%s', (lineage_id,))
        manifest = self.engineering_manifest(actions)
        self.assertIsNone(self.c.execute(
            "SELECT to_regclass('resource_registry.current_resource_documents') AS installed"
        ).fetchone()['installed'])
        result = self.initialize_bundle(self.c, self.instance, manifest)
        self.assertFalse(result['work_dispatched'])
        self.assertTrue(all(not f['actual_enabled'] for f in result['features']))
        self.assertIn('directory_dependencies', result)
        self.assertTrue(result['portal_tools']['builtin:hatg_instruction'].startswith('tool_'))
        self.assertEqual(result['lineage_folders'], 1)
        workspace = self.c.execute(
            "SELECT count(*) AS count FROM workspace.workspaces WHERE owner_id=%s",
            (lineage_id,),
        ).fetchone()['count']
        self.assertEqual(workspace, 1)
        replay = self.initialize_bundle(self.c, self.instance, manifest)
        self.assertEqual(replay['published_content'], result['published_content'])
        self.assertEqual(replay['lineage_folders'], 1)
        self.assertEqual(self.c.execute(
            "SELECT count(*) AS count FROM workspace.workspaces WHERE owner_id=%s",
            (lineage_id,),
        ).fetchone()['count'], workspace)
        self.evidence['checks']['installer_child'] = {
            'work_dispatched': result['work_dispatched'], 'features': result['features'],
            'directory_dependencies': result['directory_dependencies'],
            'lineage_folders': result['lineage_folders'],
            'published_content': result['published_content'], 'retry_preserved': True,
        }

    def test_installer_child_bootstraps_empty_target_and_refuses_tampered_bundle(self):
        self.c.execute('CREATE DATABASE fresh')
        instance = load(write_instance(self.root / 'fresh-instance'))
        manifest = self.engineering_manifest([
            {'id': 'model_request_timing', 'adapter': 'execution_setting', 'field': 'model_request_timing_enabled', 'effective_enabled': False,
             'missing_requirements': []},
        ], name='fresh-engineering')
        document = json.loads(manifest.read_text())
        document.update(run_id=instance.document['seed_version'],
                        minimal_seed={'schema': 'tfi.minimal-seed', 'source_sha256': '0' * 64, 'projects': []})
        manifest.write_text(json.dumps(document))
        script = manifest.parent / 'code/scripts/tfi_release_install.py'
        original = script.read_bytes()
        with psycopg.connect(self.c.info.dsn, dbname='fresh', autocommit=True, row_factory=dict_row) as conn:
            try:
                script.write_bytes(original + b'\n# tampered\n')
                invalid = self.run_initializer(conn, instance, manifest)
                self.assertNotEqual(invalid.returncode, 0)
                self.assertIn('Engineering checksum mismatch', invalid.stderr)
                self.assertIsNone(conn.execute(
                    "SELECT to_regnamespace('resource_registry') AS installed"
                ).fetchone()['installed'])
            finally:
                script.write_bytes(original)
            seed = self.run_initializer(conn, instance, manifest, command='initialize-seed')
            self.assertEqual(seed.returncode, 0, seed.stderr)
            self.assertFalse(json.loads(seed.stdout)['work_dispatched'])
            frozen = self.run_initializer(conn, instance, command='verify-frozen')
            self.assertEqual(frozen.returncode, 0, frozen.stderr)
            self.assertTrue(json.loads(frozen.stdout)['passed'])
            first = self.initialize_bundle(conn, instance, manifest)
            self.assertFalse(first['work_dispatched'])
            self.assertEqual(first['features'][0]['status'], 'applied')
            timing_setting = 'SELECT provider_timing_proxy_enabled FROM execution_runtime.service_settings WHERE singleton = 1'
            self.assertIs(conn.execute(timing_setting).fetchone()['provider_timing_proxy_enabled'], False)
            self.assertEqual(first['lineage_folders'], 0)
            self.assertEqual(first['directory_dependencies']['entries'], 0)
            tools = first['published_content']['owners']['tools']
            self.assertTrue(tools['tools']['builtin:hatg_instruction'].startswith('tool_'))
            self.assertEqual(set(first['published_content']['owners']), {'permission', 'tools', 'templates'})
            conn.execute("UPDATE execution_runtime.service_settings SET provider_timing_proxy_enabled = TRUE WHERE singleton = 1")
            replay = self.initialize_bundle(conn, instance, manifest)
            self.assertEqual(replay['published_content'], first['published_content'])
            self.assertEqual(replay['features'][0]['status'], 'preserved_existing')
            self.assertIs(conn.execute(timing_setting).fetchone()['provider_timing_proxy_enabled'], True)
            self.evidence['checks']['installer_empty'] = {
                'directory_dependencies': first['directory_dependencies'],
                'lineage_folders': first['lineage_folders'],
                'work_dispatched': first['work_dispatched'],
                'feature': first['features'][0],
                'verified_source': first['published_content']['source'],
                'retry_preserved': True, 'tamper_rejected_before_resource_install': True,
                'timing_default_applied': True, 'local_timing_edit_preserved': True,
            }

    def engineering_manifest(self, actions, *, name='engineering'):
        from tests.support.published_tool_test_support import write_engineering_bundle

        manifest = write_engineering_bundle(self.root / name)
        document = json.loads(manifest.read_text())
        document['feature_resolution'] = {'valid': True, 'initialization': {'actions': actions}}
        manifest.write_text(json.dumps(document))
        return manifest

    def run_initializer(self, connection, instance, manifest=None, *, command='initialize'):
        from management_common.file.permissions import atomic_write_private_bytes, ensure_private_directory

        secrets = instance.directory('secrets')
        ensure_private_directory(secrets)
        endpoint = connection.info.dsn
        atomic_write_private_bytes(secrets / 'postgres.env',
                                   ('PORTAL_DATABASE_URL=' + shlex.quote(endpoint) + '\n').encode())
        code = Path(__file__).resolve().parents[3]
        argv = [sys.executable, str(code / 'scripts/tfi_release_initialization.py'), command]
        if manifest is not None:
            argv.append(str(manifest))
        return subprocess.run(
            argv,
            env={'PATH': '/usr/bin:/bin', 'LANG': 'C.UTF-8', 'PYTHONDONTWRITEBYTECODE': '1',
                 'PORTAL_INSTANCE_ROOT': str(instance.root), 'PORTAL_DATABASE_URL': endpoint},
            cwd=code, capture_output=True, text=True, timeout=120)

    def initialize_bundle(self, connection, instance, manifest):
        child = self.run_initializer(connection, instance, manifest)
        self.assertEqual(child.returncode, 0, child.stderr)
        return json.loads(child.stdout)



if __name__ == '__main__':
    unittest.main()
