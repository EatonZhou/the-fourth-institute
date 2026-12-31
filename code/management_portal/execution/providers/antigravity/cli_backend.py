"""Portal execution adapter for the official Antigravity CLI 1.5.18 ACP server."""
from __future__ import annotations

from contextlib import ExitStack, contextmanager, suppress
import re
import tempfile
import threading
import time

from management_common.terminal_status import canonical_status_spelling
from management_common.file.permissions import atomic_write_private_bytes
from management_common.provider.turn_artifacts import ToolEditArtifacts
from management_portal.execution.providers import antigravity_accounts as accounts
from management_portal.execution.providers.antigravity_client import AcpError, AcpTransportError, ToolServer
from management_portal.execution.providers.antigravity_runtime import supported_version
from management_portal.execution.providers.antigravity_account_host import connect_account
from management_portal.execution.providers.antigravity_input_media import prompt_content
from ...contracts import InputMedia
from ...turn_input_pump import TurnInputPump, text_input
from . import cli as antigravity_cli
from ...backend_contracts import BackendResult
from ...context.seed import context_seed, quote_context_seed, seed_reached_provider
from ...native.harness_tools import prepare_tools
from .history import BAD_REQUEST_MESSAGE, continuation_key, VERIFICATION_REQUIRED, _read_steps, _committed_checkpoints, _native_tail
from ..turn_usage import TOKEN_USAGE_KEYS, _CAMEL_KEYS, usage_payload
from ...resident.capability_assembly import require_offered_tools
from ...native.socket_backend import _report_tool_events, _observe_tool_edit_artifacts, record_native_compaction
from ...native.tool_events import tool_started, tool_completed
from ...turn_continuation import ProviderTurnEnded
from ..failures import ProviderOutcomeUnknown


class AntigravityVerificationRequired(RuntimeError):
    error_code = "google_verification_required"

    def __init__(self, sid):
        super().__init__(VERIFICATION_REQUIRED)
        self.error_details = {"retryable": False, "verification_session": sid}


class AntigravityBadRequest(RuntimeError):
    error_code = "provider_bad_request"

    def __init__(self, *, tools_started):
        super().__init__(BAD_REQUEST_MESSAGE)
        self.error_details = {"retryable": False, "tools_started": tools_started}


class AntigravityModelUnavailable(ValueError):
    error_code = "provider_model_unavailable"
    error_details = {"retryable": False}


def _raw_turn_usage(raw):
    """Normalize ACP session/prompt usage into Portal's canonical token usage."""
    if not isinstance(raw, dict):
        return {}
    inp = int(raw.get("inputTokens") or 0)
    cached = int(raw.get("cachedReadTokens") or 0)
    out = int(raw.get("outputTokens") or 0)
    thought = int(raw.get("thoughtTokens") or 0)
    total = int(raw.get("totalTokens") or 0)
    if thought > 0 and (not total or inp + out + thought <= total):
        out += thought
    total = total or (inp + out)
    usage = {
        "input_tokens": inp,
        "cached_input_tokens": cached,
        "output_tokens": out,
        "reasoning_output_tokens": thought,
        "total_tokens": total,
    }
    return {k: v for k, v in usage.items() if v > 0}


def _tool_arguments(item):
    """Translate ACP's documented file/command arguments to Portal's vocabulary."""
    name = item.get("title") or item.get("kind") or "Antigravity tool"
    raw = item.get("rawInput") or {}
    args = dict(raw) if isinstance(raw, dict) else {}
    path = next((args[k] for k in ("file_path", "path", "TargetFile", "target_file", "AbsolutePath", "absolute_path", "FilePath")
                 if isinstance(args.get(k), str)), "")
    if path:
        args["file_path"] = path
    if item.get("kind") == "execute":
        args["command"] = next((args[k] for k in ("command", "cmd", "CommandLine", "command_line")
                                if isinstance(args.get(k), str)), name)
        return "run_command", args
    # ACP includes the actual before/after text when available. Do not read a
    # file after the tool ran to invent its previous contents.
    diffs = [v for v in item.get("content", []) if v.get("type") == "diff"]
    if len(diffs) == 1 and isinstance(diffs[0].get("newText"), str):
        diff = diffs[0]
        args = {"file_path": diff["path"]}
        if isinstance(diff.get("oldText"), str):
            return "edit", {**args, "old_string": diff["oldText"], "new_string": diff["newText"]}
        return "write", {**args, "content": diff["newText"]}
    if name in {"create_file", "edit_file", "write_file", "write_to_file"}:
        content = next((args[k] for k in ("code_content", "CodeContent", "new_text", "content", "text")
                        if isinstance(args.get(k), str)), None)
        if path and content is not None:
            return "write", {"file_path": path, "content": content}
    if name == "replace_file_content" and path:
        old = args.get("TargetContent", args.get("target_content"))
        new = args.get("ReplacementContent", args.get("replacement_content"))
        if isinstance(old, str) and isinstance(new, str):
            return "edit", {"file_path": path, "old_string": old, "new_string": new,
                            "replace_all": args.get("AllowMultiple", args.get("allow_multiple")) is True}
    return name, args


