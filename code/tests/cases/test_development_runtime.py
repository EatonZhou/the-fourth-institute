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
from contextlib import contextmanager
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


@contextmanager
def control_fixture(*, active='active', enabled=True, stop_effect=None):
    with patch.object(paired, 'control') as factory:
        control = factory.return_value
        control.status.return_value = {'active': active}
        control.is_enabled.return_value = enabled
        control.stop.side_effect = stop_effect
        yield control


@contextmanager
def linux_control(handler):
    from management_common.portal_service_control import ServiceControl
    def run(*args, check=True):
        return subprocess.CompletedProcess(args, 0, handler(*args[2:]), '')
    with patch.object(paired, 'control', return_value=ServiceControl(platform='linux', runner=run)):
        yield


class PairedRuntimeTest(unittest.TestCase):
    def setUp(self):
        # Unit activation tests never run host maintenance or service control.
        check_patch = patch.object(paired, 'check_isa_name_migration')
        check_patch.start()
        self.addCleanup(check_patch.stop)
        self.apply_patch = patch.object(paired, 'apply_isa_name_migration')
        self.apply = self.apply_patch.start()
        self.addCleanup(self.apply_patch.stop)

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
        loaded = {"resource": {"management_portal.resources.server", "management_portal.society_service.personal_ama"},
                  "execution": {"management_portal.execution.service"},
                  "society": {"management_portal.society_service.server", "management_portal.prompt_injection"},
                  "worker": {"management_portal.execution.worker", "management_portal.codex_app_server_client"},
                  "web": {"management_portal.asgi", "management_portal.prompt_injection"},
                  "dev-web": {"management_portal.asgi"},
                  "gateway": {"management_portal.portal_deployment_router"}}
        self.assertEqual(affected(["code/core_skills/tfi-agent-rule/SKILL.md"], loaded), [])
        self.assertEqual(affected(["code/management_portal/static/portal_nav.js"], loaded), [])
        self.assertEqual(affected(["code/management_portal/society_service/server.py"], loaded), ["society"])
        self.assertEqual(affected(["code/management_portal/prompt_injection.py"], loaded), ["society", "web"])
        self.assertEqual(affected(["code/management_portal/society_service/personal_ama.py"], loaded), ["resource"])
        self.assertEqual(affected(["code/management_portal/codex_app_server_client.py"], loaded), ["worker"])
        self.assertEqual(affected(["code/management_portal/paper_store.py"], loaded), [])
        self.assertEqual(affected(["code/management_portal/permission_system/temporary.py"], loaded), [])
        self.assertEqual(affected(["code/management_common/protocol.py"], loaded), [])
        missing = {k: v for k, v in loaded.items() if k != "worker"}
        self.assertEqual(affected(["code/management_portal/paper_store.py"], missing), ["worker"])
        self.assertEqual(affected(["code/management_portal/static/portal_nav.js"], missing), [])
        loaded["web"].add("scripts.portal_services")
        self.assertEqual(affected(["code/scripts/portal_services.py"], loaded), ["web"])
        loaded["web"].add("management_portal")
        self.assertEqual(affected(["code/management_portal/__init__.py"], loaded), ["web"])

    def test_activation_includes_installed_functional_services(self):
        from management_common import loaded_modules
        with tempfile.TemporaryDirectory() as directory:
            root = write_pair(Path(directory))
            path = root / 'instance.json'
            document = json.loads(path.read_text())
            installed = ['telepus-telegram-router', 'telepus-weixin-router', 'telepus-portal-refresh']
            document['services']['components'] += installed
            path.write_text(json.dumps(document))
            imports = {c: set() for c in (*paired.SHARED, "web", "dev-web", "gateway")}
            imports.update({c: {'management_portal.telepus.router_store'} for c in installed})
            with patch.object(loaded_modules, 'loaded', return_value=imports), \
                    control_fixture() as control, \
                    patch.object(paired, 'health', return_value={'ok': True}):
                result = paired.activate(root, ['code/management_portal/telepus/router_store.py'], 'fixture')
            self.assertEqual(set(result['components']), set(installed))
            for component in installed:
                self.assertIn(unittest.mock.call.restart('tfi-fixture-' + component + '.service'), control.mock_calls)
            self.assertFalse(set(result['components']) & {'postgres', 'nats', 'provider-codex'})
            with patch.object(loaded_modules, 'loaded', return_value=imports), \
                    control_fixture(active='inactive', enabled=False) as control, \
                    patch.object(paired, 'health', return_value={'ok': True}):
                result = paired.activate(root, ['code/management_portal/telepus/router_store.py'], 'fixture')
            self.assertEqual(result['components'], [])
            for component in installed:
                self.assertNotIn(unittest.mock.call.restart('tfi-fixture-' + component + '.service'), control.mock_calls)

    def test_instruction_rename_drains_old_owners_before_any_restart(self):
        from management_common import loaded_modules
        with tempfile.TemporaryDirectory() as directory:
            root = write_pair(Path(directory))
            with patch.object(loaded_modules, 'loaded', return_value={}), \
                    control_fixture() as control, \
                    patch.object(paired, 'health', return_value={'ok': True}):
                result = paired.activate(root,
                    ['code/management_portal/hatg/instruction_renames.py'], 'renamed')
            calls = control.mock_calls
            stops = [c.args[0] for c in calls if c[0] == 'stop']
            expected = ['gateway', 'dev-web', 'web', 'worker', 'society', 'execution', 'resource']
            self.assertEqual(stops, ['tfi-fixture-' + c + '.service' for c in expected])
            self.assertEqual(result['quiesced'], expected)
            last_stop = max(i for i, c in enumerate(calls) if c[0] == 'stop')
            first_restart = min(i for i, c in enumerate(calls) if c[0] == 'restart')
            self.assertLess(last_stop, first_restart)
            self.assertFalse(any(c[0] == 'signal' for c in calls))
            self.apply.assert_called_once()
            self.assertFalse(any(c[0] == 'stop' and any(x in str(c) for x in
                ('postgres', 'nats', 'provider-')) for c in calls))

    def test_instruction_rename_stop_failure_never_starts_migration_owners(self):
        from management_common import loaded_modules
        with tempfile.TemporaryDirectory() as directory:
            root = write_pair(Path(directory))
            def control_call(*args):
                if args == ('tfi-fixture-society.service',):
                    raise subprocess.CalledProcessError(1, args)
                return 'control-group'
            with patch.object(loaded_modules, 'loaded', return_value={}), \
                    control_fixture(stop_effect=control_call) as control, \
                    patch.object(paired, 'health', return_value={'ok': True}) as health:
                with self.assertRaises(subprocess.CalledProcessError):
                    paired.activate(root,
                        ['code/management_portal/hatg/instruction_renames.py'], 'renamed')
            self.assertFalse(any(c[0] in {'restart', 'start', 'signal'} for c in control.mock_calls))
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
                            control_fixture() as control, \
                            patch.object(paired, 'health', return_value={'ok': True}):
                        result = paired.activate(root, [prefix + path], 'contract-change')
                    self.assertIn('resource', result['quiesced'])
                    self.assertIn('society', result['quiesced'])
                    calls = control.mock_calls
                    stops = [i for i, call in enumerate(calls) if call[0] == 'stop']
                    restarts = [i for i, call in enumerate(calls) if call[0] == 'restart']
                    self.assertLess(max(stops), min(restarts))
                    self.assertFalse(any(call[0] == 'stop' and any(name in str(call) for name in
                                         ('postgres', 'nats', 'provider-')) for call in calls))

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
                        control_fixture(active=state, enabled=False) as control, \
                        patch.object(paired, 'health', return_value={'ok': True}):
                    result = paired.activate(root,
                        ['management_portal/hatg/instruction_renames.py'], 'renamed')
                self.assertIn('telepus-portal-refresh', result['quiesced'])
                self.assertIn('resource', result['quiesced'])
                calls = control.mock_calls
                last_stop = max(i for i, c in enumerate(calls) if c[0] == 'stop')
                first_restart = min(i for i, c in enumerate(calls) if c[0] == 'restart')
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
                      "import management_common.product_environment\n"
                      "print(len(loaded_modules.loaded(loaded_modules.directory(sys.argv[1]))['resource']))\n"
                      "sys.stdout.flush(); sys.stdin.read()\n")
            with subprocess.Popen([sys.executable, "-c", script, directory], env=env, text=True,
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE) as process:
                self.assertGreater(int(process.stdout.readline()), 1)
                names = loaded_modules.loaded(folder)["resource"]
                self.assertIn("management_common.loaded_modules", names)
                self.assertIn("management_common.product_environment", names)
                self.assertNotIn("json", names)
                process.communicate("")
            # A record of a process that has exited is dropped.
            self.assertEqual(loaded_modules.loaded(folder), {})
            self.assertEqual(list(folder.iterdir()), [])
        self.assertEqual(loaded_modules.module_name("management_portal/execution/__init__.py"),
                         "management_portal.execution")
        self.assertEqual(loaded_modules.module_name("scripts/tfi_dev.py"), "scripts.tfi_dev")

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
            with control_fixture() as control, \
                    patch.object(paired, "health", return_value={"ok": True}) as web, \
                    patch.object(paired.time, "time", return_value=101), \
                    patch.object(paired.time, "sleep", side_effect=advance) as sleep:
                result = paired.restart(root, "dev", ["execution-worker"])
            control.signal.assert_called_once_with("tfi-fixture-worker.service", "USR1")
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
            with control_fixture() as control, \
                    patch.object(paired, "health", return_value={"ok": True}):
                result = paired.restart(root, "dev", ["execution-worker"], force_worker_restart=False)
            control.signal.assert_called_once_with("tfi-fixture-worker.service", "HUP")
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


