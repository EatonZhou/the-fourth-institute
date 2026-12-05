"""Dev/Release Web share installed service identity, sockets and database.

:module: operations.deployment
:design: decision_08bb2d9141f9
:profiles: local.fixture
:risk: no-external-side-effects
"""
from tests.support.development_runtime_test_support import write_pair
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
from scripts.tfi_development_runtime import affected, restart_components, activation_state_eligible
from scripts import tfi_development_runtime as paired




@contextmanager
def control_fixture(*, active='active', enabled=True, stop_effect=None):
    with tempfile.TemporaryDirectory() as directory, patch.object(
            paired.instance_services, 'definition_directory', return_value=Path(directory)), patch.object(
            paired, 'control') as factory:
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
        from tests.support.instance_test_support import write_instance
        with tempfile.TemporaryDirectory() as directory:
            root = write_instance(Path(directory))
            with patch.dict(os.environ, {'PORTAL_INSTANCE_ROOT': str(root)}), \
                    patch('scripts.tfi_dev.configuration', side_effect=AssertionError('another instance discovered')):
                self.assertIsNone(paired.configured_root())
                write_pair(root)
                self.assertEqual(paired.configured_root(), root)

    def test_web_changes_code_and_port_without_changing_shared_identity(self):
        from management_common.instance.manifest import load
        from tests.support.instance_test_support import write_instance
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            release = load(write_instance(root / 'instance'))
            self.assertEqual(release.shared_deployment, 'release')
            instance = release.with_development(release.code_root(), root / 'dev/code', 19002, 19001)
            self.assertFalse(release.development_enabled)
            self.assertEqual(instance.instance_id, release.instance_id)
            self.assertEqual(instance.document['network'], release.document['network'])
            self.assertEqual(instance.code_root('release'), release.code_root())
            self.assertEqual(instance.web_bind, '127.0.0.1')
            self.assertEqual(instance.service_environment('web')['PORTAL_DEPLOYMENT'], 'release')
            self.assertEqual(instance.service_environment('dev-web')['PORTAL_DEPLOYMENT'], 'dev')
            self.assertEqual(instance.service_environment('worker'), {'PORTAL_INSTANCE_ROOT': str(instance.root)})
            self.assertEqual(instance.service_code('worker'), instance.code_root('dev'))
            self.assertEqual(instance.deployments['dev']['web_port'], 19001)

    def test_activation_targets_only_affected_application_components(self):
        loaded = {"resource": {"management_portal.resources.server", "management_portal.society_service.personal_ama"},
                  "execution": {"management_portal.execution.service"},
                  "society": {"management_portal.society_service.server", 'management_portal.execution.prompt.prompt_injection'},
                  "worker": {"management_portal.execution.worker", 'management_portal.execution.providers.codex_app_server_client'},
                  "web": {'management_portal.web.asgi', 'management_portal.execution.prompt.prompt_injection'},
                  "dev-web": {'management_portal.web.asgi'},
                  "gateway": {'management_portal.runtime.portal_deployment_router'}}
        self.assertEqual(affected(["code/core_skills/tfi-agent-rule/SKILL.md"], loaded), [])
        self.assertEqual(affected(["code/management_portal/static/portal_nav.js"], loaded), [])
        self.assertEqual(affected(["code/management_portal/society_service/server.py"], loaded), ["society"])
        self.assertEqual(affected(['code/management_portal/execution/prompt/prompt_injection.py'], loaded), ["society", "web"])
        self.assertEqual(affected(["code/management_portal/society_service/personal_ama.py"], loaded), ["resource"])
        self.assertEqual(affected(['code/management_portal/execution/providers/codex_app_server_client.py'], loaded), ["worker"])
        self.assertEqual(affected(['code/management_portal/features/paper/store.py'], loaded), [])
        self.assertEqual(affected(["code/management_portal/permission_system/temporary.py"], loaded), [])
        self.assertEqual(affected(["code/management_common/protocol.py"], loaded), [])
        missing = {k: v for k, v in loaded.items() if k != "worker"}
        self.assertEqual(affected(['code/management_portal/features/paper/store.py'], missing), ["worker"])
        self.assertEqual(affected(["code/management_portal/static/portal_nav.js"], missing), [])
        loaded["web"].add("scripts.portal_services")
        self.assertEqual(affected(["code/scripts/portal_services.py"], loaded), ["web"])
        loaded["web"].add("management_portal")
        self.assertEqual(affected(["code/management_portal/__init__.py"], loaded), ["web"])

    def test_code_activation_does_not_start_inactive_units_but_keeps_recovery(self):
        self.assertFalse(activation_state_eligible("society", {"active": "inactive"}, True))
        self.assertTrue(activation_state_eligible("worker", {"active": "inactive"}, True))
        self.assertTrue(activation_state_eligible("society", {"active": "active"}, True))
        self.assertTrue(activation_state_eligible("society", {"active": "failed"}, True))
        self.assertFalse(activation_state_eligible("telepus-telegram-router", {"active": "failed"}, False))
        self.assertTrue(activation_state_eligible("telepus-telegram-router", {"active": "failed"}, True))
        self.assertTrue(activation_state_eligible("society", {}, False))
        self.assertTrue(activation_state_eligible("society", {"active": "inactive"}, False, initial=True))

    def test_same_changed_path_mapping_keeps_active_match_and_avoids_inactive_start(self):
        changed = ["code/management_portal/society_service/server.py"]
        imports = {name: set() for name in (*paired.SHARED, "web", "dev-web", "gateway")}
        imports["society"] = {"management_portal.society_service.server"}
        old_targets = affected(changed, imports)
        self.assertEqual(old_targets, ["society"])
        new_targets = [name for name in old_targets
                       if activation_state_eligible(name, {"active": "inactive"}, True)]
        self.assertEqual(new_targets, [])
        active_targets = [name for name in old_targets
                          if activation_state_eligible(name, {"active": "active"}, True)]
        self.assertEqual(active_targets, old_targets)

    def test_activation_skips_inactive_shared_unit_and_recovers_failed_unit(self):
        from management_common import loaded_modules
        with tempfile.TemporaryDirectory() as directory:
            root = write_pair(Path(directory))
            imports = {name: set() for name in (*paired.SHARED, "web", "dev-web", "gateway")}
            imports["society"].add("management_portal.society_service.server")
            path = "code/management_portal/society_service/server.py"
            with patch.object(loaded_modules, "loaded", return_value=imports), \
                    control_fixture(active="inactive", enabled=True) as control, \
                    patch.object(paired, "health", return_value={"ok": True}):
                result = paired.activate(root, [path], "fixture")
            self.assertEqual(result["components"], [])
            control.restart.assert_not_called()

            with patch.object(loaded_modules, "loaded", return_value=imports), \
                    control_fixture(active="failed", enabled=True) as control, \
                    patch.object(paired, "health", return_value={"ok": True}):
                result = paired.activate(root, [path], "fixture")
            self.assertEqual(result["components"], ["society"])
            control.restart.assert_called_once_with("tfi-fixture-society.service")

    def test_initial_activation_respects_disabled_functional_services(self):
        with tempfile.TemporaryDirectory() as directory:
            root = write_pair(Path(directory))
            path = root / "instance.json"
            document = json.loads(path.read_text())
            optional = "telepus-telegram-router"
            document["services"]["components"].append(optional)
            path.write_text(json.dumps(document))
            for state in ("inactive", "failed"):
                with self.subTest(state=state), control_fixture(active=state, enabled=False), patch.object(
                        paired, "health", return_value={"ok": True}):
                    result = paired.activate(root, [], "installed", initial=True)
                    self.assertNotIn(optional, result["components"])
                    self.assertIn("worker", result["components"])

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
            imports.update({c: {'management_portal.features.telepus.router_store'} for c in installed})
            self.assertEqual(set(affected(['code/management_portal/features/telepus/feature.py'],
                                          imports, managed=(*paired.SHARED, *installed))), set(installed))
            self.assertEqual(affected(['code/management_portal/features/paper/feature.py'],
                                      imports, managed=(*paired.SHARED, *installed)), [])
            with patch.object(loaded_modules, 'loaded', return_value=imports), \
                    control_fixture() as control, \
                    patch.object(paired, 'health', return_value={'ok': True}):
                result = paired.activate(root, ['code/management_portal/features/telepus/router_store.py'], 'fixture')
            self.assertEqual(set(result['components']), set(installed))
            for component in installed:
                self.assertIn(unittest.mock.call.restart('tfi-fixture-' + component + '.service'), control.mock_calls)
            self.assertFalse(set(result['components']) & {'postgres', 'nats', 'provider-codex'})
            with patch.object(loaded_modules, 'loaded', return_value=imports), \
                    control_fixture(active='inactive', enabled=False) as control, \
                    patch.object(paired, 'health', return_value={'ok': True}):
                result = paired.activate(root, ['code/management_portal/features/telepus/router_store.py'], 'fixture')
            self.assertEqual(result['components'], [])
            for component in installed:
                self.assertNotIn(unittest.mock.call.restart('tfi-fixture-' + component + '.service'), control.mock_calls)





    def test_service_processes_record_lazily_imported_portal_modules(self):
        from management_common import loaded_modules
        with tempfile.TemporaryDirectory() as directory:
            folder = loaded_modules.directory(Path(directory))
            env = {**os.environ, loaded_modules.DIRECTORY_ENV: str(folder),
                   loaded_modules.COMPONENT_ENV: "resource",
                   "PYTHONPATH": str(Path(__file__).resolve().parents[3])}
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
                        patch.object(paired, "install_release_storage") as install, \
                        patch.object(paired, "record_release",
                                     return_value={"ok": True, "sequence": 7}) as record:
                    result = paired.apply_request(root, request)
                install.assert_called_once_with(root)
                self.assertEqual(record.call_count, int(recorded))
                if recorded:
                    self.assertEqual(record.call_args.args[2], new)
                    self.assertEqual(record.call_args.args[1]["parent_commit"], old)
                self.assertEqual(json.loads(receipt.read_text()).get("release_event"),
                                 {"ok": True, "sequence": 7} if recorded else None)
                self.assertEqual(result["requested_commit"], new)

    def test_delayed_activation_includes_deferred_and_later_publications(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "runtime").mkdir()
            write_pair(root)
            code = root / "checkout" / "code"
            code.mkdir(parents=True)

            def git(*args):
                return subprocess.check_output(["git", "-c", "user.name=fixture", "-c",
                    "user.email=fixture@example.invalid", *args], cwd=code.parent, text=True).strip()

            git("init", "-q")

            def publish(name):
                (code / name).write_text(name)
                git("add", "--", "code")
                git("commit", "-qm", name)
                return git("rev-parse", "HEAD")

            active = publish("base.py")
            deferred = publish("deferred.py")
            requested = publish("requested.py")
            latest = publish("later change.py")
            runtime = root / "runtime"
            paired.write(runtime / "development-activation.json", {"commit": active, "ok": True})
            request = runtime / "publication.json"
            paired.write(request, {"receipt": str(runtime / "result.json"), "commit": requested,
                                   "parent_commit": deferred, "paths": ["code/requested.py"]})
            with patch.object(paired, "load") as manifest, patch.object(paired, "install_release_storage"), \
                    patch.object(paired, "activate", return_value={"ok": True}) as activate, \
                    patch.object(paired, "record_release") as event:
                manifest.return_value.code_root.return_value = code
                event.return_value = {"ok": True}
                paired.apply_request(root, request)
                self.assertEqual(activate.call_args.args, (root, [
                    "code/deferred.py", "code/later change.py", "code/requested.py"], latest))
                self.assertEqual(event.call_args.args[1]["parent_commit"], active)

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


