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
        self.c.execute("UPDATE lineage.operator_work SET checkpoint_json=checkpoint_json || %s::jsonb",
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
        effect_state = states['operator_work'][0]['checkpoint_json']
        self.assertEqual(effect_state['pending_deliveries'], {'keep': {'value': 1}})
        self.assertEqual(effect_state['custom'], 7)
        # Native resume consumes an already elapsed at-time instead of replaying it.
        timer = states['event_source_progress'][1]['checkpoint_json']
        self.assertIn('time:2000-01-01T00:00:00Z', timer['consumed_cursors'])
        self.evidence['checks']['native_admission'] = {'paused_event_rejected': True, 'paused_effect_rejected': True,
            'resume_event_accepted': True, 'resume_effect_admitted': True, 'pending_work_preserved': effect_state['pending_deliveries'],
            'expired_time_consumed': timer['consumed_cursors']}


    def test_fresh_enabled_readback_and_ledger_retry_preserve_local_pause(self):
        result = self.initialize(True)
        self.assertTrue(all(f['actual_enabled'] for f in result['features']))
        self.assertTrue(result['lineage_timer_required'])
        with self.native_runtime() as (switches, cr, rt): switches.set_enabled('pulse', False, 'test-admin')
        before = self.checkpoints()
        again = self.initialize(True)
        self.assertEqual(self.checkpoints(), before)
        self.assertEqual(again['features'][0]['status'], 'preserved_existing')
        self.assertFalse(again['lineage_timer_required'])
        self.evidence['checks']['fresh_and_retry'] = {'fresh_states': result['features'],
            'local_repause_preserved': True, 'retry_timer_required': again['lineage_timer_required']}


    def test_unready_enabled_default_is_rejected_before_state_writes(self):
        actions = self.actions(True)
        actions[0]['missing_requirements'] = ['local_runtime_requirement']
        with self.assertRaisesRegex(ValueError, 'Unready native switch'): self.initialize(True, actions=actions)
        self.assertEqual(self.checkpoints(), {'event_source_progress': [], 'operator_work': []})


    def test_binding_preflight_rejects_wrong_kind_before_other_action_writes(self):
        incoming = self.actions(False)
        self.c.execute("UPDATE lineage.lineage_nodes SET node_type='effect' WHERE node_id='event_b'")
        before = self.site.read_bytes()
        with self.assertRaisesRegex(ValueError, 'conflict'): self.initialize(False, actions=incoming)
        self.assertEqual(self.checkpoints(), {'event_source_progress': [], 'operator_work': []})
        self.assertEqual(self.site.read_bytes(), before)


    def test_target_transaction_failure_rolls_back_all_native_states_and_site(self):
        before = self.site.read_bytes()
        self.c.execute("""CREATE FUNCTION lineage.reject_second() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN IF NEW.source_id='event_b' THEN RAISE EXCEPTION 'injected target storage failure'; END IF;
            RETURN NEW; END $$""")
        self.c.execute('CREATE TRIGGER reject_second BEFORE INSERT ON lineage.event_source_progress '
                       'FOR EACH ROW EXECUTE FUNCTION lineage.reject_second()')
        with self.assertRaisesRegex(psycopg.errors.RaiseException, 'target storage failure'):
            self.initialize(True)
        self.assertEqual(self.checkpoints(), {'event_source_progress': [], 'operator_work': []})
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
            self.assertTrue(all(not row['checkpoint_json'].get('paused',False) for row in self.checkpoints()['event_source_progress']))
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
        code = Path(__file__).resolve().parents[3]
        # The real installer also initializes directory ownership. Supply a
        # complete empty Resident identity table and a valid Lineage identity,
        # rather than bypassing that initialization in the child process.
        lineage_id = 'lineage_0123456789ab'
        actions = json.loads(json.dumps(self.actions(False)).replace('local_lineage', lineage_id))
        self.c.execute('CREATE TABLE lineage.residents(resident_id text PRIMARY KEY, directory_json jsonb, deleted_at text)')
        self.c.execute("ALTER TABLE lineage.lineages ADD COLUMN project_id text NOT NULL DEFAULT '', ADD COLUMN directory_json jsonb, ADD COLUMN title text NOT NULL DEFAULT 'Installer test'")
        self.c.execute('UPDATE lineage.lineages SET lineage_id=%s, directory_json=%s',
                       (lineage_id, json.dumps({'owner_id': lineage_id})))
        self.c.execute('UPDATE lineage.lineage_nodes SET lineage_id=%s', (lineage_id,))
        manifest = self.root / 'engineering-manifest.json'
        manifest.write_text(json.dumps({'feature_resolution': {'valid': True,
                                        'initialization': {'actions': actions}}}))
        child = subprocess.run(
            [sys.executable, str(code / 'scripts/tfi_release_initialization.py'), 'initialize', str(manifest)],
            env={'PATH': '/usr/bin:/bin', 'LANG': 'C.UTF-8', 'PYTHONDONTWRITEBYTECODE': '1',
                 'PORTAL_INSTANCE_ROOT': str(self.instance.root), 'PORTAL_DATABASE_URL': self.c.info.dsn},
            cwd=code, capture_output=True, text=True, timeout=120)
        self.assertEqual(child.returncode, 0, child.stderr)
        result = json.loads(child.stdout)
        self.assertFalse(result['work_dispatched'])
        self.assertTrue(all(not f['actual_enabled'] for f in result['features']))
        self.assertIn('directory_dependencies', result)
        self.assertTrue(result['portal_tools']['portal:hatg_instruction'].startswith('tool_'))
        self.evidence['checks']['installer_child'] = {'work_dispatched': result['work_dispatched'],
            'features': result['features'], 'services': 'none started; real isolated child process and target PG'}



if __name__ == '__main__':
    unittest.main()
