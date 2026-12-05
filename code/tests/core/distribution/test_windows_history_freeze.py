"""发行安装与实例隔离回归。

:module: operations.deployment
:design: decision_d88306d0bd17
:profiles: local.fixture
:risk: no-external-side-effects"""
import os
import json
from pathlib import Path, PureWindowsPath
import socket
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from types import SimpleNamespace

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO / "code"))
from management_portal.distribution.history import verify_frozen


class WorkspacePathNormalization(unittest.TestCase):
    def test_windows_paths_match_imported_paths_and_reject_roots(self):
        """运行时路径与导入路径一致，盘符和 UNC 共享根不能登记为工作区。"""
        from management_portal.resources.workspace import store as workspace_store
        for raw in (r"C:\Users\安装 用户\workspace", r"\\server\share\workspace",
                    "C:\\", "\\\\server\\share\\", "relative\\workspace"):
            resolved = PureWindowsPath(raw)
            with self.subTest(path=raw), patch.object(workspace_store, "Path") as path:
                expanded = path.return_value.expanduser.return_value
                expanded.is_absolute.return_value = resolved.is_absolute()
                expanded.resolve.return_value = resolved
                if not resolved.is_absolute() or resolved.parent == resolved:
                    with self.assertRaises(ValueError):
                        workspace_store.canonical_path(raw)
                else:
                    self.assertEqual(workspace_store.canonical_path(raw), resolved.as_posix())
        with self.assertRaises(ValueError):
            workspace_store.canonical_path("/")


