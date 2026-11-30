"""The standalone daemon uses the same manifest without source import hooks.

:module: execution.providers
"""
import os
from pathlib import Path
import subprocess
import sys

from management_portal.execution.claude_app_server_package import build_package
from tests.support.instance_test_support import write_instance


def test_standalone_package_resolves_installed_paths_without_source_tree(tmp_path):
    instance = write_instance(tmp_path / 'instance')
    package = tmp_path / 'package'
    build_package(Path(__file__).resolve().parents[3], package)
    result = subprocess.run(
        [sys.executable, '-I', '-B', '-c',
         'import sys; sys.path.insert(0, sys.argv[1]); from management_common.portal.paths import path; print(path("runtime"))', str(package)],
        cwd=tmp_path, env={**os.environ, 'PORTAL_INSTANCE_ROOT': str(instance)},
        text=True, capture_output=True, timeout=20)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == str(instance / 'runtime')
    assert not (package / 'systemd').exists()


def test_standalone_package_contains_stream_adapter(tmp_path):
    import importlib

    from tests.support.claude_sdk_support import synthetic_sdk
    package = tmp_path / "package"
    build_package(Path(__file__).resolve().parents[3], package)
    adapter = package / "management_portal/execution/providers/claude_stream_adapter.py"
    assert adapter.is_file()
    compile(adapter.read_text(encoding="utf-8"), str(adapter), "exec")

    sdk = synthetic_sdk()
    previous_sdk = sys.modules.get("claude_agent_sdk")
    sys.modules["claude_agent_sdk"] = sdk
    sys.path.insert(0, str(package))
    try:
        module = importlib.import_module("management_portal.execution.providers.claude_stream_adapter")
        message = sdk.AssistantMessage(
            content=[sdk.TextBlock("child output")], model="model", parent_tool_use_id="agent-call", uuid="m1",
        )
        event = module._subagent_events(message, "turn", 1)[0]
        assert event["params"]["parentToolUseId"] == "agent-call"
        assert event["params"]["event"]["params"]["item"]["text"] == "child output"
    finally:
        sys.path.remove(str(package))
        sys.modules.pop("management_portal.execution.providers.claude_stream_adapter", None)
        sys.modules.pop("management_portal.execution.providers.claude_subagent_tasks", None)
        if previous_sdk is None:
            sys.modules.pop("claude_agent_sdk", None)
        else:
            sys.modules["claude_agent_sdk"] = previous_sdk