class ExplicitCutoverTest(unittest.TestCase):
    def test_preflight_failure_preserves_services_and_generation(self):
        with tempfile.TemporaryDirectory() as directory:
            root = write_pair(Path(directory))
            manifest = paired.load(root)
            generation = manifest.deployment_runtime('release') / 'generation.env'
            generation.parent.mkdir(parents=True, exist_ok=True)
            generation.write_text('PORTAL_BUILD_ID=existing\n')
            with patch.object(paired, 'runtime_python', return_value=Path('/owner/python')), \
                 patch.object(paired, 'management_env', return_value={}), \
                 patch.object(paired.subprocess, 'run', side_effect=subprocess.CalledProcessError(2, 'check')) as run, \
                 patch.object(paired, 'control') as control:
                with self.assertRaises(subprocess.CalledProcessError):
                    paired.activate(root, ['code/management_portal/society_service/server.py'], 'incoming')
            control.assert_not_called()
            self.assertEqual(run.call_count, 1)
            self.assertEqual(run.call_args.args[0][-1], '--check-isa-name-migration')
            self.assertEqual(run.call_args.kwargs['cwd'], manifest.service_code('society'))
            self.assertTrue(run.call_args.kwargs['check'])
            self.assertEqual(generation.read_text(), 'PORTAL_BUILD_ID=existing\n')

    def test_stop_apply_restart_order_and_failure(self):
        for failure in (None, 'resource', 'apply', 'worker'):
            with self.subTest(failure=failure), tempfile.TemporaryDirectory() as directory:
                root = write_pair(Path(directory))
                calls = []
                def control(*args):
                    calls.append(args)
                    if failure == 'resource' and args == ('restart','tfi-fixture-resource.service'):
                        raise RuntimeError('Resource startup failed')
                    if args[-1] == '--value':
                        return 'control-group'
                    if args[0] == 'show':
                        if failure == 'worker' and 'worker.service' in args[1]:
                            return 'ActiveState=active\nMainPID=123\nControlPID=0\nControlGroup=/old'
                        return 'ActiveState=inactive\nMainPID=0\nControlPID=0\nControlGroup='
                    return ''
                def apply(manifest):
                    calls.append(('apply',))
                    if failure == 'apply':
                        raise RuntimeError('blocked Effect')
                with patch.object(paired, 'check_isa_name_migration', side_effect=lambda _: calls.append(('check',))), \
                     linux_control(control), \
                     patch.object(paired, 'apply_isa_name_migration', side_effect=apply), \
                     patch.object(paired, 'health', return_value={'ok': True}) as health:
                    if failure:
                        with self.assertRaises(RuntimeError):
                            paired.activate(root, ['code/management_portal/society_service/server.py'], 'cutover')
                        self.assertFalse(any(c[0] == 'restart' and c[1] != 'tfi-fixture-resource.service' for c in calls))
                        health.assert_not_called()
                        self.assertFalse((root/'runtime/development-activation.json').exists())
                    else:
                        paired.activate(root, ['code/management_portal/society_service/server.py'], 'cutover')
                        apply_at = calls.index(('apply',))
                        self.assertLess(calls.index(('check',)), min(i for i,c in enumerate(calls) if c[0]=='stop'))
                        self.assertLess(max(i for i,c in enumerate(calls) if c[0]=='stop'), apply_at)
                        self.assertLess(calls.index(('restart','tfi-fixture-resource.service')), apply_at)
                        self.assertLess(apply_at, min(i for i,c in enumerate(calls) if c[0]=='restart' and c[1]!='tfi-fixture-resource.service'))
                        self.assertEqual(calls.count(('restart','tfi-fixture-resource.service')), 1)
                        self.assertIn(('stop', 'tfi-fixture-worker.service'), calls)
                    self.assertFalse(any(c[0]=='kill' for c in calls))

    def test_tool_cutover_runs_before_resource_restart(self):
        for fail in (False, True):
            with self.subTest(fail=fail), tempfile.TemporaryDirectory() as directory:
                root = write_pair(Path(directory))
                calls = []
                def control(*args):
                    calls.append(args)
                    if args[-1] == "--value":
                        return "control-group"
                    return "ActiveState=inactive\nMainPID=0\nControlPID=0\nControlGroup="
                def migrate(manifest, mode):
                    calls.append((mode,))
                    if fail and mode == "--preflight":
                        raise RuntimeError("preflight rejected")
                with linux_control(control), \
                     patch.object(paired, "run_tool_migration", side_effect=migrate), \
                     patch.object(paired, "check_isa_name_migration") as isa_check, \
                     patch.object(paired, "apply_isa_name_migration") as isa_apply, \
                     patch.object(paired, "health", return_value={"ok": True}):
                    paths = ["code/scripts/migrate_builtin_tools.py"]
                    if fail:
                        with self.assertRaisesRegex(RuntimeError, "preflight rejected"):
                            paired.activate(root, paths, "tools")
                        self.assertEqual(calls, [("--preflight",)])
                        self.assertFalse((paired.load(root).deployment_runtime("release") / "generation.env").exists())
                    else:
                        paired.activate(root, paths, "tools")
                        stops = [i for i, c in enumerate(calls) if c[0] == "stop"]
                        self.assertLess(calls.index(("--preflight",)), min(stops))
                        self.assertLess(max(stops), calls.index(("--apply",)))
                        self.assertLess(calls.index(("--apply",)), calls.index(("restart", "tfi-fixture-resource.service")))
                    isa_check.assert_not_called()
                    isa_apply.assert_not_called()

    def test_unsafe_kill_mode_prevents_all_stops(self):
        with tempfile.TemporaryDirectory() as directory:
            root = write_pair(Path(directory))
            with control_fixture() as control, \
                 patch.object(paired, 'check_isa_name_migration') as isa_check, \
                 patch.object(paired, 'run_tool_migration') as tools, \
                 patch.object(paired, 'apply_isa_name_migration') as apply:
                control.require_stop_barrier.side_effect = RuntimeError('KillMode')
                with self.assertRaisesRegex(RuntimeError, 'KillMode'):
                    paired.activate(root, [], 'initial', initial=True)
                isa_check.assert_called_once()
                self.assertEqual([c.args[1] for c in tools.call_args_list], ['--preflight'])
                apply.assert_not_called()
                self.assertFalse(any(c[0]=='stop' for c in control.mock_calls))

    def test_explicit_process_uses_society_environment_and_propagates_failure(self):
        with tempfile.TemporaryDirectory() as directory:
            manifest = paired.load(write_pair(Path(directory)))
            code = manifest.service_code('society')
            with patch.object(paired, 'management_env', return_value={'PATH':'/usr/bin'}), \
                 patch.object(paired, 'runtime_python', return_value=Path('/owner/python')), \
                 patch.object(paired.subprocess, 'run', side_effect=subprocess.CalledProcessError(1, 'owner')) as run:
                with self.assertRaises(subprocess.CalledProcessError):
                    paired.apply_isa_name_migration(manifest)
            args, kwargs = run.call_args
            self.assertEqual(args[0], ['/owner/python','-m','management_portal.society_service.server','--apply-isa-name-migration'])
            self.assertEqual(kwargs['cwd'], code)
            self.assertEqual(kwargs['env']['PORTAL_INSTANCE_ROOT'], str(manifest.root))
            self.assertEqual(kwargs['env']['PYTHONPATH'], str(code))
            self.assertTrue(kwargs['check'])

    def test_ordinary_activation_preserves_worker_handoff_without_migration(self):
        with tempfile.TemporaryDirectory() as directory:
            root = write_pair(Path(directory))
            with patch.object(paired, 'affected', return_value=['worker']), \
                 patch.object(paired, 'check_isa_name_migration') as check, \
                 patch.object(paired, 'run_tool_migration') as tools, \
                 control_fixture() as control, \
                 patch.object(paired, 'apply_isa_name_migration') as apply, \
                 patch.object(paired, 'health', return_value={'ok': True}):
                result = paired.activate(root, ['code/scripts/tfi_development_runtime.py', 'code/management_portal/execution/worker_manager.py'], 'ordinary')
            check.assert_not_called()
            tools.assert_not_called()
            apply.assert_not_called()
            self.assertEqual(result['quiesced'], [])
            self.assertIn(unittest.mock.call.signal('tfi-fixture-worker.service', 'HUP'), control.mock_calls)
            self.assertFalse(any(c[0]=='stop' for c in control.mock_calls))

    def test_stop_proof_requires_complete_empty_process_tree(self):
        safe = 'ActiveState=inactive\nMainPID=0\nControlPID=0\nControlGroup='
        for state in ('', safe.replace('MainPID=0','MainPID=23'),
                      safe.replace('ControlPID=0','ControlPID=24'),
                      safe+'old-scope', safe.replace('inactive','deactivating')):
            with self.subTest(state=state), linux_control(lambda *args: state):
                with self.assertRaisesRegex(RuntimeError, 'not fully exited'):
                    paired.control(None).require_stopped('fixture.service')
