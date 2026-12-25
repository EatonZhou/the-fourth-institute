"""The installed daemon must read registrations without importing the source tree.

:module: operations.runtime
"""
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory


def test_packaged_claude_runtime_imports_dependencies_without_source_tree(tmp_path):
    from management_portal.execution.claude_app_server_package import build_package

    code = "\nimport importlib\nfrom pathlib import Path\nimport sys\n\npackage = Path(sys.argv[1]).resolve()\nsys.path.insert(0, str(package))\nfor name in (\n    'management_common.provider.subagent_runs',\n    'management_common.loaded_modules',\n    'management_common.portal.paths',\n    'management_common.file.permissions',\n    'management_common.product_environment',\n    'management_common.instance.manifest',\n    'management_common.service.components',\n    'management_common.secure_paths',\n    'management_common.secret_environment',\n    'management_common.site.config',\n    'management_common.portal.network',\n    'management_common.file.lock',\n    'management_common.local_ipc',\n    'management_portal.execution.providers.model_api.api_protocols',\n    'management_portal.execution.providers.model_api_wire',\n    'management_portal.execution.providers.model_api_stream',\n    'management_portal.execution.providers.model_api_bridge',\n    'management_portal.execution.providers.jev_provider',\n    'management_portal.execution.providers.claude_account_usage',\n    'management_portal.execution.providers.claude_message_identity',\n    'management_portal.tools.tool_names',\n):\n    module = importlib.import_module(name)\n    assert Path(module.__file__).resolve().is_relative_to(package), name\nprint('runtime dependencies imported from standalone package')\n"
    with TemporaryDirectory(dir=tmp_path) as directory:
        package = Path(directory) / "runtime"
        build_package(Path(__file__).resolve().parents[3], package)
        result = subprocess.run([sys.executable, "-I", "-c", code, str(package)],
                                cwd=tmp_path, capture_output=True, text=True, timeout=30)
        assert result.returncode == 0, result.stderr
        assert result.stdout.strip() == "runtime dependencies imported from standalone package"


def test_packaged_claude_catalog_reads_registration_without_model_api(tmp_path):
    from management_portal.execution.accounts.registrations import create_registration
    from management_portal.execution.claude_app_server_package import build_package

    registration = create_registration({"account_id": "claude_packaged", "provider": "claude",
                         "kind": "subscription_login", "config": {"account_dir": str(tmp_path / "accounts" / "claude_packaged"),
                             "default_model": "sonnet", "models": [{"id": "sonnet"}]}}, "test")
    package = tmp_path / "runtime"
    build_package(Path(__file__).resolve().parents[3], package)
    from management_common.runtime_configuration import configuration
    code = """
import json
import os
from dataclasses import replace
from management_common.runtime_configuration import bind_configuration, configuration
bind_configuration(replace(configuration(), database_url=os.environ['PORTAL_POSTGRES_TEST_DSN'],
                           database_namespace=os.environ['FIXTURE_DB_NAMESPACE']))
from management_portal.execution.providers.claude_provider_catalog import profile
from management_portal.execution.providers import model_api_store
assert all(row['id'] != 'claude_packaged' for row, _ in model_api_store.apis())
entry = profile('claude_packaged')
print(json.dumps({key: entry[key] for key in ('id', 'kind', 'config_dir', 'default_model')}))
"""
    env = {**os.environ, "PYTHONPATH": str(package),
           "FIXTURE_DB_NAMESPACE": configuration().database_namespace}
    result = subprocess.run([sys.executable, "-c", code], cwd=tmp_path,
                            env=env, capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == {
        "id": "claude_packaged", "kind": "subscription_login", "default_model": "sonnet",
        "config_dir": registration["config"]["account_dir"]}