class HistoryFreezeIntegration(unittest.TestCase):
    def test_complete_public_seed_imports_with_windows_and_posix_paths(self):
        """完整公开 SQL 在 Windows 中文路径及 POSIX 路径下均可事务导入。"""
        import psycopg
        from scripts import tfi_release_install as installer

        from tests.fixtures.distribution_contract import seed as contract_seed
        seed = contract_seed(self.root / "contract")
        manifest = json.loads((seed / "manifest.json").read_text(encoding="utf-8"))["engineering"]
        original = (seed / manifest["database"]["path"]).read_text(encoding="utf-8")
        for name, prefix in (("seed_windows", "C:/Users/安装 用户/TheFourthInstitute"),
                             ("seed_posix", "/opt/tfi")):
            with self.subTest(platform=name):
                self.connection.execute(f"CREATE DATABASE {name}")
                # Instance files are area references; only the code directory is mapped.
                with patch.object(installer, "windows", return_value=name == "seed_windows"):
                    code = (PureWindowsPath if name == "seed_windows" else Path)(prefix) / "code"
                    mappings = installer.directory_replacements(manifest, code)
                sql = self.root / (name + ".sql")
                sql.write_text(installer.map_directories(original, mappings), encoding="utf-8",
                               newline="\r\n" if name == "seed_windows" else "\n")
                result = subprocess.run(
                    [str(self.bin / "psql"), "-h", str(self.root), "-p", str(self.port),
                     "-U", self.connection.info.user, "-d", name, "-X", "--single-transaction",
                     "--set", "ON_ERROR_STOP=1", "--file", str(sql)],
                    env=self.env, capture_output=True, timeout=180)
                self.assertEqual(result.returncode, 0, result.stderr.decode("utf-8", errors="replace"))
                with psycopg.connect(host=str(self.root), port=self.port, dbname=name,
                                      user=self.connection.info.user) as connection:
                    total, unmapped = connection.execute(
                        "SELECT count(*), count(*) FILTER (WHERE strpos(path, '${') > 0) "
                        "FROM workspace.workspaces").fetchone()
                    self.assertGreater(total, 0)
                    self.assertEqual(unmapped, 0)
                    self.assertTrue(verify_frozen(connection)["passed"])

    def test_workspace_schema_requires_offline_migration_and_checks_absolute_paths(self):
        """现行表支持盘符及 UNC，拒绝相对路径与根目录。"""
        import psycopg
        from management_portal.resources.workspace.store import WorkspaceStore

        connection = self.connection
        store = WorkspaceStore.__new__(WorkspaceStore)
        connection.execute('CREATE SCHEMA workspace_path_current')
        store.database = SimpleNamespace(schema="workspace_path_current")
        store.table = '"workspace_path_current".workspaces'
        with connection.transaction():
            store._initialize(connection)
        insert = ("INSERT INTO workspace_path_current.workspaces "
                  "(workspace_id,path,title,owner_id,created_at,updated_at) "
                  "VALUES (%s,%s,'test','test-owner',now(),now())")
        valid = ["/srv/工作区", "C:/Users/安装 用户/workspace", r"C:\Users\用户\workspace",
                 "//server/share/workspace", r"\\server\share\workspace"]
        for index, path in enumerate(valid, 1):
            connection.execute(insert, (f"workspace_{index:012x}", path))
        for path in ("", "relative/path", "C:relative", "/", "C:/", "C:\\",
                     "//server/share", "//server/share/", "\\\\server\\share\\"):
            with self.subTest(path=path), self.assertRaises(psycopg.errors.CheckViolation):
                with connection.transaction():
                    connection.execute(insert, ("workspace_ffffffffffff", path))
        statements = []
        def execute(sql, *args):
            statements.append(sql)
            return connection.execute(sql, *args)
        with connection.transaction():
            store._initialize(SimpleNamespace(execute=execute))
        self.assertFalse(any(sql.startswith("ALTER TABLE") for sql in statements))
        self.assertEqual(connection.execute("SELECT count(*) FROM workspace_path_current.workspaces").fetchone()[0],
                         len(valid))

    def test_windows_unicode_code_directory_mapping_roundtrips_through_postgres(self):
        """Windows 中文及空格的代码目录在 SQL、JSON 数据导入中保持原值。"""
        from scripts import tfi_release_install as installer

        root = PureWindowsPath("C:/Users/安装 用户/TheFourthInstitute")
        tokens = {"code_root": str(root / "code")}
        manifest = {"directory_mappings": [{"placeholder": "${code_root}", "root": "code_root", "path": "."}]}
        with patch.object(installer, "windows", return_value=True):
            mapped = installer.directory_replacements(manifest, root / "code")
        document = {key: "${" + key + "}/项目资料" for key in tokens}
        sql = installer.map_directories(
            "SELECT '" + json.dumps(document, ensure_ascii=False) + "'::jsonb", mapped)
        with self.connection.transaction():
            self.connection.execute("SET TRANSACTION READ ONLY")
            actual = self.connection.execute(sql).fetchone()[0]
        expected = {key: PureWindowsPath(path).as_posix() + "/项目资料" for key, path in tokens.items()}
        self.assertEqual(actual, expected)
        self.assertNotIn("\\", sql)

    @classmethod
    def setUpClass(cls):
        import psycopg
        from tests.core.management_common.postgres_test_database import start_disposable_cluster, _binary, _postgres_environment
        cls.connection = psycopg.connect(start_disposable_cluster(), autocommit=True)
        cls.root = Path(cls.connection.info.host)
        cls.port = cls.connection.info.port
        cls.bin = _binary('psql').parent
        cls.env = _postgres_environment()
        cls.connection.execute("""
            CREATE SCHEMA society;
            CREATE TABLE society.resident_execution_work(id int);
            CREATE TABLE society.conversation_input_states(state text);
            CREATE TABLE society.conversation_states(state_json jsonb, activity_json jsonb);
            CREATE TABLE society.lineage_program_work(lineage_id text,key text,collection text,secondary text,payload jsonb);
            CREATE TABLE society.lineage_nodes(node_id text,node_type text,lineage_id text);
            INSERT INTO society.conversation_input_states VALUES ('cancelled');
            INSERT INTO society.conversation_states VALUES
              ('{"working":false,"active_message_id":"","queue":{"items":[]}}','[]');
            INSERT INTO society.lineage_nodes VALUES ('source','event_source','lineage');
            INSERT INTO society.lineage_program_work VALUES ('lineage','source','event_sources','','{"paused":true}');
        """)

    @classmethod
    def tearDownClass(cls):
        from tests.core.management_common.postgres_test_database import stop_cluster
        cls.connection.close()
        stop_cluster(cls.root.parent)

    def test_gate_reads_frozen_rows_and_detects_consumable_work_without_rewriting(self):
        """安装与实例回归：gate reads frozen rows and detects consumable work without rewriting。"""
        connection = self.connection
        with connection.transaction():
            connection.execute("SET TRANSACTION READ ONLY")
            self.assertTrue(verify_frozen(connection)["passed"])
        connection.execute("INSERT INTO society.resident_execution_work VALUES (1)")
        connection.execute("UPDATE society.lineage_program_work SET payload='{}'")
        with connection.transaction():
            connection.execute("SET TRANSACTION READ ONLY")
            result = verify_frozen(connection)
        self.assertFalse(result["passed"])
        self.assertEqual(result["violations"]["society.resident_execution_work"], 1)
        self.assertEqual(result["violations"]["unpaused_event_sources"], 1)
        self.assertEqual(connection.execute("SELECT count(*) FROM society.resident_execution_work").fetchone()[0], 1)


if __name__ == "__main__":
    unittest.main()
