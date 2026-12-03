from __future__ import annotations
from management_common.portal.paths import path as portal_path

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable


DEFAULT_SOCKET_PATH = (portal_path("runtime") / "s" / "claude-code-daemon.sock")
# A compaction writes its summary with the session's model: 2-5 minutes on a
# long history in the 2026-10-03 measurements.  Portal waits 30 minutes for an
# explicit compaction (RESIDENT_AGENT_CODEX_COMPACT_TIMEOUT_SECONDS).
COMPACT_TIMEOUT_SECONDS = 1770.0


class ClaudeCodeError(RuntimeError):
    pass


class ClaudeCodeUnavailable(ClaudeCodeError):
    pass


@dataclass
class ClaudeCodeTurnResult:
    session_id: str
    turn_id: str
    response: str
    usage: dict[str, Any]
    model_usage: dict[str, Any]
    duration_ms: int


from management_portal.execution.native.transport import NativeAgentClient
from .claude.permissions import DEFAULT_PRESET, MODES
from management_portal.execution.resident.shell_environment import LEGACY_WORKSPACE_FIELD, RESIDENT_IDENTITY_FIELDS, resident_session_environment


class ClaudeCodeClient(NativeAgentClient):
    error_type = ClaudeCodeError
    unavailable_type = ClaudeCodeUnavailable

    def __init__(self, socket_path: Path | str | None = None) -> None:
        self.socket_path = Path(socket_path) if socket_path is not None else portal_path("runtime") / "s/claude-code-daemon.sock"

    def health(self) -> dict[str, Any]:
        return self._request("health", response_timeout=9.0)

    def _resident_environment(self, value: dict[str, str] | None) -> dict[str, str]:
        environment = resident_session_environment(value)
        identity = {
            key: environment[key]
            for key in RESIDENT_IDENTITY_FIELDS
            if key in environment
        }
        if environment == identity:
            return environment
        health = self.health()
        if (health.get("capabilities") or {}).get("resident_session_environment"):
            return environment
        # Older account sockets predate capability negotiation. Revision 3
        # understands just the original workspace fields alongside the IDs.
        components = health.get("component_versions") or {}
        if int(components.get("revision") or 0) >= 3:
            identity.update((k, v) for k, v in environment.items() if LEGACY_WORKSPACE_FIELD.fullmatch(k))
        return identity

    def _native_mcp(self, projection, observe):
        if not projection or not projection["servers"]:
            return {}
        servers = projection["servers"]
        if not (self.health().get("capabilities") or {}).get("native_mcp"):
            for server in servers if observe else ():
                observe({"ref": server["ref"], "observation": "unknown", "reason": "provider_mcp_unsupported"})
            if any(server["required"] for server in servers):
                raise ClaudeCodeError("provider_mcp_unsupported")
            return {}
        return {"mcp_servers": servers, "mcp_fingerprint": projection["fingerprint"]}

    def session_command(self, command, params):
        if "resident_environment" in params:
            params = {**params, "resident_environment": self._resident_environment(params["resident_environment"])}
        return self._request("session/" + command, params, response_timeout=60)

    def account_usage(self, provider_profile: str, *, force_refresh: bool = False, native_refresh: bool = True) -> dict[str, Any]:
        # native_refresh=False reads only the cached turn events and /usage
        # result; it never starts a /usage read.
        return self._request("account/usage", {"provider_profile": provider_profile, "force_refresh": force_refresh,
                                               "native_refresh": native_refresh}, response_timeout=9.0)

    def run_turn(
        self,
        *,
        session_key: str,
        session_id: str,
        prompt: str,
        cwd: str,
        config_dir: str,
        provider_profile: str,
        model: str,
        is_owner: bool,
        permission_profile: str = "",
        permission_mode: str = "",
        system_prompt_append: str = "",
        add_dirs: list[str] | None = None,
        turn_id: str = "",
        effort: str = "",
        event_callback: Callable[[dict[str, Any]], None] | None = None,
        tools: list[dict[str, Any]] | None = None,
        tool_callback: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
        resident_environment: dict[str, str] | None = None,
        mcp_projection: dict | None = None,
        observe_mcp: Callable[[dict], None] | None = None,
        inherit_portal_database: bool = False,
        input_media: list[dict[str, str]] | None = None,
        auto_compact_window_tokens: int = 0,
        detach_requested: Callable[[], bool] | None = None,
        reattach_turn: bool = False,
        allow_subagents: bool = True,
    ) -> ClaudeCodeTurnResult:
        """Run a turn, or attach to the running turn with this ``turn_id``.

        ``detach_requested`` lets a leaving Worker leave the turn running
        (``NativeAgentDetached``); the next Worker's call with the same
        session key and turn id attaches to it.  ``reattach_turn`` marks a
        turn an earlier attempt started: a daemon that no longer has it
        reports whether the CLI received its input.
        """
        def on_event(event):
            if event.get("method") == "resident_mcp_observation":
                if observe_mcp:
                    observe_mcp(event["params"])
            elif event_callback:
                event_callback(event)

        result = self._request(
            "turn/run",
            {
                **self._native_mcp(mcp_projection, observe_mcp),
                "session_key": session_key,
                "session_id": session_id,
                "prompt": prompt,
                "cwd": cwd,
                "config_dir": config_dir,
                "provider_profile": provider_profile,
                "model": model,
                "effort": str(effort or ""),
                "is_owner": bool(is_owner),
                "permission_profile": str(permission_profile or ""),
                "permission_mode": str(permission_mode or MODES[DEFAULT_PRESET]),
                "system_prompt_append": str(system_prompt_append or ""),
                "add_dirs": add_dirs or [],
                "turn_id": turn_id,
                "tools": tools or [],
                "resident_environment": self._resident_environment(resident_environment),
                "inherit_portal_database": inherit_portal_database,
                "input_media": input_media or [],
                "auto_compact_window_tokens": int(auto_compact_window_tokens or 0),
                "allow_subagents": bool(allow_subagents),
                **({"reattach_turn": reattach_turn} if reattach_turn else {}),
            },
            event_callback=on_event,
            tool_callback=tool_callback,
            detach_requested=detach_requested,
        )
        return ClaudeCodeTurnResult(
            session_id=str(result.get("session_id") or session_id),
            turn_id=str(result.get("turn_id") or turn_id),
            response=str(result.get("response") or ""),
            usage=result.get("usage") if isinstance(result.get("usage"), dict) else {},
            model_usage=result.get("model_usage") if isinstance(result.get("model_usage"), dict) else {},
            duration_ms=int(result.get("duration_ms") or 0),
        )

    def steer(
        self,
        session_key: str,
        session_id: str = "",
        *,
        turn_id: str,
        text: str,
        control_id: str = "",
        input_media: list[dict[str, str]] | None = None,
        provider_profile: str = "",
    ) -> dict[str, Any]:
        """Give the running turn more input; Claude Code takes it after the current step."""

        return self._request("turn/steer_media" if input_media else "turn/steer", {
            **({"input_media": input_media, "provider_profile": provider_profile} if input_media else {}),
            "session_key": session_key, "session_id": session_id, "turn_id": turn_id,
            "text": text, "control_id": control_id,
        }, response_timeout=45.0)

    def compact_session(
        self,
        *,
        session_key: str,
        session_id: str,
        cwd: str,
        config_dir: str,
        provider_profile: str,
        model: str,
        is_owner: bool,
        permission_profile: str = "",
        permission_mode: str = "",
        add_dirs: list[str] | None = None,
        effort: str = "",
        resident_environment: dict[str, str] | None = None,
        mcp_projection: dict | None = None,
        observe_mcp: Callable[[dict], None] | None = None,
        inherit_portal_database: bool = False,
        auto_compact_window_tokens: int = 0,
        request_id: str = "",
        allow_subagents: bool = True,
    ) -> dict[str, Any]:
        """Compact the session's history now (Claude Code's ``/compact``).

        The settings start a CLI that resumes the session when none is live.
        Claude Code writes the summary with the session's model, which takes
        minutes on a long history.
        """

        return self._request("session/compact", {
            **self._native_mcp(mcp_projection, observe_mcp),
            "session_key": session_key,
            "session_id": session_id,
            "cwd": cwd,
            "config_dir": config_dir,
            "provider_profile": provider_profile,
            "model": model,
            "effort": str(effort or ""),
            "is_owner": bool(is_owner),
            "permission_profile": str(permission_profile or ""),
            "permission_mode": str(permission_mode or MODES[DEFAULT_PRESET]),
            "add_dirs": add_dirs or [],
            "resident_environment": self._resident_environment(resident_environment),
            "inherit_portal_database": inherit_portal_database,
            "auto_compact_window_tokens": int(auto_compact_window_tokens or 0),
            "request_id": request_id,
            "allow_subagents": allow_subagents,
        }, response_timeout=COMPACT_TIMEOUT_SECONDS)

    def stop_subagent(self, session_key: str, session_id: str = "", *, tool_use_id: str) -> dict[str, Any]:
        """Stop one subagent run the session's model started (its Agent call id); the turn goes on."""

        return self._request("subagent/stop", {
            "session_key": session_key, "session_id": session_id, "tool_use_id": tool_use_id,
        }, response_timeout=30.0)

    def interrupt(self, session_key: str, session_id: str = "", *, turn_id: str = "") -> dict[str, Any]:
        return self._request("turn/interrupt", {
            "session_key": session_key, "session_id": session_id, "turn_id": turn_id,
        }, response_timeout=30.0)

    def session_status(self, session_key: str, session_id: str = "") -> dict[str, Any]:
        return self._request(
            "session/status",
            {"session_key": session_key, "session_id": session_id},
            response_timeout=9.0,
        )

    def close_session(self, session_key: str, session_id: str = "") -> dict[str, Any]:
        return self._request(
            "session/close",
            {"session_key": session_key, "session_id": session_id},
            response_timeout=30.0,
        )

    def fork_session(
        self,
        *,
        source_session_id: str,
        cwd: str,
        config_dir: str,
        title: str = "",
        provider_profile: str = "",
    ) -> dict[str, Any]:
        return self._request(
            "session/fork",
            {
                "source_session_id": source_session_id,
                "cwd": cwd,
                "config_dir": config_dir,
                "title": title,
                "provider_profile": provider_profile,
            },
        )


def account_socket(instance, route: str) -> Path:
    from hashlib import sha256
    suffix = sha256(route.encode()).hexdigest()[:20]
    return instance.directory("runtime") / "s" / f"claude-{suffix}.sock"


def shared_client(route: str = "") -> ClaudeCodeClient:
    if route:
        from management_common.instance.manifest import load
        instance = load()
        if f"claude-account@{route}" in instance.document["services"]["components"]:
            path = account_socket(instance, route)
            if not path.with_suffix(".migrating").exists():
                return ClaudeCodeClient(path)

    return ClaudeCodeClient()