def _active_steps(entries, title_key):
    if not isinstance(entries, list):
        return ()
    return tuple(dict.fromkeys(
        entry[title_key].strip() for entry in entries
        if isinstance(entry, dict) and entry.get("status") == "in_progress"
        and isinstance(entry.get(title_key), str) and entry[title_key].strip()
    ))


class _CliTurn:
    """Project notifications only for the prompt currently in flight."""

    provider_id = "antigravity"

    def __init__(self, invocation, context, env, route, session_id):
        self.invocation = invocation
        self.request = invocation.request
        self.context = context
        self.env = env
        self.route = route
        self.sid = session_id
        self.turn_id = self.request.execution_id
        self.compact = self.request.operation == "compact"
        self.active_turn = False
        self.accepted = False
        self.input_pump = None
        self.segment = 0
        self.text_parts = []
        self.message_id = None
        self.active_steps = ()
        self.last_commentary = ""
        self.progress_index = 0
        self.progress_calls = set()
        self.tools = {}
        self.completed_tools = set()
        self.tool_edits = ToolEditArtifacts(self.request.cwd)
        self.context_usage = {}
        self.context_window = 0
        self.start_idx = -1
        self.checkpoint_cursor = None
        self.checkpoint_recorded = False
        self.checkpoint_lock = threading.Lock()
        self.command_list_received = threading.Event()
        self.compact_offered = False

    def emit(self, method, **params):
        event = {"method": method, "params": {"threadId": self.sid, "turnId": self.turn_id, **params}}
        self.tool_edits.observe(event)
        _report_tool_events(self.invocation, [event])
        self.context.observe_provider_event(event, provider=self.provider_id, backend_session_id=self.sid, backend_route_id=self.route)

    def accept(self):
        if not self.accepted:
            self.context.bind_input(provider=self.provider_id, backend_session_id=self.sid, turn_id=self.turn_id, backend_route_id=self.route)
            self.emit("turn/started", turn={"id": self.turn_id})
            self.accepted = True
            if self.input_pump:
                self.input_pump.turn_started(self.turn_id)

    def complete_tool(self, tool_id, item):
        name, arguments = _tool_arguments(item)
        event = tool_completed(tool_id, name, arguments, item.get("rawOutput", item.get("content", [])),
                               failed=item["status"] == "failed", cwd=self.request.cwd)
        self.emit(event["method"], **event["params"])
        self.completed_tools.add(tool_id)

    def flush_commentary(self):
        if not self.text_parts:
            return
        text = "".join(self.text_parts)
        if not self.compact and text.strip():
            self.emit("item/completed", item={"id": f"{self.turn_id}:answer:{self.segment}",
                                              "type": "agentMessage", "text": text, "phase": "commentary"})
            self.last_commentary = text.strip()
        self.text_parts.clear()
        self.message_id = None
        self.segment += 1

    def report_progress(self, text):
        # Only authored summaries enter chat. Keep them independent of streamed
        # answer IDs and the buffer used to decide whether a final answer exists.
        if self.compact or not isinstance(text, str):
            return
        text = text.strip()
        if not text or text == self.last_commentary or "```" in text:
            return
        self.progress_index += 1
        self.emit("item/completed", item={"id": f"{self.turn_id}:progress:{self.progress_index}",
                                          "type": "agentMessage", "text": text, "phase": "commentary"})
        self.last_commentary = text

    def report_steps(self, entries, title_key):
        current = _active_steps(entries, title_key)
        for title in current:
            if title not in self.active_steps:
                self.report_progress(title)
        self.active_steps = current

    def report_tool_progress(self, tool_id, item):
        # agy 1.6.6 carries authored progress in native tool inputs. The
        # arguments may arrive after the start or recur on every notification.
        raw = item.get("rawInput")
        if (tool_id in self.progress_calls or not isinstance(raw, dict)
                or item.get("status") == "failed" or self.compact):
            return
        source = item.get("name"), item.get("kind")
        if source == ("update_steps", "other") and isinstance(raw.get("steps"), list):
            self.progress_calls.add(tool_id)
            self.report_steps(raw["steps"], "title")
        elif source == ("run_command", "execute"):
            summary = raw.get("toolSummary")
            if not isinstance(summary, str) or not summary.strip():
                return
            self.progress_calls.add(tool_id)
            command = raw.get("CommandLine")
            if isinstance(command, str) and summary.strip() == command.strip():
                return
            if summary.strip() not in self.active_steps:
                self.report_progress(summary)

    def update(self, params):
        item = params.get("update") or {}
        kind = item.get("sessionUpdate")
        if self.compact and kind == "available_commands_update" and params.get("sessionId") == self.sid:
            self.compact_offered = any(cmd.get("name") == "compact" for cmd in item.get("availableCommands", []))
            self.command_list_received.set()
        if kind == "usage_update" and (not self.sid or params.get("sessionId") == self.sid):
            self.context_window = int(item.get("size", 0)) or self.context_window
        if not self.active_turn or params.get("sessionId") != self.sid:
            return  # session/load may replay historical updates.
        if kind in {"agent_message_chunk", "agent_thought_chunk", "tool_call", "tool_call_update", "plan"}:
            self.accept()
        if kind in {"agent_message_chunk", "agent_thought_chunk"}:
            content = item.get("content") or {}
            if content.get("type") != "text":
                return
            delta = content.get("text", "")
            if kind == "agent_message_chunk":
                message_id = item.get("messageId")
                if message_id and self.message_id and message_id != self.message_id:
                    self.flush_commentary()
                self.message_id = message_id or self.message_id
                self.text_parts.append(delta)
                self.emit("item/agentMessage/delta", itemId=f"{self.turn_id}:answer:{self.segment}", delta=delta)
            else:
                self.emit("item/reasoning/textDelta", itemId=f"{self.turn_id}:thought", delta=delta)
        elif kind == "plan":
            self.report_steps(item.get("entries"), "content")
        elif kind in {"tool_call", "tool_call_update"}:
            tool_id = item.get("toolCallId")
            if not tool_id or tool_id in self.completed_tools:
                return
            before = self.tools.get(tool_id)
            previous = dict(before or {})
            if previous.get("status") == "failed" and item.get("status") in {"pending", "in_progress", "completed"}:
                # A sibling's error is not the resumed tool's result.
                previous.pop("rawOutput", None)
                previous.pop("content", None)
            merged = {**previous, **item}
            self.tools[tool_id] = merged
            name, arguments = _tool_arguments(merged)
            if before is None:
                # Only a new call closes the preceding message. Updates to an
                # existing call can interleave with the next answer's chunks.
                self.flush_commentary()
            self.report_tool_progress(tool_id, merged)
            if before is None:
                event = tool_started(tool_id, name, arguments, cwd=self.request.cwd)
                self.emit(event["method"], **event["params"])
            # ACP can flush every open parallel call as failed when just
            # one tool errors, then re-announce a sibling and complete it.
            # Failures remain provisional until prompt settlement; success
            # is final and later progress must never reopen its Segment.
            if merged.get("status") == "completed":
                self.complete_tool(tool_id, merged)
        elif kind == "usage_update":
            self.record_checkpoints()
            _, steps = _read_steps(self.env, self.sid, self.start_idx)
            used = int(item.get("used", 0))
            step_usage = steps[-1] if steps and not self.compact else ({"input_tokens": used} if used > 0 else {})
            if step_usage:
                self.context_usage = step_usage
                self.context.observe_context_usage(step_usage, self.context_window)
                self.emit("thread/tokenUsage/updated", tokenUsage={
                    "context": {_CAMEL_KEYS[k]: v for k, v in step_usage.items() if k in _CAMEL_KEYS and v > 0},
                    "modelContextWindow": self.context_window,
                })

    def record_checkpoints(self):
        with self.checkpoint_lock:
            if self.checkpoint_cursor is None:
                return
            for idx, checkpoint in _committed_checkpoints(self.env, self.sid, self.checkpoint_cursor):
                record_native_compaction(self.context, provider=self.provider_id, backend_session_id=self.sid,
                                         backend_route_id=self.route, compaction=checkpoint)
                self.checkpoint_cursor = idx
                self.checkpoint_recorded = True

    def finish(self, result, model, catalog):
        self.accept()
        for tool_id, item in self.tools.items():
            if tool_id not in self.completed_tools and item.get("status") == "failed":
                self.complete_tool(tool_id, item)
        output = {"message": "".join(self.text_parts), "provider": self.provider_id,
                  "operation": self.request.operation, "turn_id": self.turn_id, "model": model, "stop_reason": result.get("stopReason", "")}
        if self.compact:
            output.update(message="已保存上下文摘要，可以继续当前会话。", compacted=True)
        turn_usage = _raw_turn_usage(result.get("usage"))
        _, steps = _read_steps(self.env, self.sid, self.start_idx)
        if steps:
            summed = {
                k: sum(s.get(k, 0) for s in steps)
                for k in TOKEN_USAGE_KEYS
                if sum(s.get(k, 0) for s in steps) > 0
            }
            if summed.get("total_tokens", 0) >= turn_usage.get("total_tokens", 0):
                turn_usage = summed
            if not self.compact:
                self.context_usage = steps[-1]
                if self.context_window:
                    self.context.observe_context_usage(self.context_usage, self.context_window)
        usage = usage_payload(turn_usage, self.context_usage if self.compact else self.context_usage or turn_usage, self.context_window)
        if not self.compact and self.text_parts:
            self.emit("item/completed", item={"id": f"{self.turn_id}:answer:{self.segment}", "type": "agentMessage",
                                              "text": "".join(self.text_parts), "phase": "final_answer"})
        _observe_tool_edit_artifacts(self.context, self.tool_edits, provider=self.provider_id, session_id=self.sid,
                                     turn_id=self.turn_id, status="completed")
        self.emit("turn/completed", turn={"id": self.turn_id, "status": "completed"})
        self.context.set_provider_recovery_state({"phase": "completed", "turn_id": self.turn_id, "session_id": self.sid,
                                             "output": output, "usage": usage,
                                             "available_harness_tool_names": [tool["name"] for tool in catalog]})
        return BackendResult(output, self.sid, self.route, usage, frozenset(tool["name"] for tool in catalog))


