"""How Portal checks, stages and switches the shared OpenCode runtime (``ProviderRuntime``)."""
from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

from management_portal.execution.providers import opencode_provider_catalog as catalog
from management_portal.execution.providers import opencode_sdk_build
from management_portal.execution.providers import updates as updates
from management_portal.execution.providers.updates import ProviderRuntime
from management_common.process.runtime import run_process


def agent_models(binary: Path, service: str, env: dict[str, str] | None = None, *, free: bool = False) -> list[dict]:
    """A service's active models that can call tools (``free``: only those that cost nothing).

    As ``opencode models <service> --verbose`` lists them.
    """

    text = updates.run_command(str(binary), "models", service, "--verbose", timeout=360, env=env)
    decoder, position, models = json.JSONDecoder(), 0, []
    while (start := text.find("{", position)) >= 0:
        row, position = decoder.raw_decode(text, start)
        cost = row.get("cost") or {}
        if row.get("status", "active") != "active" or (free and (cost.get("input") or cost.get("output"))):
            continue
        if not (row.get("capabilities") or {}).get("toolcall"):
            continue
        models.append({"id": row["id"], "name": row.get("name") or row["id"],
                       "context": int((row.get("limit") or {}).get("context") or 0),
                       "variants": sorted(row.get("variants") or {})})
    return models


class OpenCodeRuntime(ProviderRuntime):
    PACKAGE = "opencode-ai"
    session_controls_since = "1.19.6"
    release_editions = {"1.19.6": 3}

    def available(self) -> tuple[str, ...]:
        return (updates.npm_version(self.PACKAGE, "latest"),)

    def installed(self) -> tuple[str, ...]:
        marker = self.link() / ".portal-validated"
        return (marker.read_text().strip() if marker.is_file() else updates.linked_version(self.link(), "opencode-"),)

    def stage(self, versions: tuple[str, ...]) -> Path:
        (version,) = versions
        root = updates.RUNTIMES / f"opencode-{self.version_label(versions)}"
        binary = updates.npm_binary(root, "opencode")
        marker = root / ".portal-validated"
        if not marker.is_file():
            updates.run_command("npm", "install", "--global", "--prefix", str(root), "--omit=dev", "--no-audit",
                                "--no-fund", f"{self.PACKAGE}@{version}", timeout=3600)
            if version == opencode_sdk_build.VERSION:
                opencode_sdk_build.rebuild(root)
        if version == opencode_sdk_build.VERSION:
            package_root = root / ("node_modules" if os.name == "nt" else "lib/node_modules")
            recorded = (root / "OPENCODE_BUILD_SHA256").read_text(encoding="ascii").strip()
            if opencode_sdk_build.digest(package_root / "opencode-ai/bin/opencode.exe") != recorded:
                raise RuntimeError("OpenCode staged build fingerprint mismatch")
        # OpenCode runs in the directories Portal's sessions give it, never the host user's.
        with tempfile.TemporaryDirectory(prefix="opencode-stage-") as scratch:
            env = {**os.environ, "XDG_CONFIG_HOME": str(root / "config"), "XDG_DATA_HOME": scratch,
                   "XDG_STATE_HOME": scratch, "OPENCODE_DISABLE_AUTOUPDATE": "1"}
            if updates.run_command(str(binary), "--version", timeout=60, env=env) != version:
                raise RuntimeError("OpenCode staged version mismatch")
            # OpenCode prints its help on stderr.
            served = run_process([str(binary), "serve", "--help"], text=True, capture_output=True, timeout=60,
                                 check=True, env=env)
            if "--port" not in served.stdout + served.stderr:
                raise RuntimeError("OpenCode server contract changed")
            staged = {"version": version, "models": agent_models(binary, catalog.ZEN, env, free=True)}
            if not staged["models"]:
                raise RuntimeError("OpenCode lists no free models")
            for service in catalog.SERVICES.values():
                # OpenCode lists a service's models only when it has a key; listing sends no request.
                staged[service.name] = agent_models(binary, service.name, {**env, service.key_variable: "listing-only"})
        (root / "models.json").write_text(json.dumps(staged, indent=1) + "\n")
        self.mark_edition(root, version)
        marker.write_text(version + "\n")
        return root

    def link(self) -> Path:
        return updates.provider_entry("opencode_runtime_current")
