"""Assemble the standalone Claude daemon and its registration-read dependencies."""
from pathlib import Path
import hashlib
import json
import re
import os
import subprocess
import tempfile
import shutil
import sys


MODULES = {
    "management_common": (
        "_process_posix",
        "_process_windows",
        "_windows_command",
        "account_concurrency",
        "backoff",
        "canonical_json",
        "clock",
        "code_environment",
        "configuration_files",
        "domain_database",
        "filesystem_paths",
        "host_instances",
        "lifetime_execution_lease",
        "loaded_modules",
        "local_ipc",
        "product_environment",
        "release_dependencies",
        "runtime_configuration",
        "secret_environment",
        "secure_paths",
        "socket_wait",
    ),
    "management_common/distribution": (
        "feature_manifest",
        "targets",
    ),
    "management_common/file": (
        "lock",
        "permissions",
    ),
    "management_common/instance": (
        "manifest",
    ),
    "management_common/operation": (
        "errors",
    ),
    "management_common/portal": (
        "database",
        "network",
        "paths",
    ),
    "management_common/postgres": (
        "admission",
        "advisory_sessions",
        "commit_observation",
        "connections",
        "database",
        "pool",
    ),
    "management_common/process": (
        "native",
        "runtime",
    ),
    "management_common/provider": (
        "account_paths",
        "subagent_runs",
    ),
    "management_common/service": (
        "components",
    ),
    "management_common/state": (
        "notifications",
        "registry",
    ),
    "management_common/site": (
        "config",
    ),
    "management_portal/execution/accounts": (
        "hosting",
        "paths",
        "registration_store",
        "registrations",
    ),
    "management_portal/execution/providers": (
        "account_declarations",
        "ai_provider_registry",
        "claude_account_usage",
        "claude_code_daemon",
        "claude_subagent_tasks",
        "claude_stream_adapter",
        "claude_input_media",
        "claude_message_identity",
        "claude_provider_catalog",
        "claude_runtime",
        "claude_tool_bridge",
        "failures",
        "jev_provider",
        "model_api_bridge",
        "model_api_store",
        "model_api_stream",
        "model_api_wire",
        "provider_transport_diagnostics",
    ),
    "management_portal/execution/providers/claude": (
        "usage_windows",
    ),
    "management_portal/execution/providers/model_api": (
        "api_protocols",
        "kinds",
    ),
    "management_portal/execution/resident": (
        "shell_environment",
    ),
    "management_portal/hatg": (
        "contracts",
    ),
    "management_portal/tools": (
        "tool_names",
    ),
}


def build_package(source: Path, destination: Path, version: str | None = None) -> None:
    for package, modules in MODULES.items():
        target = destination / package
        target.mkdir(parents=True, exist_ok=True)
        # Keep Web/Execution service import hooks out of the standalone daemon.
        parent = target.parent
        while parent != destination:
            (parent / "__init__.py").touch()
            parent = parent.parent
        (target / "__init__.py").write_text('"""Installed Claude adapter runtime."""\n')
        for module in modules:
            shutil.copyfile(source / package / f"{module}.py", target / f"{module}.py")
    for asset in ("resident_bin/ssh", "resident_workspace_env.bash"):
        relative = Path("management_portal") / asset
        (destination / relative).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source / relative, destination / relative)
    if version is None:  # Compatibility for the legacy, offline program relocation.
        version = (source / "management_portal/claude_app_server_version.txt").read_text().strip()
    (destination / "VERSION").write_text(version + "\n")


def stage_release(source: Path, directory: Path, sdk: Path, sdk_version: str, *, expected_cli: str | None = None) -> Path:
    """Validate adapter and SDK together before making their release selectable."""
    from management_portal.execution.providers.claude_runtime import provider_version, PROVIDER_REVISION
    from management_portal.execution.providers.runtime_paths import venv_python
    from packaging.version import Version

    sdk = sdk.resolve(strict=True)
    if sdk.parent != directory.resolve() or str(Version(sdk_version)) != sdk_version:
        raise ValueError("Expected a versioned SDK in the provider directory")
    with tempfile.TemporaryDirectory(prefix=".claude-provider-", dir=directory) as tmp:
        candidate = Path(tmp) / "package"
        build_package(source, candidate, "candidate")
        (candidate / "SDK_DIRECTORY").write_text(sdk.name + "\n")
        probe = subprocess.run([str(venv_python(sdk)), "-I", "-B", "-c",
                        "import sys; sys.path.insert(0, sys.argv[3]); from management_portal.execution.accounts.registrations import registrations; from management_portal.execution.accounts.hosting import account_home; from management_portal.execution.providers import claude_code_daemon as daemon; import claude_agent_sdk; assert claude_agent_sdk.__version__ == sys.argv[1]; assert daemon.APP_SERVER_VERSION == sys.argv[2]; assert daemon.APP_SERVER_PROTOCOL_VERSION == 1; from management_portal.execution.providers.claude_runtime import native_cli_path; import subprocess; print(subprocess.check_output([native_cli_path(), '--version'], text=True).strip())",
                        sdk_version, "candidate", str(candidate)], check=True, timeout=30,
                       env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
                       stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        cli = re.fullmatch(r"(\S+) \(Claude Code\)", probe.stdout.strip())
        if not cli:
            raise ValueError("Unexpected Claude Code version response")
        cli_version = str(Version(cli[1]))
        if expected_cli is not None and cli_version != expected_cli:
            raise ValueError("Bundled Claude Code differs from the advertised release")
        version = provider_version(cli_version)
        target = directory / f"claude-provider-{version}"
        (candidate / "VERSION").write_text(version + "\n")
        components = {"agent_sdk": sdk_version, "claude_code": cli_version, "revision": PROVIDER_REVISION}
        from management_portal.execution.providers.session_features import MARKER
        (candidate / MARKER).touch()
        (candidate / "COMPONENTS.json").write_text(json.dumps(components) + "\n")
        (candidate / ".portal-validated").write_text(version + "\n")
        try:
            candidate.rename(target)
        except OSError:
            if not target.is_dir():
                raise

            def contents(root):
                return {p.relative_to(root): hashlib.sha256(p.read_bytes()).digest()
                        for p in root.rglob("*") if p.is_file() and "__pycache__" not in p.parts}

            if contents(candidate) != contents(target):
                raise ValueError("Refusing to replace immutable Claude provider; bump PROVIDER_REVISION")
    return target
