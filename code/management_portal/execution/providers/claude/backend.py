"""The Claude Code Adapter, on the Claude daemon's native agent socket.

What is Claude Code's own: aligning the daemon's live session with the
requested one, the compaction threshold in tokens, image input per route,
and reading compactions and usage from the session's transcript.
"""

from __future__ import annotations

import logging
from copy import copy
from dataclasses import replace
from pathlib import Path
from typing import Any, Mapping

from management_common.portal.paths import path as portal_path
from management_portal.execution.providers.claude_code_client import shared_client as shared_claude_client

from ...backend_contracts import BackendInvocation
from ..claude_code_client import ClaudeCodeError
from ...contracts import positive_int
from .transcript_compaction import claude_transcript_path, read_claude_latest_compaction
from ...harness.core import InvocationTransformResult
from ...native.session_compaction import NativeCompaction
from ...native.socket_backend import NativeSocketBackend
from ..catalog import AGENT_PROVIDERS
from ..turn_usage import ObservedTurnUsage, claude_turn_usage, read_claude_turn_usage

LOGGER = logging.getLogger(__name__)


class ClaudeBackend(NativeSocketBackend):
    provider_id = "claude"

    @classmethod
    def session_residue(cls, session_id, config_dir=""):
        # Host account directories are outside Portal resource ownership.
        if not config_dir:
            return []
        root = Path(config_dir).absolute()
        owned_roots = [portal_path(area) for area in ("provider-state", "lineages", "projects")]
        if not any(root.is_relative_to(area) and root != area for area in owned_roots):
            return []
        return [*(root / "projects").glob("*/" + session_id + ".jsonl"), *(root / "projects").glob("*/" + session_id)]

    @staticmethod
    def local_file_read_policy(invocation):
        from ...local_file_read import LocalFileReadAssessment as Assessment

        options = invocation.request.runtime_options
        if options.get("execution_constraints") is not None:
            return Assessment("unknown", "execution_constraints_unverified")
        # The daemon's _agent_options includes Read for both owner and reader.
        # Its _permission_mode only permits dontAsk and bypassPermissions.
        mode = str(options.get("permission_mode") or "dontAsk").strip()
        if mode == "bypassPermissions":
            return Assessment("available", "native_read_policy_allows")
        if mode == "dontAsk":
            return Assessment("unknown", "native_permission_requires_observation")
        return Assessment("blocked", "unsupported_native_permission_mode")

    def prepare_native_session(
        self, *, session_key: str, backend_session_id: str, options: Mapping[str, Any] | None = None,
    ) -> None:
        """Run the turn in the requested Claude session, not a stale live one.

        The daemon keeps one live Claude session per session key and reuses it
        while the session options stay the same.  After a session restart the
        key's binding names a new session; an idle live session that still
        holds the old one is closed so that the turn resumes the requested one.
        """

        if not backend_session_id:
            return
        try:
            client = self.client_factory()
            status = client.session_status(session_key, backend_session_id)
            loaded = str(status.get("session_id") or "")
            if (
                status.get("loaded")
                and not status.get("active")
                and loaded
                and loaded != backend_session_id
            ):
                client.close_session(session_key, loaded)
        except Exception:  # noqa: BLE001 - the daemon then keeps its previous behaviour
            LOGGER.warning(
                "Claude session %s could not be aligned for key %s",
                backend_session_id,
                session_key,
                exc_info=True,
            )

    def latest_compaction(self, session_id, config_dir):
        path = claude_transcript_path(config_dir, session_id) if config_dir else None
        value = read_claude_latest_compaction(path) if path else None
        return (NativeCompaction(value.boundary_uuid or value.fingerprint, value.created_at,
                                 value.retain_from, value.replacement_history) if value else None)

    def read_turn_usage(self, session_id, config_dir, since):
        path = claude_transcript_path(config_dir, session_id) if config_dir else None
        return read_claude_turn_usage(path, since=since) if path else None

    def turn_usage(self, result: Any, observed: ObservedTurnUsage | None) -> dict[str, Any]:
        return claude_turn_usage(result.usage, observed, getattr(result, "model_usage", None))

    def configure_auto_compact_threshold(
        self,
        *,
        invocation: BackendInvocation,
        threshold_percent: int,
        max_context_tokens: int = 0,
    ) -> InvocationTransformResult:
        """Set the context size from which Claude Code compacts by itself.

        Claude Code takes the size in tokens when its CLI starts.  The Adapter
        learns a model's context window only from a finished turn, so a share
        of the window alone cannot be turned into tokens; the policy's token
        bound can.
        """

        del threshold_percent
        tokens = positive_int(max_context_tokens)
        if invocation.request.operation != "turn":
            return InvocationTransformResult(invocation, False, "operation_not_supported")
        if not tokens:
            return InvocationTransformResult(invocation, False, "model_context_window_unavailable")
        options = dict(invocation.request.runtime_options)
        options["auto_compact_window_tokens"] = tokens
        return InvocationTransformResult(
            replace(invocation, request=replace(invocation.request, runtime_options=options)),
            True,
            "native_auto_compact_threshold_configured",
            {"auto_compact_token_limit": tokens},
        )

    def compaction_options(self, options: Mapping[str, Any], backend_session_id: str = "") -> dict[str, Any]:
        tokens = positive_int(options.get("auto_compact_window_tokens"))
        return {**({"auto_compact_window_tokens": tokens} if tokens else {}), **self._mcp_options}


    def deliver_turn_input(self, *, session_key, session_id, turn_id, items, control_id):
        if not any(item.get("type") in {"image", "localImage"} for item in items):
            return super().deliver_turn_input(session_key=session_key, session_id=session_id,
                                              turn_id=turn_id, items=items, control_id=control_id)
        texts = []
        media = []
        for item in items:
            kind = item.get("type")
            if kind == "text":
                texts.append(item["text"])
            elif kind == "localImage":
                media.append({"media_type": "image", "source_type": "local_path", "source": item["path"]})
            elif kind == "image":
                media.append({"media_type": "image", "source_type": "url", "source": item["url"]})
            else:
                return False, "unsupported_turn_input"
        def send_references():
            return super(ClaudeBackend, self).deliver_turn_input(session_key=session_key, session_id=session_id,
                                                                 turn_id=turn_id, items=items, control_id=control_id)

        if self._route and not AGENT_PROVIDERS["claude"].native_image_input(self._route):
            return send_references()
        try:
            result = self.client_factory().steer(
                session_key, session_id, turn_id=turn_id, text="\n\n".join(texts), control_id=control_id,
                input_media=media, provider_profile=self._route,
            )
        except ClaudeCodeError as error:
            if str(error) != "unsupported Claude Code backend method: turn/steer_media":
                raise
            return send_references()
        return bool(result.get("steered")), str(result.get("reason") or "")

    def media_options(self, invocation: BackendInvocation) -> dict[str, Any]:
        if not invocation.request.input_media:
            return {}
        route = invocation.session.backend_route_id or invocation.request.runtime_options.get("provider_profile")
        if not AGENT_PROVIDERS[self.provider_id].catalog(route)["capabilities"]["media"]:
            raise ValueError("Selected Claude route does not support images")
        return {"input_media": [item.to_payload() for item in invocation.request.input_media]}

    _route = ""
    _mcp_options = {}

    def execute(self, invocation, context):
        backend = copy(self)
        backend._route = (invocation.request.runtime_options.get("provider_profile")
                          or invocation.session.backend_route_id or AGENT_PROVIDERS["claude"].unqualified_route())
        resident = (getattr(invocation.request, "metadata", None) or {}).get("resident_id")
        if resident and invocation.request.operation in {"turn", "compact"}:
            from ...resident.mcp_projection import projected_mcp
            options = invocation.request.runtime_options
            projection = projected_mcp(resident, "claude", options)
            if projection["observations"]:
                config = (options.get("runtime_settings") or {}).get("capability_config") or {}
                required = {tool["ref"] for tool in config.get("tools", []) if tool.get("required")}
                for row in projection["observations"]:
                    context.emit("resident_mcp_observation", row)
                if any(row["ref"] in required for row in projection["observations"]):
                    raise ValueError("Required Claude MCP projection unavailable")
            if projection["servers"]:
                backend._mcp_options = {
                    "mcp_projection": projection,
                    "observe_mcp": lambda row: context.emit("resident_mcp_observation", row),
                }
        return super(ClaudeBackend, backend).execute(invocation, context)

    def interrupt(self, **kwargs):
        backend = copy(self)
        backend._route = (kwargs["backend_route_id"] or kwargs["runtime_options"].get("provider_profile")
                          or AGENT_PROVIDERS["claude"].unqualified_route())
        return super(ClaudeBackend, backend).interrupt(**kwargs)

    def client_factory(self):
        return shared_claude_client(self._route)
