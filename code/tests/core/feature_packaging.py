"""Run optional-feature probes against an isolated copy of the installed code."""
from __future__ import annotations

from pathlib import Path
import shutil
import subprocess
import sys

from management_common.resource.identity import resource_declaration_paths
from management_portal.distribution.engineering import feature_slice
from management_common.distribution.feature_manifest import installed_features
from tests.support.runtime_configuration_support import child_database_environment

CODE = Path(__file__).resolve().parents[2]
CONFIGURE_PROBE = """
from tests.support.runtime_configuration_support import bind_child_database, configure_runtime
bind_child_database()
configure_runtime(local_services=frozenset({"resource", "society"}), resource_schema="resources",
                  isa_routing="local", notifications_enabled=False, watch_filesystem=False)
"""


def run_packaged_probe(tmp_path, script, *args, absent=(), timeout=45):
    """Use the distribution slicer so features and their declarations disappear together."""
    code = tmp_path / "code"
    src_features = CODE / "management_portal/features"
    enabled = {feature.key for feature in installed_features(src_features)} - set(absent)
    shutil.copytree(CODE, code, ignore=shutil.ignore_patterns(
        ".git", "node_modules", "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache",
    ))
    feature_slice(code, enabled)
    for key in absent:
        assert not (code / "management_portal/features" / key).exists(), key

    declarations = "config/resource-types"
    source_types = resource_declaration_paths(CODE / declarations)
    omitted_paths = {src_features / key for key in absent}
    expected_types = {path.relative_to(CODE) for path in source_types
                      if not any(path.is_relative_to(owner) for owner in omitted_paths)}
    assert {path.relative_to(code) for path in resource_declaration_paths(code / declarations)} == expected_types

    env = {**child_database_environment(), "PYTHONPATH": str(code)}
    return subprocess.run(
        [sys.executable, "-c", CONFIGURE_PROBE + script, *args], cwd=code, env=env,
        capture_output=True, text=True, timeout=timeout,
    )