class AntigravityCliBackend:
    provider_id = "antigravity"

    @staticmethod
    def native_tools_allowed(request):
        return request.permission_profile == "owner" and bool(request.runtime_options.get("native_tools_enabled", True))

    @classmethod
    def local_file_read_policy(cls, invocation):
        from ...local_file_read import LocalFileReadAssessment as Assessment

        request = invocation.request
        if not cls.native_tools_allowed(request):
            return Assessment("blocked", "native_tools_disabled")
        # A fake ACP view_file event proves protocol handling, not a native
        # runtime's file-read capability. Nominal support stays undeclared.
        return Assessment("unknown", "native_file_capability_unverified")
    _active = {}
    _lock = threading.Lock()

    @contextmanager
    def session(self, invocation, env, account, catalog, dispatch, previous_id,
                portal_only, on_update, on_request):
        """Lease an account connection with a private MCP endpoint for this execution."""
        request = invocation.request
        with ExitStack() as resources:
            cwd = request.cwd
            if portal_only:
                cwd = resources.enter_context(tempfile.TemporaryDirectory(prefix="portal-agy-agent-"))
                antigravity_cli.write_portal_agent(cwd)
            servers = []
            if catalog:
                server = resources.enter_context(ToolServer(catalog, dispatch))
                servers.append(server.descriptor())
            client = resources.enter_context(connect_account(account["account_id"], portal_only=portal_only,
                                                                on_update=on_update, on_request=on_request))
            welcome = client.initialize()
            version = welcome.get("agentInfo", {}).get("version")
            if not supported_version(version):
                raise RuntimeError("Unsupported Antigravity CLI handshake version")
            capabilities = welcome.get("agentCapabilities") or {}
            if "close" not in (capabilities.get("sessionCapabilities") or {}):
                raise RuntimeError("Antigravity CLI lacks session/close for shared ACP execution")
            if request.input_media and not capabilities.get("promptCapabilities", {}).get("image"):
                raise ValueError("Antigravity ACP runtime does not support image input")
            if not capabilities.get("loadSession") or (servers and not capabilities.get("mcpCapabilities", {}).get("http")):
                raise RuntimeError("Antigravity CLI lacks required session/MCP capabilities")
            opened = antigravity_cli.open_session(client, invocation, capabilities, servers,
                                                   previous_id, cwd=cwd, portal_only=portal_only)
            session_id = opened.get("sessionId", previous_id)
            if not isinstance(session_id, str) or not session_id:
                raise RuntimeError("Antigravity returned no session ID")
            if previous_id and previous_id != session_id:
                raise RuntimeError("Antigravity resumed a different session")
            if not portal_only and "resident_environment" in request.runtime_options:
                from management_portal.execution.resident.shell_environment import write_shared_workspace_environment
                # The shells carry ANTIGRAVITY_CONVERSATION_ID, so this file also
                # reaches commands run outside the Resident's folder.
                write_shared_workspace_environment(request.runtime_options["resident_environment"], session_id=session_id)
            def release():
                with suppress(AcpError, OSError, TimeoutError):
                    client.call("session/close", {"sessionId": session_id}, timeout=10)
            resources.callback(release)
            if not previous_id:
                account_root = accounts.account_runtime(self.provider_id, account["account_id"])
                if portal_only:
                    atomic_write_private_bytes(antigravity_cli.policy_marker(account_root, session_id), version.encode())
                antigravity_cli.record_session(account_root, session_id, version, cwd=None if portal_only else cwd)
            models = accounts.save_catalog(account["account_id"], opened, capabilities)
            model = str(request.runtime_options.get("model") or models["default_model"])
            if model not in models["models"]:
                raise AntigravityModelUnavailable(
                    f"The selected model {model!r} is no longer offered by this Antigravity account. "
                    "Select an available model or the account default, then try again."
                )
            antigravity_cli.configure_session(client, session_id, opened, model, request.runtime_options.get("collaboration_mode") or "default")
            yield client, session_id, model

    def prepare_context_seed(self, invocation):
        request = invocation.request
        if not context_seed(request).get("segments") or seed_reached_provider(invocation):
            return invocation
        # ACP restores the established main conversation on session/load or
        # session/resume. Portal-only history after its last turn stays in Portal.
        session = invocation.session
        if (request.operation == "turn" and session.backend_session_id
                and not session.is_new_backend_session and session.provider_session_ref
                and session.binding_id == f"resident:{request.agent_id}"):
            from ...agent_data.data_store import get_agent_data_store

            if get_agent_data_store().session_has_accepted_input(session.provider_session_ref, request.agent_id):
                return invocation
        return quote_context_seed(invocation)

    def execute(self, invocation, context):
        request, session = invocation.request, invocation.session
        options = request.runtime_options
        route = str(options.get("provider_profile") or session.backend_route_id or "")
        if session.backend_route_id and route != session.backend_route_id:
            raise ValueError("Provider route changes require a session migration")
        if request.operation == "release":
            # Google retains durable history when the Worker releases its session.
            return BackendResult({"message": "", "provider": self.provider_id, "operation": "release"},
                                 session.backend_session_id, route)
        compact = request.operation == "compact"
        if request.operation not in {"create", "turn", "compact"}:
            raise ValueError(f"Antigravity does not support {request.operation}")
        prior = invocation.recovery_checkpoint.get("provider_recovery_state") or {}
        if prior.get("turn_id") == request.execution_id:
            if prior.get("phase") == "completed":
                return BackendResult(prior["output"], prior["session_id"], route, prior.get("usage", {}),
                                     frozenset(prior.get("available_harness_tool_names", [])))
            if prior.get("phase") == "prompt_sent":
                raise ProviderOutcomeUnknown("Antigravity input delivery is uncertain after disconnection; refusing to replay it")
        row = accounts.account_for_route(route)
        route = row["route_id"]
        env = accounts.environment(row["account_id"])
        catalog, dispatch = ([], None) if compact else prepare_tools(invocation, context)
        offered_tools = {tool["name"] for tool in catalog}
        if not compact:
            require_offered_tools(invocation, offered_tools)
        sid = session.backend_session_id
        continuation = options.get("execution_continuation") or {}
        expected = continuation.get("continuation_key")
        if continuation.get("reason") == "antigravity_bad_request":
            if not expected or expected != continuation_key(sid, route, options.get("model")):
                raise RuntimeError("Antigravity 原会话、账号或模型已变化，已停止自动续做。")
        account_root = accounts.account_runtime("antigravity", row["account_id"])
        created_portal_only = bool(sid and antigravity_cli.policy_marker(account_root, sid).is_file())
        requested_portal_only = not self.native_tools_allowed(request)
        portal_only = created_portal_only or requested_portal_only
        user_prompt = invocation.user_prompt
        prompt = prompt_content(user_prompt, request.input_media) if request.operation == "turn" else []
        # session/load restores the original agent. --agent only selects it at creation.
        if sid and portal_only and not created_portal_only:
            raise PermissionError("原会话允许原生工具。请保留 Portal 上下文重建仅用 Portal 工具的会话；本轮输入未发送。")
        if portal_only and request.operation == "turn" and re.match(r"^/[a-zA-Z][\w-]*(?:\s|$)", getattr(request, "prompt", invocation.user_prompt).lstrip()):
            raise PermissionError("仅用 Portal 工具的会话通过 Portal 命令入口处理斜杠命令。")
        if compact and not sid:
            raise ValueError("Manual compaction requires an existing Antigravity CLI session")
        turn = _CliTurn(invocation, context, env, route, sid)

        def permission(method, params):
            if method != "session/request_permission":
                return None
            denied = {"outcome": {"outcome": "cancelled"}}
            if compact or not turn.active_turn or params.get("sessionId") != turn.sid or context.is_cancelled():
                return denied
            turn.accept()
            if portal_only and not antigravity_cli.is_offered_portal_call(params.get("toolCall") or {}, offered_tools):
                return denied
            for option in params.get("options", []):
                if option.get("kind") == "allow_once":
                    return {"outcome": {"outcome": "selected", "optionId": option["optionId"]}}
            return denied

        with self.session(invocation, env, row, catalog, dispatch, sid, portal_only,
                          turn.update, permission) as (client, turn.sid, model):
            if request.operation == "create":
                context.set_interrupt_target(turn.sid, turn.turn_id, route)
                return BackendResult({"message": "", "provider": self.provider_id, "operation": "create"}, turn.sid, route)
            if context.is_cancelled():
                raise InterruptedError("Antigravity execution cancelled before prompt")
            if compact:
                if not turn.command_list_received.wait(8) or not turn.compact_offered:
                    raise ValueError("This Antigravity session did not advertise /compact")
                prompt = [{"type": "text", "text": "/compact"}]
            turn.start_idx, _ = _read_steps(env, turn.sid)
            turn.portal_only = portal_only
            try:
                response = self.prompt(client, turn, prompt)
            except AntigravityBadRequest as exc:
                key = continuation_key(turn.sid, route, model) if options.get("model") else ""
                if (request.operation == "turn" and key and turn.tools and not expected
                        and getattr(request, "metadata", {}).get("business_type") == "resident"):
                    raise ProviderTurnEnded("antigravity_bad_request", input_received=True,
                                            diagnostic=str(exc), continuation_key=key,
                                            **exc.error_details) from exc
                raise
            if compact:
                if response.get("stopReason") != "end_turn":
                    raise RuntimeError("Antigravity compaction did not finish")
                if not turn.checkpoint_recorded:
                    raise RuntimeError("Antigravity did not commit a new context checkpoint")
            return turn.finish(response, model, catalog)

    def prompt(self, client, turn, content):
        key = turn.route, turn.sid, turn.turn_id
        turn.context.set_interrupt_target(turn.sid, turn.turn_id, turn.route)
        with self._lock:
            self._active[key] = client
        try:
            def steer(turn_id, items, control_id):
                if turn_id != turn.turn_id:
                    return False, "no_active_turn"
                value = text_input([item for item in items if item.get("type") == "text"])
                media = []
                for item in items:
                    if item.get("type") == "localImage":
                        media.append(InputMedia("image", "local_path", item["path"]))
                    elif item.get("type") != "text":
                        return False, "unsupported_turn_input"
                if not value and not media:
                    return False, "turn_input_not_text"
                if turn.portal_only and re.match(r"^/[a-zA-Z][\w-]*(?:\s|$)", value.lstrip()):
                    return False, "native_commands_disabled"
                if turn.context.is_cancelled():
                    return False, "turn_cancelled"
                # The primary call owns session/cancel. A following prompt
                # can be what releases this reply, so do not wait inline.
                wait = client.begin_call("portal/steer", {"sessionId": turn.sid, "prompt": prompt_content(value, media)},
                                         timeout=None)

                def receipt():
                    wait()
                    return True, ""

                return receipt

            with ExitStack() as stack:
                from ..session_features import session_features_enabled
                if not turn.compact and session_features_enabled("antigravity"):
                    turn.input_pump = stack.enter_context(TurnInputPump(context=turn.context,
                        event_processor=getattr(turn.invocation, "provider_event_processor", None), deliver=steer, settle_inflight=True))
                baseline = _native_tail(turn.env, turn.sid)
                if baseline is None:
                    raise RuntimeError("Antigravity native step boundary unavailable before prompt")
                turn.checkpoint_cursor = baseline[0]
                turn.context.set_provider_recovery_state({
                    "phase": "prompt_sent", "turn_id": turn.turn_id, "session_id": turn.sid,
                })
                turn.active_turn = True
                try:
                    result = client.call("session/prompt", {"sessionId": turn.sid, "prompt": content},
                                         timeout=None, cancelled=turn.context.is_cancelled, session_id=turn.sid)
                except Exception as exc:
                    try:
                        turn.record_checkpoints()
                    except Exception as checkpoint_error:
                        exc.add_note(f"Antigravity checkpoint capture also failed: {checkpoint_error}")
                    raise
                turn.record_checkpoints()
            if canonical_status_spelling(str(result.get("stopReason") or "")) == "cancelled" or turn.context.is_cancelled():
                raise InterruptedError("Antigravity turn cancelled")
            tail = _native_tail(turn.env, turn.sid)
            # ACP can return end_turn before SQLite publishes the failure.
            # A warning only triggers a recheck. Quoted errors are valid text.
            if "".join(turn.text_parts).strip().startswith(("⚠ INVALID_ARGUMENT (code 400):", "⚠ PERMISSION_DENIED (code 403):")):
                for delay in (0.05, 0.1, 0.2, 0.4, 0.8):
                    if tail and tail[0] > baseline[0] and tail[1]:
                        break
                    if turn.context.is_cancelled():
                        raise InterruptedError("Antigravity turn cancelled")
                    time.sleep(delay)
                    tail = _native_tail(turn.env, turn.sid)
            if tail is not None and tail[0] > baseline[0] and tail[1]:
                turn.accept()
                if tail[1] == VERIFICATION_REQUIRED:
                    raise AntigravityVerificationRequired(turn.sid)
                if tail[1] == BAD_REQUEST_MESSAGE:
                    raise AntigravityBadRequest(tools_started=bool(turn.tools))
                raise RuntimeError(tail[1])
            if turn.request.operation == "turn" and not "".join(turn.text_parts).strip():
                turn.accept()
                raise ProviderTurnEnded("missing_final_response", input_received=True)
            return result
        except AcpTransportError as exc:
            if turn.context.is_cancelled():
                raise InterruptedError("Antigravity turn cancelled") from exc
            raise ProviderOutcomeUnknown("Antigravity input delivery is uncertain after disconnection; refusing to replay it") from exc
        finally:
            turn.active_turn = False
            with self._lock:
                self._active.pop(key, None)

    def interrupt(self, *, backend_session_id, turn_id, backend_route_id, runtime_options):
        with self._lock:
            client = self._active.get((backend_route_id, backend_session_id, turn_id))
        if client:
            client.notify("session/cancel", {"sessionId": backend_session_id})
            return True
        # Another worker owns the connection; its cancellation poll delivers cancel.
        return False
