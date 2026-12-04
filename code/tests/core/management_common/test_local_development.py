"""共享 Dev 工作树、按文件快速发布与 Release 推送。

:module: operations.deployment
:design: decision_08bb2d9141f9
:profiles: local.fixture
:risk: no-external-side-effects
"""
import json
import os
import shutil
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from tests.support.publication_worktree_test_support import WorkflowFixture, dev
from tests.support.instance_test_support import write_instance

class WorkflowTest(WorkflowFixture, unittest.TestCase):

    def test_one_snapshot_build_per_selected_tree(self):
        from management_common import instance_seed
        from scripts import portal_frontend_assets, portal_seed_build

        code = Path(dev.__file__).resolve().parents[1]
        shutil.copytree(code.parent / instance_seed.SOURCE, self.work / instance_seed.SOURCE)
        inputs = ['config/distribution.json', 'management_common/instance_seed.py',
                  'management_common/distribution/targets.py']
        for name in inputs:
            path = self.work / 'code' / name
            path.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(code / name, path)
        with patch.object(portal_frontend_assets, 'prepared_snapshot', wraps=portal_frontend_assets.prepared_snapshot) as frontend, \
             patch.object(portal_seed_build, 'prepared_seed', wraps=portal_seed_build.prepared_seed) as seed:
            result = self.publish('seed', push=False, paths=(instance_seed.SOURCE, *['code/' + name for name in inputs]))
        tree = dev.git(self.root, 'rev-parse', result['commit'] + '^{tree}')
        frontend.assert_called_once_with(self.work, tree, 'code')
        seed.assert_called_once_with(self.work, tree)
        self.assertTrue((self.root / instance_seed.OUTPUT / 'manifest.json').is_file())

    def test_content_failure_reports_pushed_commit_and_retries_before_activation(self):
        (self.work / 'file').write_text('new publication')
        with patch('scripts.tfi_development_runtime.request_activation') as activate:
            from scripts.portal_content_install import ContentInstallationError
            partial = {'status': 'failed', 'failed_owner': 'templates', 'owners': {'permission': {'digest': 'installed'}}}
            self.content_install.side_effect = ContentInstallationError(partial)
            with self.assertRaisesRegex(RuntimeError, 'templates') as failed:
                self.publish('content', push=False, paths=('file',), activate=True)
            report = failed.exception.publication_report
            self.assertEqual(report['stage'], 'published_content')
            self.assertEqual(report['published_content'], partial)
            self.assertTrue(report['release_advanced'])
            self.assertFalse(report['ok'])
            self.assertEqual(dev.git(self.root, 'rev-parse', 'HEAD'), report['commit'])
            activate.assert_not_called()
            self.content_install.side_effect = None
            activate.return_value = {'receipt': 'fixture-receipt'}
            result = self.publish('retry content', push=False, activate=True)
            self.assertEqual(result['commit'], report['commit'])
            self.assertTrue(result['ok'])
            self.assertEqual(self.content_install.call_args.args[1], result['commit'])
            activate.assert_called_once()




    def test_missing_future_release_environment_refuses_before_merge_or_activation(self):
        """bootstrap 改动的依赖环境未准备时，推送及激活前拒绝，不改变 Release。"""
        base = dev.git(self.root, 'rev-parse', 'HEAD')
        (self.work / 'code/scripts/bootstrap_portal').write_text('# changed dependency bootstrap\n')
        # Dev was prepared, but preparing old Release would select its old key.
        key = self.prepare_environment(self.work)
        with patch('scripts.tfi_development_runtime.request_activation') as activation:
            with self.assertRaisesRegex(ValueError, 'Dependency environment missing'):
                self.publish('new bootstrap', push=False, paths=('code/scripts/bootstrap_portal',), activate=True)
            activation.assert_not_called()
        self.assertEqual(dev.git(self.root, 'rev-parse', 'HEAD'), base)
        self.assertEqual((self.root / 'code/scripts/bootstrap_portal').read_text(), '# fixture dependency bootstrap\n')
        self.prepare_environment(self.root, key=key)
        result = self.publish('prepared bootstrap', push=False)
        self.assertEqual(result['dependency_environments']['release']['fingerprint'], key)
        self.assertEqual(dev.git(self.root, 'rev-parse', 'HEAD'), result['commit'])

    def test_dependency_guard_covers_unpublished_ancestors_with_no_activation(self):
        """只发布业务文件且不激活，也必须检查随行祖先提交引入的依赖环境。"""
        (self.work / 'code/scripts/bootstrap_portal').write_text('# unpublished ancestor\n')
        dev.git(self.work, 'add', 'code/scripts/bootstrap_portal')
        dev.git(self.work, 'commit', '-m', 'dependency ancestor')
        (self.work / 'file').write_text('new business behavior')
        base = dev.git(self.root, 'rev-parse', 'HEAD')
        with self.assertRaisesRegex(ValueError, 'Dependency environment missing'):
            self.publish('business file', push=False, paths=('file',))
        self.assertEqual(dev.git(self.root, 'rev-parse', 'HEAD'), base)

    def test_release_fingerprint_uses_committed_sources_not_unrelated_dev_edits(self):
        """Release 按待发布提交选环境，Dev 按实际工作树选环境，未选中的编辑保持原样。"""
        from management_common.code_environment import environment_key
        released_key = environment_key(self.root / 'code')
        (self.work / 'code/scripts/bootstrap_portal').write_text('# unrelated draft\n')
        live_key = self.prepare_environment(self.work)
        (self.work / 'file').write_text('selected fix')
        result = self.publish('selected fix', push=False, paths=('file',))
        self.assertEqual(result['dependency_environments']['release']['fingerprint'], released_key)
        self.assertEqual(result['dependency_environments']['dev']['fingerprint'], live_key)
        self.assertNotEqual(released_key, live_key)
        self.assertEqual((self.work / 'code/scripts/bootstrap_portal').read_text(), '# unrelated draft\n')


    def test_publish_and_second_round(self):
        """Release 快进到 Dev 的普通提交，并可继续发布下一轮。"""
        self.change()
        first = self.publish("public fix", ["python3", "-c", "pass"], push=False)
        self.assertEqual((self.root / "file").read_text(), "changed\n")
        self.assertFalse(first["pushed"])
        self.assertIn("private experiment", dev.git(self.root, "log", "--format=%s"))
        (self.work / "second").write_text("next\n")
        dev.git(self.work, "add", "second")
        dev.git(self.work, "commit", "-m", "another private change")
        self.publish("next fix", ["python3", "-c", "pass"], push=False)
        self.assertEqual(dev.git(self.root, "rev-parse", "HEAD^{tree}"),
                         dev.git(self.work, "rev-parse", "HEAD^{tree}"))

    def test_dirty_main_is_preserved(self):
        """主分支的他人在途改动使发布停止且字节保持不变。"""
        self.change()
        (self.root / "file").write_text("someone else's work\n")
        with self.assertRaises(subprocess.CalledProcessError):
            self.publish("fix", ["python3", "-c", "pass"], push=False)
        self.assertEqual((self.root / "file").read_text(), "someone else's work\n")

    def test_failed_check_never_changes_main(self):
        """验证命令失败时不更改主分支提交。"""
        self.change()
        head = dev.git(self.root, "rev-parse", "HEAD")
        with self.assertRaises(subprocess.CalledProcessError):
            self.publish("fix", ["python3", "-c", "raise SystemExit(2)"])
        self.assertEqual(dev.git(self.root, "rev-parse", "HEAD"), head)

    def test_selected_file_can_include_other_work_and_leave_unrelated_dirty(self):
        """发布同文件全部修改及暂存内容，不等待其他文件完成。"""
        (self.work / "file").write_text("my fix\nother resident draft\n")
        (self.work / "unrelated").write_text("still editing\n")
        (self.work / "staged").write_text("already staged\n")
        dev.git(self.work, "add", "staged")
        result = self.publish("selected fix", push=False, paths=("file",))
        self.assertEqual((self.root / "file").read_text(), "my fix\nother resident draft\n")
        self.assertTrue((self.root / "staged").exists())
        self.assertFalse((self.root / "unrelated").exists())
        self.assertEqual((self.work / "unrelated").read_text(), "still editing\n")
        self.assertEqual(result["commit"], dev.git(self.work, "rev-parse", "HEAD"))

    def test_selected_chat_module_publishes_its_compatibility_unit(self):
        """选中一个 Chat 模块时，兼容单元从入口 import 闭包生成。"""
        static = self.work / "code/management_portal/static"
        static.mkdir(parents=True)
        page = '<script data-portal-script-group="chat-workspace"></script>\n'

        def connect(*modules):
            imports = [f'import part_{name} from "./chat_workspace_{name}.mjs";\n' for name in modules]
            (static / "portal_chat_workspace.mjs").write_text("".join(imports) + "// @classic\nexport default {};\n")
            for name in modules:
                (static / f"chat_workspace_{name}.mjs").write_text(f"// @classic Part_{name}\nexport default {{}};\n")

        for name in ("portal_chat_workspace.js", "chat_workspace_a.js"):
            (static / name).write_text("base\n")
        connect("a")
        (static.parent / "index.html").write_text(page)
        dev.git(self.work, "add", "code")
        dev.git(self.work, "commit", "-m", "chat")
        self.publish("chat", push=False)
        (static / "chat_workspace_a.js").write_text("calls b\n")
        (static / "portal_chat_workspace.js").write_text("creates b\n")
        (static / "chat_workspace_b.js").write_text("new module\n")
        connect("a", "b")
        (static.parent / "index.html").write_text(page + "<!-- unrelated -->\n")
        (self.work / "file").write_text("still editing\n")
        result = self.publish("chat module", push=False,
                             paths=("code/management_portal/static/chat_workspace_a.js",))
        released = self.root / "code/management_portal"
        self.assertEqual((released / "static/portal_chat_workspace.js").read_text(), "creates b\n")
        self.assertEqual((released / "static/chat_workspace_b.js").read_text(), "new module\n")
        self.assertIn('./chat_workspace_b.mjs', (released / "static/portal_chat_workspace.mjs").read_text())
        self.assertEqual((released / "index.html").read_text(), page)
        self.assertEqual((self.root / "file").read_text(), "base\n")
        self.assertEqual(result["release_unit_paths"], [
            "code/management_portal/static/chat_workspace_a.mjs",
            "code/management_portal/static/chat_workspace_b.js",
            "code/management_portal/static/chat_workspace_b.mjs",
            "code/management_portal/static/portal_chat_workspace.js",
            "code/management_portal/static/portal_chat_workspace.mjs",
        ])

    def test_unrelated_release_work_is_not_a_clean_tree_gate(self):
        self.change()
        (self.root / "local-note").write_text("keep me")
        self.publish("fix", push=False)
        self.assertEqual((self.root / "local-note").read_text(), "keep me")

    def test_release_divergence_does_not_overwrite_either_tree(self):
        self.change()
        (self.root / "foreign").write_text("release-only")
        dev.git(self.root, "add", "foreign")
        dev.git(self.root, "commit", "-m", "unexpected release edit")
        old = dev.git(self.root, "rev-parse", "HEAD")
        with self.assertRaises(subprocess.CalledProcessError):
            self.publish("fix", push=False)
        self.assertEqual(dev.git(self.root, "rev-parse", "HEAD"), old)
        self.assertEqual((self.work / "file").read_text(), "changed\n")

    def test_worktrees_come_from_the_instance_manifest_only(self):
        """Release 与 Dev 的位置只取自实例清单；Git 公共目录不保存配置，没有 Dev 部署时拒绝。"""
        configured = dev.configuration()
        self.assertEqual((configured["main"], configured["dev"]), (str(self.root), str(self.work)))
        common = Path(dev.git(self.root, "rev-parse", "--path-format=absolute", "--git-common-dir"))
        self.assertFalse((common / "tfi-development.json").exists())
        with tempfile.TemporaryDirectory() as directory:
            solo = write_instance(Path(directory) / "solo")
            with patch.dict(os.environ, {"PORTAL_INSTANCE_ROOT": str(solo)}):
                with self.assertRaisesRegex(ValueError, "no Dev deployment"):
                    dev.configuration()

    def test_publication_queues_activation_in_the_selected_instance(self):
        """发布完成后向所选实例排队激活，并返回回执位置。"""
        self.change()
        with patch("scripts.tfi_development_runtime.request_activation",
                   return_value={"receipt": "/receipt.json"}) as request:
            result = dev.publish("fix", push=False)
        self.assertEqual(request.call_args.args[0], Path(os.environ["PORTAL_INSTANCE_ROOT"]))
        self.assertEqual(result["health"], {"status": "pending", "receipt": "/receipt.json"})

    def test_dev_push_blocked_main_allowed(self):
        """本地远端只接收 main，拒绝推送 dev。"""
        remote = Path(self.temp.name) / "remote.git"
        subprocess.run(["git", "init", "--bare", str(remote)], check=True, capture_output=True)
        dev.git(self.root, "config", "remote.origin.url", str(remote))
        dev.git(self.root, "push", "origin", "main:main")
        with self.assertRaises(subprocess.CalledProcessError):
            dev.git(self.work, "push", "origin", "dev:dev")
        self.change()
        dev.git(self.root, "merge", "--ff-only", "dev")
        with self.assertRaises(subprocess.CalledProcessError):
            dev.git(self.work, "push", "origin", "main:main")
        self.assertEqual(dev.git(self.root, "ls-remote", "--heads", "origin", "dev"), "")


if __name__ == "__main__":
    unittest.main()
