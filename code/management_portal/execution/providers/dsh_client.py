"""DSH process lifecycle at the Provider boundary. No Portal database access."""
from __future__ import annotations
from management_common.canonical_json import canonical_json_digest
from management_common.portal.paths import path as portal_path
from management_common.code_environment import provider_entry
from management_portal.execution.providers.session_features import MARKER as SESSION_CONTROLS

from management_common.file.lock import lock_stream
from management_common.file.permissions import atomic_write_private_bytes, read_private_bytes
from management_common.process.runtime import spawn_process, terminate_process_tree
import hashlib
import json
import os
import re
import shutil
from pathlib import Path
import subprocess
import sys
import time
from types import SimpleNamespace

import yaml

from management_portal.execution.native.transport import NativeAgentClient, NativeAgentError, NativeAgentUnavailable
from management_portal.execution.providers import dsh_provider_catalog
from management_portal.execution.providers.dsh_subagent_cards import DshSubagentCards
from management_common.provider.subagent_runs import STOPPING_METHOD
from management_portal.execution.resident.shell_environment import resident_identity_fingerprint, resident_process_environment
from management_portal.execution.providers.ai_provider_registry import shared_ai_provider_registry

RUNTIME = provider_entry("dsh_runtime_current")
STATE = portal_path("provider-state") / "dsh"
SOCKETS = portal_path("runtime") / "dsh"


def _runtime_modules(names):
    """Resolve npm exports in the installed program, without links from state."""
    result = subprocess.run([
        "node", "-e",
        "const fs=require('node:fs'); const r=require('node:module').createRequire(process.argv[1]);"
        "const names=JSON.parse(fs.readFileSync(0,'utf8'));"
        "process.stdout.write(JSON.stringify(Object.fromEntries(names.map(n=>[n,r.resolve(n)]))));",
        str(RUNTIME.resolve() / "package.json"),
    ], input=json.dumps(sorted(set(names))), capture_output=True, text=True, encoding="utf-8", timeout=30, check=True)
    return json.loads(result.stdout)


def _profile_code(profile, names):
    """Generated bridge files import the code owner's dependencies explicitly."""
    sources = {}
    imports = r"from (['\"])(@deepseek-ai/[^'\"]+)\1"
    for name in ("bridge.mjs", "api_provider.mjs"):
        selected = RUNTIME / name
        source = (selected if selected.is_file() else Path(__file__).resolve().parents[2] / "dsh_runtime" / name).read_text(encoding="utf-8")
        sources[name] = source
    dependencies = {match[1] for source in sources.values() for match in re.findall(imports, source)}
    modules = _runtime_modules(set(names) | dependencies)
    for name, source in sources.items():
        source = re.sub(imports, lambda match: "from " + json.dumps(Path(modules[match[2]]).as_uri()), source)
        source = source.replace("'./node_modules/@deepseek-ai/dsh/package.json'",
                                json.dumps((RUNTIME.resolve() / "node_modules/@deepseek-ai/dsh/package.json").as_uri()))
        (profile / name).write_text(source, encoding="utf-8")
    timing = RUNTIME / "request_timing.mjs"
    shutil.copyfile(timing if timing.is_file() else (Path(__file__).parents[3] / 'management_portal/dsh_runtime/request_timing.mjs'), profile / "request_timing.mjs")
    return modules


def credential_paths() -> tuple[Path, ...]:
    return (STATE,)


# DSH condenses older history when the context reaches this share of the
# model's window (its own default).  The Harness may ask for an earlier one.
DEFAULT_COMPACTION_RATIO = 0.8
# An on-demand compaction writes one summary with the session's model; Portal
# waits 10 minutes for an explicit compaction.
COMPACT_TIMEOUT_SECONDS = 1770.0


def _digest(value):
    return hashlib.sha256(value.encode()).hexdigest()[:32]