class ServiceActivationTest(unittest.TestCase):





    def test_ordinary_activation_preserves_worker_handoff_without_migration(self):
        with tempfile.TemporaryDirectory() as directory:
            root = write_pair(Path(directory))
            with patch.object(paired, 'affected', return_value=['worker']), \
                 control_fixture() as control, \
                 patch.object(paired, 'health', return_value={'ok': True}):
                result = paired.activate(root, ['code/scripts/tfi_development_runtime.py', 'code/management_portal/execution/worker_manager.py'], 'ordinary')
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

    def test_initial_activation_starts_all_installed_owners_without_migration(self):
        with tempfile.TemporaryDirectory() as directory:
            root = write_pair(Path(directory))
            with patch.object(paired.instance_services, 'refresh_installed_definitions') as refresh, control_fixture() as control, \
                 patch.object(paired.subprocess, 'run', side_effect=AssertionError('activation must not launch migration CLI')), \
                 patch.object(paired, 'health', return_value={'ok': True}):
                result = paired.activate(root, [], 'installed', initial=True)
            refresh.assert_called_once()
            self.assertEqual(result['components'], [*paired.SHARED, 'web', 'dev-web', 'gateway'])
            self.assertEqual(result['quiesced'], [])
            control.signal.assert_not_called()
            control.stop.assert_not_called()
            control.restart.assert_any_call('tfi-fixture-worker.service')

    def test_activation_starts_worker_already_stopped_by_maintenance(self):
        with tempfile.TemporaryDirectory() as directory:
            root = write_pair(Path(directory))
            for state in ('inactive', 'failed'):
                with self.subTest(state=state), \
                     patch.object(paired, 'affected', return_value=['worker']), \
                     control_fixture(active=state) as control, \
                     patch.object(paired, 'health', return_value={'ok': True}):
                    result = paired.activate(root, ['code/management_portal/execution/worker_manager.py'], 'maintained')
                self.assertEqual(result['components'], ['worker'])
                control.restart.assert_called_once_with('tfi-fixture-worker.service')
                control.signal.assert_not_called()
