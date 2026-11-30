"""安装预置案例选择与启动失败诊断。

:module: operations.deployment
:design: decision_d88306d0bd17
:profiles: local.fixture
:risk: no-external-side-effects
"""
import hashlib
import json
import os
from pathlib import Path, PureWindowsPath
import sys
import tempfile
import unittest
import zipfile
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO))
from prepare_install import prepare
from scripts import tfi_seed_selection as selection
from scripts import tfi_windows_launcher as launcher
from scripts.desktop_package import bundle_seed
from tests.cases.fixtures.published_seed import published_seed


class SeedSelection(unittest.TestCase):
    def test_base_archive_excludes_cases_before_extraction_and_fits_user_path(self):
        """真实基础包不含案例文件，用户路径下的准备及最终路径不触发长路径。"""
        seed = self.enterContext(published_seed(REPO))
        original = json.loads((seed / 'manifest.json').read_text())
        _, _, excluded = selection.plan(seed, original['engineering'], include_examples=False)
        with tempfile.TemporaryDirectory(dir='/tmp' if os.name != 'nt' else None) as temporary:
            root = Path(temporary)
            if os.name != 'nt':
                # Match the user's installation prefix while using real files.
                root /= 'p' * max(1, 53 - len(str(root)) - 1)
                root.mkdir()
            archive = root / 'base-seed.zip'
            bundle_seed(seed, archive, include_examples=False)
            (root / 'windows-package.json').write_text(json.dumps({
                'base_seed_sha256': hashlib.sha256(archive.read_bytes()).hexdigest()}))
            (root / 'installation-options.ini').write_text('[installation]\ninclude_examples=false\n')
            with zipfile.ZipFile(archive) as zipped:
                spec = json.loads(zipped.read('manifest.json'))
                self.assertFalse(any(name == p or name.startswith(p + '/')
                                     for name in zipped.namelist() for p in excluded))
                for row in spec['inventory']:
                    contents = zipped.read(row['path'])
                    self.assertEqual(len(contents), row['size'], row['path'])
                    self.assertEqual(hashlib.sha256(contents).hexdigest(), row['sha256'], row['path'])
            # The program's extraction and the default instance root's area copies.
            program = PureWindowsPath(r'C:\Users\weihaozhang\AppData\Local\TheFourthInstitute')
            instance = PureWindowsPath(r'C:\Users\weihaozhang\AppData\Local\TFI\instances\example_instance')
            paths = [program / '.build/w/engineering.pending' / row['path'] for row in spec['inventory']]
            paths += [instance / row['path'] for row in spec['inventory'] if row['path'].startswith('data/')]
            for path in paths:
                self.assertLess(len(str(path).encode('utf-16-le')) // 2, 260, str(path))
                self.assertLess(len(str(path.parent).encode('utf-16-le')) // 2, 248, str(path))
            # The launcher's check reads the selected engineering archive's inventory.
            with zipfile.ZipFile(launcher.selected_engineering(root, False), 'w') as zipped:
                zipped.writestr('manifest.json', json.dumps({'inventory': spec['inventory']}))
            if os.name != 'nt':
                self.assertIsNone(launcher.required_long_path(root, root=root / 'instances/example_instance'))
            deep = root / ('long-directory-' * 4)
            self.assertIsNotNone(launcher.required_long_path(root, root=deep / ('instance-' * 12)))

    def test_literal_parser_preserves_quotes_newlines_and_backslashes(self):
        """种子解析区分 SQL 转义和 JSON 转义，忽略正文中的语句。"""
        text = '''INSERT INTO "s"."t" ("a","b","c") VALUES ('it''s \\path',E'line\\nnext', '{"v":"x"}'::jsonb);
INSERT INTO "s"."t" ("a") VALUES ('body\nINSERT INTO "x"."y" ("z") VALUES (1);');'''
        rows = list(selection.inserts(text))
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0][3], {'a': "it's \\path", 'b': 'line\nnext', 'c': {'v': 'x'}})
        with self.assertRaisesRegex(ValueError, 'Unsupported'):
            list(selection.inserts('INSERT INTO other VALUES (1);'))

    def test_real_seed_excludes_owned_graph_and_retains_platform(self):
        """Optional project selection retains knowledge without copied runtime graphs."""
        from tests.cases.fixtures.published_seed import published_seed
        with published_seed(REPO) as seed:
            manifest = json.loads((seed / 'manifest.json').read_text())['engineering']
            planned, sql, paths = selection.plan(seed, manifest, include_examples=False)
            self.assertIsNone(sql)
            self.assertEqual(paths, {'data/projects/' + selection.LENIA_PROJECT})
            self.assertEqual([p['id'] for p in planned['minimal_seed']['projects']], ['AI员工'])
            self.assertEqual(selection.plan(seed, manifest, include_examples=True), (manifest, None, set()))

    def test_desktop_creates_from_the_engineering_selected_at_installation(self):
        """桌面创建实例时读取安装时的案例选择，使用对应的已准备工程。"""
        for included in (True, False):
            with self.subTest(included=included), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                (root / 'installation-options.ini').write_text('[installation]\ninclude_examples=' + str(included).lower())
                launcher.selected_engineering(root, included).write_bytes(b'archive')
                bundle = root / '.build/w/engineering/manifest.json'
                flow = launcher.DefaultStartup(root)
                with patch.object(flow, 'registered', return_value=False), \
                        patch.object(launcher, 'unpack_engineering', return_value=bundle) as unpack, \
                        patch.object(flow, 'execute') as execute:
                    flow.initialize()
                self.assertEqual(unpack.call_args.kwargs['included'], included)
                self.assertEqual(unpack.call_args.kwargs['archive'], launcher.selected_engineering(root, included))
                command = execute.call_args.args[0]
                self.assertEqual(command[2], 'create')
                self.assertEqual(Path(command[command.index('--engineering') + 1]), bundle)



class SeedDatabase(unittest.TestCase):
    def test_selected_seed_imports_with_all_constraints_and_no_dangling_nodes(self):
        """Real packaged code initializes an empty disposable PostgreSQL instance."""
        import os
        import subprocess
        from prepare_install import prepare
        bundle = prepare(REPO, target_platforms=['linux'], include_examples=False)
        with tempfile.TemporaryDirectory(prefix='minimal-install-') as temporary:
            root = Path(temporary) / 'instance'
            environment = {k: v for k, v in os.environ.items()
                           if not k.startswith(('PORTAL_', 'TFI_', 'PYTHONPATH'))}
            environment.update({k: v for k, v in os.environ.items()
                                if k.startswith('PORTAL_TEST_POSTGRES_')})
            environment.update(PYTHONPATH=str(bundle / 'code'), PYTHONDONTWRITEBYTECODE='1')
            result = subprocess.run([sys.executable, '-m', 'tests.cases.fixtures.minimal_seed_install',
                                     str(root), str(bundle / 'manifest.json')],
                                    cwd=bundle / 'code', env=environment, text=True, capture_output=True, timeout=120)
            self.assertEqual(result.returncode, 0, result.stderr[-4000:])
            self.assertNotIn('resource index refresh failed', result.stderr)
            receipt = json.loads(result.stdout.splitlines()[-1])
            self.assertTrue(receipt['current_schema'])
            self.assertTrue(receipt['retry_preserves_local_data'])
            self.assertFalse(receipt['extra_user_data'])