def _environment_digest(params) -> str:
    """The Resident environment (identity and Workspace variables) a process was launched with."""
    identity = resident_identity_fingerprint(params.get("resident_environment"))
    fingerprint = (params.get("mcp_projection") or {}).get("fingerprint")
    if fingerprint:
        identity = [identity, fingerprint]
    return canonical_json_digest(identity, compact=False)


def _mcp_patch(servers, module, env):
    """Append Cordis insert rows. Only generated variable names enter YAML expressions."""
    chunks = []
    for index, server in enumerate(sorted(servers, key=lambda item: item["name"])):
        transport = server["transport"]
        local = transport["type"] == "stdio"
        config = {"serverName": server["name"], "transport": "stdio" if local else "streamable-http",
                  "startupTimeoutMs": max(1, int(min(server["startup_timeout_seconds"], 60) * 1000)),
                  "failOnStartupError": False}
        for field in (("command", "args", "cwd") if local else ("url",)):
            if field in transport:
                config[field] = transport[field]
        if "tool_timeout_seconds" in server:
            config["toolCallTimeoutMs"] = max(1, int(server["tool_timeout_seconds"] * 1000))
        # JSON flow scalars keep user-controlled strings literal, including newlines and YAML tags.
        row = ("  - id: " + json.dumps("portal-mcp-" + server["name"]) + "\n"
               "    name: " + json.dumps(module) + "\n    config:\n")
        row += "".join(f"      {key}: {json.dumps(value)}\n" for key, value in config.items())
        field = "env" if local else "headers"
        if transport.get(field):
            row += f"      {field}:\n"
            for offset, (key, value) in enumerate(sorted(transport[field].items())):
                variable = f"PORTAL_MCP_{index}_{offset}"
                env[variable] = value
                row += f"        {json.dumps(key)}: !!js process.env.{variable}\n"
        chunks.append(row)
    return "".join(chunks)


def _read_text(path) -> str:
    try:
        return path.read_text()
    except OSError:
        return ""


def session_id_for(turn_id: str) -> str:
    return "dsh-" + _digest(turn_id)


def compaction_ratio(value) -> float:
    """A usable compaction threshold ratio, or 0 for "not requested"."""

    try:
        ratio = float(value or 0)
    except (TypeError, ValueError):
        return 0.0
    return round(min(0.95, max(0.05, ratio)), 3) if ratio > 0 else 0.0


def _launched(session_id) -> dict:
    """What the session's DSH process was last started with (``launch.json``)."""

    try:
        launched = json.loads((STATE / session_id / "launch.json").read_text())
    except (OSError, ValueError):
        return {}
    return launched if isinstance(launched, dict) else {}


def launched_compaction_ratio(session_id) -> float:
    """The threshold ratio the session's DSH process was last started with."""

    return compaction_ratio(_launched(session_id).get("threshold_ratio"))


def launched_with_subagents(session_id) -> bool | None:
    """Whether the session's DSH process was started with the subagent tool; ``None`` when unknown."""

    value = _launched(session_id).get("subagents")
    return value if isinstance(value, bool) else None


