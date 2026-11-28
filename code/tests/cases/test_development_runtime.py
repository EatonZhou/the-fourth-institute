"""Dev/Release Web share installed service identity, sockets and database.

:module: operations.deployment
:design: decision_08bb2d9141f9
:profiles: local.fixture
:risk: no-external-side-effects
"""
import json
import io
import os
import subprocess
import sys
import unittest
import tempfile
from pathlib import Path
from unittest.mock import patch
from scripts.tfi_development_runtime import affected, restart_components
from scripts import tfi_development_runtime as paired


def write_pair(root):
    from tests.cases.instance_test_support import write_instance
    write_instance(root)
    path = root / 'instance.json'
    document = json.loads(path.read_text())
    document['deployments']['dev'] = dict(document['deployments']['release'], kind='dev', web_port=19001)
    document['network']['entry_port'] = 19000
    document['services']['components'] += ['dev-web', 'gateway']
    path.write_text(json.dumps(document))
    return root


STOPPED_WORKER = ("LoadState=loaded\nActiveState=inactive\nSubState=dead\nResult=success\n"
                  "MainPID=0\nKillMode=control-group\nControlGroup=")


class PairedRuntimeTest(unittest.TestCase):
    def test_health_waits_for_owners_even_when_web_is_ready(self):
        responses = [
            {"ok": True, "deployment": "dev", "society_service": {"ok": False, "error": "migrating"}},
            {"ok": True, "deployment": "dev", "society_service": {"ok": True}},
        ]
        with patch.object(paired.urllib.request, "urlopen", side_effect=[
                io.StringIO(json.dumps(value)) for value in responses]) as request, \
                patch.object(paired.time, "sleep"):
            self.assertEqual(paired.health(1234, "dev"), responses[-1])
            self.assertEqual(request.call_count, 2)

    def test_health_refuses_an_unavailable_owner(self):
        def response(*args, **kwargs):
            return io.StringIO(json.dumps({"ok": True, "society_service": {"ok": False}}))
        with patch.object(paired.urllib.request, "urlopen", side_effect=response), \
                patch.object(paired.time, "sleep"):
            with self.assertRaisesRegex(RuntimeError, "society_service reports not ready"):
                paired.health(1234)

    def test_explicit_instance_without_pair_never_uses_checkout_runtime(self):
        from tests.cases.instance_test_support import write_instance
        with tempfile.TemporaryDirectory() as directory:
            root = write_instance(Path(directory))
            with patch.dict(os.environ, {'PORTAL_INSTANCE_ROOT': str(root)}), \
                    patch('scripts.tfi_dev.configuration', side_effect=AssertionError('another instance discovered')):
                self.assertIsNone(paired.configured_root())
                write_pair(root)
                self.assertEqual(paired.configured_root(), root)

    def test_web_changes_code_and_port_without_changing_shared_identity(self):
        from management_common.instance_manifest import load
        with tempfile.TemporaryDirectory() as directory:
            instance = load(write_pair(Path(directory)))
            self.assertEqual(instance.service_environment('web')['PORTAL_DEPLOYMENT'], 'release')
            self.assertEqual(instance.service_environment('dev-web')['PORTAL_DEPLOYMENT'], 'dev')
            self.assertEqual(instance.service_environment('worker'), {'PORTAL_INSTANCE_ROOT': str(instance.root)})
            self.assertEqual(instance.service_code('worker'), instance.code_root('dev'))
            self.assertEqual(instance.deployments['dev']['web_port'], 19001)

    def test_activation_targets_only_affected_application_components(self):
        loaded = {"resource": {"management_portal.resources.server", "management_portal.resource_index_backend",
                               "management_portal.society_service.personal_ama"},
                  "execution": {"management_portal.execution.service"},
                  "society": {"management_portal.society_service.server", "management_portal.prompt_injection"},
                  "worker": {"management_portal.execution.worker", "management_portal.codex_app_server_client"}}
        self.assertEqual(affected(["code/core_skills/tfi-agent-rule/SKILL.md"], loaded), [])
        self.assertEqual(affected(["code/management_portal/static/portal_nav.js"], loaded), ["web", "dev-web"])
        self.assertEqual(affected(["code/management_portal/society_service/server.py"], loaded),
                         ["society", "web", "dev-web"])
        # A module outside the service packages restarts every service that imported it.
        self.assertEqual(affected(["code/management_portal/prompt_injection.py"], loaded),
                         ["society", "web", "dev-web"])
        self.assertEqual(affected(["code/management_portal/resource_index_backend.py"], loaded),
                         ["resource", "web", "dev-web"])
        self.assertEqual(affected(["code/management_portal/codex_app_server_client.py"], loaded),
                         ["worker", "web", "dev-web"])
        self.assertEqual(affected(["code/management_portal/society_service/personal_ama.py"], loaded),
                         ["resource", "society", "web", "dev-web"])
        # Not imported yet: the services read the new source when they first need it.
        self.assertEqual(affected(["code/management_portal/paper_store.py"], loaded), ["web", "dev-web"])
        # Without a record of its imports a service is restarted for any changed module.
        self.assertEqual(affected(["code/management_portal/paper_store.py"],
                                  {k: v for k, v in loaded.items() if k != "worker"}),
                         ["worker", "web", "dev-web"])
        # The permission port runs in every service with a HATG kernel, ResourceService included.
        self.assertEqual(affected(["code/management_portal/permission_system/temporary.py"], loaded),
                         ["resource", "execution", "society", "web", "dev-web"])
        all_components = affected(["code/management_common/protocol.py"], loaded)
        self.assertIn("worker", all_components)
        self.assertNotIn("postgres", all_components)
        self.assertNotIn("nats", all_components)

    def test_activation_includes_installed_functional_services(self):
        from management_common import loaded_modules
        with tempfile.TemporaryDirectory() as directory:
            root = write_pair(Path(directory))
            path = root / 'instance.json'
            document = json.loads(path.read_text())
            installed = ['telepus-telegram-router', 'telepus-weixin-router', 'telepus-portal-refresh']
            document['services']['components'] += installed
            path.write_text(json.dumps(document))
            imports = {c: set() for c in paired.SHARED}
            imports.update({c: {'management_portal.telepus.router_store'} for c in installed})
            with patch.object(loaded_modules, 'loaded', return_value=imports), \
                    patch.object(paired, 'control', return_value='ActiveState=active\nUnitFileState=enabled') as control, \
                    patch.object(paired, 'health', return_value={'ok': True}):
                result = paired.activate(root, ['code/management_portal/telepus/router_store.py'], 'fixture')
            self.assertEqual(set(result['components']), {*installed, 'web', 'dev-web'})
            for component in installed:
                self.assertIn(unittest.mock.call('restart', 'tfi-fixture-' + component + '.service'), control.call_args_list)
            self.assertFalse(set(result['components']) & {'postgres', 'nats', 'provider-codex'})
            with patch.object(loaded_modules, 'loaded', return_value=imports), \
                    patch.object(paired, 'control', return_value='ActiveState=inactive\nUnitFileState=disabled') as control, \
                    patch.object(paired, 'health', return_value={'ok': True}):
                result = paired.activate(root, ['code/management_portal/telepus/router_store.py'], 'fixture')
            self.assertEqual(result['components'], ['web', 'dev-web'])
            for component in installed:
                self.assertNotIn(unittest.mock.call('restart', 'tfi-fixture-' + component + '.service'), control.call_args_list)

    def test_instruction_rename_drains_old_owners_before_any_restart(self):
        from management_common import loaded_modules
        with tempfile.TemporaryDirectory() as directory:
            root = write_pair(Path(directory))
            with patch.object(loaded_modules, 'loaded', return_value={}), \
                    patch.object(paired, 'control', return_value='') as control, \
                    patch.object(paired, 'health', return_value={'ok': True}):
                result = paired.activate(root,
                    ['code/management_portal/hatg/instruction_renames.py'], 'renamed')
            calls = control.call_args_list
            stops = [c.args[1] for c in calls if c.args[0] == 'stop']
            expected = ['gateway', 'dev-web', 'web', 'society', 'execution', 'resource']
            self.assertEqual(stops, ['tfi-fixture-' + c + '.service' for c in expected])
            self.assertEqual(result['quiesced'], expected)
            last_stop = max(i for i, c in enumerate(calls) if c.args[0] == 'stop')
            first_restart = min(i for i, c in enumerate(calls) if c.args[0] == 'restart')
            self.assertLess(last_stop, first_restart)
            self.assertIn(unittest.mock.call('kill', '--kill-whom=main', '--signal=HUP',
                                             'tfi-fixture-worker.service'), calls)
            self.assertFalse(any(c.args[0] == 'stop' and any(x in str(c) for x in
                ('worker.service', 'postgres', 'nats', 'provider-')) for c in calls))

    def test_tool_cutover_checks_before_quiesce_and_before_startup(self):
        from management_common import loaded_modules
        with tempfile.TemporaryDirectory() as directory:
            root = write_pair(Path(directory))
            events = []
            with patch.object(loaded_modules, 'loaded', return_value={}), \
                    patch.object(paired, '_tool_preflight', side_effect=lambda _: events.append('check')), \
                    patch.object(paired, '_migrate_tool_settings', side_effect=lambda _: events.append('migrate') or {'updated_residents': 1, 'mcp_tool_count': 0}), \
                    patch.object(paired, 'control', side_effect=lambda *a: events.append(a[:2]) or STOPPED_WORKER), \
                    patch.object(paired, 'health', return_value={'ok': True}):
                result = paired.activate(root,
                    ['code/management_portal/society_service/resident_tool_migration.py'], 'tools')
            checks = [i for i, event in enumerate(events) if event == 'check']
            self.assertEqual(len(checks), 2)
            self.assertLess(checks[0], events.index(('stop', 'tfi-fixture-worker.service')))
            self.assertGreater(checks[1], max(i for i, e in enumerate(events) if e[0] == 'stop'))
            self.assertLess(checks[1], events.index(('restart', 'tfi-fixture-resource.service')))
            self.assertLess(events.index(('show', 'tfi-fixture-worker.service')), checks[1])
            self.assertLess(events.index(('restart', 'tfi-fixture-execution.service')), events.index('migrate'))
            self.assertLess(events.index('migrate'), events.index(('restart', 'tfi-fixture-society.service')))
            self.assertEqual(result['tool_migration']['updated_residents'], 1)
            self.assertLess(events.index(('restart', 'tfi-fixture-society.service')),
                            events.index(('start', 'tfi-fixture-worker.service')))
            self.assertIn('worker', result['quiesced'])

    def test_tool_cutover_migration_failure_keeps_submission_writers_stopped(self):
        with tempfile.TemporaryDirectory() as directory:
            root = write_pair(Path(directory))
            with patch.object(paired, '_tool_preflight'), \
                    patch.object(paired, '_migrate_tool_settings', side_effect=RuntimeError('migration refused')), \
                    patch.object(paired, 'control', return_value=STOPPED_WORKER) as control:
                with self.assertRaisesRegex(RuntimeError, 'migration refused'):
                    paired.activate(root, ['management_portal/society_service/resident_tool_migration.py'], 'tools')
            starts = [c.args for c in control.call_args_list if c.args[0] in {'start', 'restart'}]
            self.assertEqual(starts, [('restart', 'tfi-fixture-resource.service'),
                                     ('restart', 'tfi-fixture-execution.service')])

    def test_worker_with_surviving_descendants_blocks_cutover(self):
        with patch.object(paired, 'control', return_value=STOPPED_WORKER + '/fixture.service'), \
                patch.object(Path, 'read_text', return_value='populated 1\nfrozen 0\n'):
            with self.assertRaisesRegex(RuntimeError, 'still populated'):
                paired._confirm_worker_stopped('fixture.service')

    def test_tool_cutover_unconfirmed_worker_blocks_final_check_and_start(self):
        with tempfile.TemporaryDirectory() as directory:
            root = write_pair(Path(directory))
            with patch.object(paired, '_tool_preflight') as check, \
                    patch.object(paired, 'control', return_value=STOPPED_WORKER.replace(
                        'Result=success', 'Result=timeout')) as control:
                with self.assertRaisesRegex(RuntimeError, 'Worker stop is unconfirmed'):
                    paired.activate(root, ['management_portal/execution/tool_migration_preflight.py'], 'tools')
            check.assert_called_once_with(root)
            self.assertFalse(any(c.args[0] in {'start', 'restart', 'kill'} for c in control.call_args_list))

    def test_tool_cutover_preflight_failure_never_restarts_new_consumers(self):
        from management_common import loaded_modules
        for fail_after_quiesce in (False, True):
            with self.subTest(after_quiesce=fail_after_quiesce), tempfile.TemporaryDirectory() as directory:
                root = write_pair(Path(directory))
                outcomes = [None, RuntimeError('pending legacy execution')] if fail_after_quiesce else [RuntimeError('pending legacy execution')]
                with patch.object(loaded_modules, 'loaded', return_value={}), \
                        patch.object(paired, '_tool_preflight', side_effect=outcomes), \
                        patch.object(paired, 'control', return_value=STOPPED_WORKER) as control, \
                        patch.object(paired, 'health') as health:
                    with self.assertRaisesRegex(RuntimeError, 'pending legacy'):
                        paired.activate(root, ['management_portal/execution/resident_capability_settings.py'], 'tools')
                self.assertFalse(any(c.args[0] in {'restart', 'start', 'kill'} for c in control.call_args_list))
                self.assertEqual(any(c.args[0] == 'stop' for c in control.call_args_list), fail_after_quiesce)
                health.assert_not_called()

    def test_instruction_rename_stop_failure_never_starts_migration_owners(self):
        from management_common import loaded_modules
        with tempfile.TemporaryDirectory() as directory:
            root = write_pair(Path(directory))
            def control_call(*args):
                if args == ('stop', 'tfi-fixture-society.service'):
                    raise subprocess.CalledProcessError(1, args)
                return ''
            with patch.object(loaded_modules, 'loaded', return_value={}), \
                    patch.object(paired, 'control', side_effect=control_call) as control, \
                    patch.object(paired, 'health', return_value={'ok': True}) as health:
                with self.assertRaises(subprocess.CalledProcessError):
                    paired.activate(root,
                        ['code/management_portal/hatg/instruction_renames.py'], 'renamed')
            self.assertFalse(any(c.args[0] in {'restart', 'start', 'kill'} for c in control.call_args_list))
            health.assert_not_called()
            self.assertFalse((root / 'runtime/development-activation.json').exists())

    def test_persistent_contract_migrations_quiesce_consumers_without_renaming_table_changes(self):
        from management_common import loaded_modules
        for path in (
            'management_portal/permission_system/scheme/repository.py',
            'management_portal/permission_system/scheme/d066_migration.py',
            'management_portal/society_service/instruction_name_migration.py',
            'management_portal/society_service/isa_contract_migration.py',
            'management_portal/society_service/facade_members.py',
        ):
            for prefix in ('', 'code/'):
                with self.subTest(path=prefix + path), tempfile.TemporaryDirectory() as directory:
                    root = write_pair(Path(directory))
                    with patch.object(loaded_modules, 'loaded', return_value={}), \
                            patch.object(paired, 'control', return_value='') as control, \
                            patch.object(paired, 'health', return_value={'ok': True}):
                        result = paired.activate(root, [prefix + path], 'contract-change')
                    self.assertIn('resource', result['quiesced'])
                    self.assertIn('society', result['quiesced'])
                    calls = control.call_args_list
                    stops = [i for i, call in enumerate(calls) if call.args[0] == 'stop']
                    restarts = [i for i, call in enumerate(calls) if call.args[0] == 'restart']
                    self.assertLess(max(stops), min(restarts))
                    self.assertFalse(any(call.args[0] == 'stop' and any(name in str(call) for name in
                                         ('worker.service', 'postgres', 'nats', 'provider-')) for call in calls))

    def test_rename_barrier_accepts_code_relative_paths_and_drains_transitioning_services(self):
        from management_common import loaded_modules
        for state in ('reloading', 'deactivating'):
            with self.subTest(state=state), tempfile.TemporaryDirectory() as directory:
                root = write_pair(Path(directory))
                path = root / 'instance.json'
                document = json.loads(path.read_text())
                document['services']['components'].append('telepus-portal-refresh')
                path.write_text(json.dumps(document))
                with patch.object(loaded_modules, 'loaded', return_value={}), \
                        patch.object(paired, 'control', return_value=
                            'ActiveState=' + state + '\nUnitFileState=disabled') as control, \
                        patch.object(paired, 'health', return_value={'ok': True}):
                    result = paired.activate(root,
                        ['management_portal/hatg/instruction_renames.py'], 'renamed')
                self.assertIn('telepus-portal-refresh', result['quiesced'])
                self.assertIn('resource', result['quiesced'])
                calls = control.call_args_list
                last_stop = max(i for i, c in enumerate(calls) if c.args[0] == 'stop')
                first_restart = min(i for i, c in enumerate(calls) if c.args[0] == 'restart')
                self.assertLess(last_stop, first_restart)

    def test_service_processes_record_lazily_imported_portal_modules(self):
        from management_common import loaded_modules
        with tempfile.TemporaryDirectory() as directory:
            folder = loaded_modules.directory(Path(directory))
            env = {**os.environ, loaded_modules.DIRECTORY_ENV: str(folder),
                   loaded_modules.COMPONENT_ENV: "resource",
                   "PYTHONPATH": str(Path(__file__).resolve().parents[2])}
            script = ("import sys\n"
                      "from management_common import loaded_modules\n"
                      "loaded_modules.track()\n"
                      "import management_common.format_tags\n"
                      "print(len(loaded_modules.loaded(loaded_modules.directory(sys.argv[1]))['resource']))\n"
                      "sys.stdout.flush(); sys.stdin.read()\n")
            with subprocess.Popen([sys.executable, "-c", script, directory], env=env, text=True,
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE) as process:
                self.assertGreater(int(process.stdout.readline()), 1)
                names = loaded_modules.loaded(folder)["resource"]
                self.assertIn("management_common.loaded_modules", names)
                self.assertIn("management_common.format_tags", names)
                self.assertNotIn("json", names)
                process.communicate("")
            # A record of a process that has exited is dropped.
            self.assertEqual(loaded_modules.loaded(folder), {})
            self.assertEqual(list(folder.iterdir()), [])
        self.assertEqual(loaded_modules.module_name("management_portal/execution/__init__.py"),
                         "management_portal.execution")
        self.assertIsNone(loaded_modules.module_name("scripts/tfi_dev.py"))

    def test_restart_uses_one_shared_pool_and_selected_web(self):
        self.assertEqual(restart_components("dev", ["web", "lineage"]), ["dev-web", "society"])
        self.assertEqual(restart_components("release", ["web", "lineage"]), ["web", "society"])
        with self.assertRaises(ValueError):
            restart_components("dev", ["postgres"])

    def test_explicit_restart_waits_for_a_fresh_replacement_worker(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "runtime").mkdir()
            write_pair(root)
            health_path = root / "runtime/worker-health.json"
            old = {"ok": True, "updated_at": 100, "current": {"worker_id": "old", "build_id": "same"}}
            new = {"ok": True, "updated_at": 102, "current": {"worker_id": "new", "build_id": "same"}}
            health_path.write_text(json.dumps(old))
            snapshots = iter([
                {**new, "updated_at": 100},  # Stale receipt must not satisfy this request.
                {**new, "ok": False},       # Replacement must be ready.
                new,
            ])
            def advance(_seconds):
                health_path.write_text(json.dumps(next(snapshots)))
            with patch.object(paired, "control") as control, \
                    patch.object(paired, "health", return_value={"ok": True}) as web, \
                    patch.object(paired.time, "time", return_value=101), \
                    patch.object(paired.time, "sleep", side_effect=advance) as sleep:
                result = paired.restart(root, "dev", ["execution-worker"])
            control.assert_called_once_with("kill", "--kill-whom=main", "--signal=USR1", "tfi-fixture-worker.service")
            self.assertEqual(sleep.call_count, 3)
            self.assertEqual(result["execution_worker"]["current"]["worker_id"], "new")
            web.assert_called_once_with(19001, "dev")

    def test_explicit_restart_does_not_accept_an_unchanged_healthy_worker(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "runtime").mkdir()
            (root / "runtime/worker-health.json").write_text(
                '{"ok":true,"updated_at":102,"current":{"worker_id":"old"}}')
            with patch.object(paired.time, "monotonic", side_effect=[0, 0, 2]), \
                    patch.object(paired.time, "sleep"):
                with self.assertRaisesRegex(RuntimeError, "has not activated a new Worker"):
                    paired.wait_worker_replacement(root, "old", requested_at=101, timeout_seconds=1)

    def test_generation_only_restart_keeps_reload_semantics(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            write_pair(root)
            with patch.object(paired, "control") as control, \
                    patch.object(paired, "health", return_value={"ok": True}):
                result = paired.restart(root, "dev", ["execution-worker"], force_worker_restart=False)
            control.assert_called_once_with("kill", "--kill-whom=main", "--signal=HUP", "tfi-fixture-worker.service")
            self.assertTrue(result["ok"])

    def test_publication_records_a_release_event_only_for_a_new_healthy_commit(self):
        """发布激活成功且 Release 提交变化时记录一次发布事件，提交未变或激活失败时不记录"""
        old, new = "a" * 40, "b" * 40
        for previous, ok, recorded in ((old, True, True), (new, True, False), (old, False, False)):
            with self.subTest(previous=previous, ok=ok), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                (root / "runtime").mkdir()
                (root / "runtime/development-activation.json").write_text(json.dumps({"commit": previous}))
                request = root / "runtime/request.json"
                receipt = root / "runtime/request-result.json"
                request.write_text(json.dumps({"commit": new, "paths": ["code/scripts/a.py"],
                                               "receipt": str(receipt), "parent_commit": old}))
                write_pair(root)
                with \
                        patch.object(paired.subprocess, "check_output", return_value=new + "\n"), \
                        patch.object(paired, "activate", return_value={"ok": ok, "commit": new}), \
                        patch.object(paired, "record_release",
                                     return_value={"ok": True, "sequence": 7}) as record:
                    result = paired.apply_request(root, request)
                self.assertEqual(record.call_count, int(recorded))
                if recorded:
                    self.assertEqual(record.call_args.args[2], new)
                    self.assertEqual(record.call_args.args[1]["parent_commit"], old)
                self.assertEqual(json.loads(receipt.read_text()).get("release_event"),
                                 {"ok": True, "sequence": 7} if recorded else None)
                self.assertEqual(result["requested_commit"], new)

    def test_service_command_preserves_explicit_restart_intent_for_a_pair(self):
        from scripts import portal_services
        for force in (False, True):
            with self.subTest(force=force), \
                    patch.object(paired, "configured_root", return_value=Path("/paired")), \
                    patch.object(paired, "restart", return_value={"ok": True}) as restart:
                portal_services.restart("dev", components=["execution-worker"], force_worker_restart=force)
                restart.assert_called_once_with(Path("/paired"), "dev", ["execution-worker"],
                    force_worker_restart=force)


if __name__ == "__main__":
    unittest.main()
