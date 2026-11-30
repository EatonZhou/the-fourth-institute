"""Private Git worktree fixture for local publication checks."""

import importlib.util
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from tests.support.instance_test_support import write_instance

spec = importlib.util.spec_from_file_location(
    "tfi_dev", (Path(__file__).resolve().parents[2] / 'scripts/tfi_dev.py'))
dev = importlib.util.module_from_spec(spec)
spec.loader.exec_module(dev)


class WorkflowFixture:
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / "main"
        self.root.mkdir()
        dev.git(self.root, "init", "-b", "main")
        dev.git(self.root, "config", "user.email", "test@local.invalid")
        dev.git(self.root, "config", "user.name", "Test")
        (self.root / "file").write_text("base\n")
        (self.root / 'code/scripts').mkdir(parents=True)
        (self.root / 'code/scripts/bootstrap_portal').write_text('# fixture dependency bootstrap\n')
        (self.root / 'code/requirements.txt').write_text('')
        (self.root / 'code/scripts/build_frontend_assets.py').write_text('# fixture asset builder\n')
        dev.git(self.root, "add", "file", 'code')
        dev.git(self.root, "commit", "-m", "base")
        self.cfg = dev.init(self.root)
        self.work = Path(self.cfg["dev"])
        for root in (self.root, self.work):
            self.prepare_environment(root)
        # The worktrees are the code roots of the selected instance's deployments.
        instance = write_instance(Path(self.temp.name) / "site", code=self.root / "code")
        document = json.loads((instance / "instance.json").read_text())
        document["deployments"]["dev"] = {"kind": "dev", "code_root": str(self.work / "code"), "web_port": 19001}
        document["network"]["entry_port"] = 19000
        document["services"]["components"] += ["dev-web", "gateway"]
        (instance / "instance.json").write_text(json.dumps(document))
        environment = patch.dict(os.environ, {"PORTAL_INSTANCE_ROOT": str(instance)})
        environment.start()
        self.addCleanup(environment.stop)
        # This fixture's Git tree contains only synthetic publisher files, not
        # the application. Real snapshot/PG installation is covered separately.
        content = patch('scripts.portal_content_install.install_published_content',
                        return_value={'tools': {}, 'source': {'kind': 'fixture'}})
        self.content_install = content.start()
        self.addCleanup(content.stop)

    def publish(self, *args, **options):
        return dev.publish(*args, **{"activate": False, **options})

    def prepare_environment(self, root, *, key=None):
        from management_common.code_environment import environment_key
        environment = root / 'dependencies' / (key or environment_key(root / 'code')) / 'venv'
        python = environment / ('Scripts/python.exe' if os.name == 'nt' else 'bin/python')
        python.parent.mkdir(parents=True, exist_ok=True)
        python.touch()
        return environment.parent.name

    def change(self):
        (self.work / "file").write_text("changed\n")
        dev.git(self.work, "add", "file")
        dev.git(self.work, "commit", "-m", "private experiment")



class WorkflowHarness(WorkflowFixture, unittest.TestCase):
    """Publication fixture usable outside the WorkflowTest class."""