class DshClient:
    def _transport(self, session_id):
        if not session_id or not session_id.startswith("dsh-") or any(c not in "0123456789abcdefdsh-" for c in session_id):
            raise ValueError("Invalid DSH native session identity")
        return NativeAgentClient(SOCKETS / f"{_digest(session_id)}.sock")

    def _start(self, session_id, params):
        transport = self._transport(session_id)
        STATE.mkdir(parents=True, exist_ok=True, mode=0o700)
        SOCKETS.mkdir(parents=True, exist_ok=True, mode=0o700)
        root = STATE / session_id
        root.mkdir(exist_ok=True, mode=0o700)
        with (root / "launch.lock").open("a+") as lock, lock_stream(lock):
            # The process's shells keep the environment it started with. When
            # the Resident's Workspace bindings changed, an idle process is
            # relaunched so the next command sees the current variables.
            environment_marker = root / "environment.sha256"
            expected = _environment_digest(params)
            # Workspace path changes can restart an idle host. Ownership of
            # the persisted session must survive that restart and process exit.
            identity = resident_identity_fingerprint(params.get("resident_environment"))
            principal = json.dumps([identity.get("PORTAL_RESIDENT_ID"), identity.get("PORTAL_LINEAGE_ID")])
            owner_marker = root / "resident-owner.json"
            if owner_marker.exists() or owner_marker.is_symlink():
                if read_private_bytes(owner_marker) != principal.encode():
                    raise NativeAgentError("Resident identity mismatch")
            else:
                if environment_marker.exists() and _read_text(environment_marker) != expected:
                    raise NativeAgentError("Resident identity mismatch")
                atomic_write_private_bytes(owner_marker, principal.encode())
            try:
                transport._request("health", response_timeout=3)
                if _read_text(environment_marker) == expected:
                    return transport
                try:
                    transport._request("session/close", {"session_id": session_id}, response_timeout=30)
                except NativeAgentUnavailable:
                    pass
                except NativeAgentError:
                    return transport  # A running turn keeps its process.
                deadline = time.monotonic() + 30
                while time.monotonic() < deadline:
                    time.sleep(0.05)
                    try:
                        transport._request("health", response_timeout=3)
                    except NativeAgentUnavailable:
                        break
                else:
                    return transport
            except NativeAgentUnavailable:
                pass
            row = dsh_provider_catalog.profile(params["provider_profile"])
            credential = shared_ai_provider_registry.read_secret(shared_ai_provider_registry.secret_path(row))
            env, identity = resident_process_environment(params)
            base_url, auth = shared_ai_provider_registry.harness_endpoint(row, "anthropic_messages")
            # Web search is a request of its own to the route's Messages endpoint, with the route's key.
            env.update(DSH_HOME=str(root), DEEPSEEK_API_KEY=credential, DEEPSEEK_BASE_URL=base_url,
                       DEEPSEEK_SEARCH_BASE_URL=base_url + "/v1",
                       PORTAL_DSH_API_HEADERS=json.dumps(row.get("default_headers") or {}))
            profile = root / "profiles" / "portal-resident"
            profile.mkdir(parents=True, exist_ok=True)
            (profile / "package.json").write_text(json.dumps({"name": "portal-resident", "private": True,
                "dsh": {"profile": {"bundles": [], "patchReload": "startup"}}}))
            # Portal owns the bridge; the installed runtime owns only npm dependencies.
            bridge = profile / "ready_bridge.mjs"
            shutil.copyfile(Path(__file__).resolve().parents[2] / "dsh_runtime" / bridge.name, bridge)
            ipc_module = (Path(__file__).resolve().parents[3] / 'management_common/local_ipc.cjs')
            (profile / "local_ipc.cjs").write_text("module.exports = require(" + json.dumps(str(ipc_module)) + ");\n", encoding="utf-8")
            rows = []
            def plugin(name, config=None, **extra):
                rows.append({"id": name, "name": "@deepseek-ai/" + name, **({"config": config} if config else {}), **extra})
            # DSH 0.3 keeps the event types in dsh-session and provides the
            # two session services through separate plugins.
            packages = RUNTIME.resolve() / "node_modules/@deepseek-ai"
            sessions = (("dsh-session-data-persisted", "dsh-session-store")
                        if (packages / "dsh-session-store/package.json").is_file() else ("dsh-session",))
            for name in ("cordis-plugin-timer", "dsh-llm", *sessions, "dsh-session-projection", "dsh-tools", "dsh-agent"):
                plugin(name)
            # Native dispatch was renamed from executor to registry in 0.3.
            for dispatch in ("dsh-tool-registry-native", "dsh-tool-executor-native"):
                if (packages / dispatch / "package.json").is_file():
                    plugin(dispatch)
                    break
            plugin("dsh-system-prompt", {"includeHarnessIdentity": False, "includeRuntimeContext": False})
            models = []
            for model in shared_ai_provider_registry.harness_models(row):
                declared = shared_ai_provider_registry.model_entry(row, model)
                entry = {"id": model}
                if declared.get("context_window"):
                    entry["contextWindow"] = int(declared["context_window"])
                if declared.get("max_output_tokens"):
                    entry["maxTokens"] = int(declared["max_output_tokens"])
                models.append(entry)
            rows.append({"id": "portal-api", "name": str(profile / "api_provider.mjs"), "config": {
                "baseURL": base_url, "auth": auth, "models": models, "streamIdleTimeoutMs": 360000}})
            plugin("dsh-session-persistence-jsonl", {"root": str(root / "sessions"), "compression": "none"})
            # Without a compaction backend a DSH session only grows until the
            # model refuses it.  The ratio is fixed when the process starts.
            ratio = compaction_ratio(params.get("auto_compact_ratio")) or DEFAULT_COMPACTION_RATIO
            plugin("dsh-token-meter")
            plugin("dsh-compaction-tool-result-pruner")
            plugin("dsh-compaction-basic", {"thresholdRatio": ratio, "retainRatio": round(min(0.16, ratio / 2), 3)})
            # The Resident's "允许开启 sub agent": DSH's delegation tool, in the
            # foreground, so a child runs inside its tool call and the turn.
            subagents = params.get("allow_subagents") is not False
            (root / "launch.json").write_text(json.dumps({"threshold_ratio": ratio, "subagents": subagents}))
            plugin("dsh-session-checkpoint-policy")
            if (RUNTIME / SESSION_CONTROLS).is_file():
                plugin("dsh-goal")
            plugin("dsh-working-directory", {"defaultDirectory": params["cwd"]})
            plugin("dsh-sandbox-local")
            plugin("dsh-sandbox-policy", {"mode": "danger-full-access", "workspaceRoot": params["cwd"]})
            plugin("dsh-subprocess-local")
            plugin("dsh-terminal")
            plugin("dsh-terminal-bash", {"timeoutMs": 900000})
            plugin("dsh-tool-bash-persistent", {"timeoutMs": 900000})
            plugin("dsh-fs-local")
            plugin("dsh-tool-fs")
            # The tools the other Providers' models have besides the shell and
            # files: file search, a todo list, web search and fetch.
            plugin("dsh-tool-fs-search", {"sampleOverCapGlobResults": False})
            plugin("dsh-tool-todo", {"allowParallelInProgress": True})
            deepseek_search = row.get("provider") == "deepseek"
            plugin("dsh-web", {"fetchProvider": "http", **({"searchProvider": "deepseek-official"} if deepseek_search else {})})
            if deepseek_search:
                plugin("dsh-web-search-deepseek", {"apiKeyEnv": "DEEPSEEK_API_KEY"})
            plugin("dsh-web-fetch-http")
            plugin("dsh-tool-web", {"fetch": True, "search": deepseek_search, "searchTimeoutMs": 180000})
            if subagents:
                plugin("dsh-subagent")
                plugin("dsh-subagent-spawn-in-process", {"providerName": "spawn"})
                plugin("dsh-tool-subagent", {"provider": "spawn", "toolName": "subagent", "enableRunInBackground": False})
            plugin("dsh-agent-loop", {"agents": []})
            rows.append({"id": "portal-control", "name": str(bridge), "config": {
                "sessionId": session_id, "socketPath": str(transport.socket_path), "cwd": params["cwd"],
                "pythonExecutable": sys.executable,
                "route": params["provider_profile"],
                "identityFingerprint": hashlib.sha256(json.dumps(identity, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()}})
            names = [row["name"] for row in rows if row["name"].startswith("@deepseek-ai/")]
            servers = (params.get("mcp_projection") or {}).get("servers") or []
            mcp_module = "@deepseek-ai/dsh-mcp-client"
            if servers:
                names.append(mcp_module)
            modules = _profile_code(profile, names)
            for plugin_row in rows:
                if plugin_row["name"] in modules:
                    plugin_row["name"] = modules[plugin_row["name"]]
            patch = yaml.safe_dump([{"insert": rows}], sort_keys=False)
            if servers:
                patch += _mcp_patch(servers, modules[mcp_module], env)
            (profile / "cordis.patch.yml").write_text(patch, encoding="utf-8")
            launcher = RUNTIME / "node_modules/@deepseek-ai/dsh/lib/bin.js"
            if not launcher.is_file():
                raise RuntimeError("DSH runtime missing; install a validated shared DSH runtime")
            log_path = root / "runtime.log"
            with log_path.open("ab") as log:
                os.chmod(log_path, 0o600)
                host = (Path(__file__).resolve().parents[3] / 'management_common/process/host.py')
                process = spawn_process([sys.executable, "-I", str(host), "node", str(launcher), "--profile", "portal-resident"],
                    cwd=params["cwd"], env=env, stdin=subprocess.DEVNULL, stdout=log, stderr=log, kill_on_owner_exit=False)
            environment_marker.write_text(expected)
            try:
                deadline = time.monotonic() + 75
                while time.monotonic() < deadline:
                    if process.poll() is not None:
                        raise NativeAgentUnavailable(f"DSH startup failed; inspect {log_path}")
                    try:
                        transport._request("health", response_timeout=3)
                        return transport
                    except NativeAgentUnavailable:
                        time.sleep(.1)
                raise NativeAgentUnavailable(f"DSH startup timed out; inspect {log_path}")
            except BaseException:
                terminate_process_tree(process, timeout=30)
                raise

    def run_turn(self, *, event_callback=None, tool_callback=None, detach_requested=None, **params):
        """Run a turn, or attach to the running turn with this ``turn_id``.

        ``detach_requested`` lets a leaving Worker leave the turn running;
        ``reattach_turn`` marks an earlier attempt. If its turn ended, the
        bridge reports whether the Provider received the input.
        """
        params["model"], params["effort"] = self._settings(params)
        if not params.get("is_owner") or params.get("permission_profile") not in {"owner", "danger-full-access"}:
            raise ValueError("DSH profile requires an authorized full-access execution")
        # Use the same validated representation as the launch fingerprint,
        # including on reattachment to a process started by an earlier Worker.
        params["resident_environment"] = resident_identity_fingerprint(params.get("resident_environment"))
        session_id = params.get("session_id") or session_id_for(params["turn_id"])
        params["session_id"] = session_id
        transport = self._start(session_id, params)
        params.pop("mcp_projection", None)
        if event_callback:
            event_callback({"method": "thread/started", "params": {"thread": {"id": session_id}}})
            # The subagents' cards follow the events they come from.
            cards, provider_callback = DshSubagentCards(session_id), event_callback

            def event_callback(event):
                if event.get("method") != STOPPING_METHOD:
                    provider_callback(event)
                for card in cards.observe(event):
                    provider_callback(card)
        result = transport._request("turn/run", params, event_callback=event_callback, tool_callback=tool_callback,
                                    detach_requested=detach_requested)
        return SimpleNamespace(**result)


    def session_goal(self, params, argument):
        params = {**params, "resident_environment": resident_identity_fingerprint(params["resident_environment"])}
        params["model"], params["effort"] = self._settings(params)
        transport = self._start(params["session_id"], params)
        params.pop("mcp_projection", None)
        return transport._request("session/goal", {**params, "argument": argument})

    def fork_session(self, *, source_session_id, cwd, provider_profile, fork_key, at_seq=None, **options):
        # Only history crosses the fork. The new execution establishes its own shell identity.
        source = self._transport(source_session_id)
        target = session_id_for("fork:" + fork_key)
        if not fork_key:
            raise ValueError("Missing fork execution identity")
        result = source._request("session/fork", {"session_id": source_session_id, "provider_profile": provider_profile,
                                 "child_id": target, "at_seq": at_seq}, response_timeout=120)
        if result.get("session_id") != target:
            raise NativeAgentError("Unexpected fork session ID")
        original = STATE / source_session_id / "sessions"
        files = list(original.glob(f"*/{target}/session.v*.jsonl"))
        if not files:
            raise NativeAgentError("DSH did not persist the fork")
        child = STATE / target
        child.mkdir(mode=0o700, exist_ok=True)
        with (child / "launch.lock").open("a+") as lock, lock_stream(lock):
            for path in files:
                dest = STATE / target / "sessions" / path.relative_to(original)
                dest.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                # A completed fork may already have been resumed by a retried execution.
                if not dest.exists():
                    atomic_write_private_bytes(dest, path.read_bytes())
        return result

    def compact_session(self, *, session_key="", session_id, **params):
        """Compact an idle session's history now (what DSH's /compact runs).

        An older span of the history becomes one summary written by the
        session's model; the recent history stays.  ``compacted`` is false
        when DSH finds no span worth compacting.
        """

        params["model"], params["effort"] = self._settings(params)
        params["resident_environment"] = resident_identity_fingerprint(params.get("resident_environment"))
        request = {key: params[key] for key in (
            "cwd", "provider_profile", "model", "effort", "resident_environment") if key in params}
        return self._start(session_id, params)._request(
            "session/compact", {**request, "session_id": session_id}, response_timeout=COMPACT_TIMEOUT_SECONDS,
        )

    @staticmethod
    def _settings(params):
        from management_portal.execution.providers.catalog import AGENT_PROVIDERS
        return AGENT_PROVIDERS["dsh"].validate_settings(
            params["provider_profile"], params.get("model", ""), params.get("effort", ""))

    def steer(self, session_key, session_id, *, turn_id, text, control_id=""):
        """Give the running turn more input; DSH takes it at the turn's next step."""

        if not session_id or not turn_id:
            return {"steered": False, "reason": "no_active_turn"}
        try:
            return self._transport(session_id)._request("turn/steer", {
                "session_id": session_id, "turn_id": turn_id, "text": text, "control_id": control_id,
            }, response_timeout=30)
        except NativeAgentUnavailable:
            return {"steered": False, "reason": "dsh_unavailable"}

    def stop_subagent(self, session_key, session_id="", *, tool_use_id):
        """Stop one subagent the running turn's model started (its ``subagent`` call); the turn goes on."""

        if not session_id or not tool_use_id:
            return {"stopped": False, "reason": "unknown_subagent"}
        try:
            return self._transport(session_id)._request("subagent/stop", {
                "session_id": session_id, "tool_use_id": tool_use_id}, response_timeout=30)
        except NativeAgentUnavailable:
            return {"stopped": False, "reason": "dsh_unavailable"}
        except NativeAgentError as error:
            # A DSH process started before Portal could stop a subagent runs the bridge it started with.
            if "Unsupported native operation" in str(error):
                return {"stopped": False, "reason": "subagent_stop_unsupported"}
            raise

    def interrupt(self, session_key, session_id, *, turn_id=""):
        if not session_id:
            return {"interrupted": False}
        try:
            return self._transport(session_id)._request("turn/interrupt", {"session_id": session_id, "turn_id": turn_id}, response_timeout=15)
        except NativeAgentUnavailable:
            return {"interrupted": False}

    def close_session(self, session_key, session_id):
        if not session_id:
            return {}
        # Acknowledgement precedes native process exit. Serialize release with
        # startup so a following turn cannot attach to the dying socket.
        self._transport(session_id)  # validate before constructing any state path
        if not (STATE / session_id).is_dir():
            return {"closed": True}
        with (STATE / session_id / "launch.lock").open("a+") as lock, lock_stream(lock):
            transport = self._transport(session_id)
            try:
                result = transport._request("session/close", {"session_id": session_id}, response_timeout=30)
                deadline = time.monotonic() + 30
                while time.monotonic() < deadline:
                    time.sleep(0.05)
                    try:
                        transport._request("health", response_timeout=3)
                    except NativeAgentUnavailable:
                        return result
                raise RuntimeError("DSH native release has not completed")
            except NativeAgentUnavailable:
                return {"closed": True}


def shared_client():
    return DshClient()
