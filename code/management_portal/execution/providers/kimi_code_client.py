from __future__ import annotations

import hashlib
import json
import logging
import re
import threading
import time
from dataclasses import dataclass, replace
from fnmatch import fnmatchcase
from pathlib import Path
from typing import Any, Callable
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode
from urllib.request import Request
from management_common.backoff import next_delay
from management_common.clock import utc_now_iso_auto as _now_iso
from management_common.terminal_status import TERMINAL_STATUSES, canonical_status_spelling
from management_common.loopback_http import urlopen

from .kimi_live_events import KimiLiveItems, KimiLiveStream
from ..native.transport import NativeAgentDetached, NativeAgentUnavailable


def default_base_url() -> str:
    from management_common.instance.manifest import load
    instance = load()
    component = 'kimi-code' if 'kimi-code' in instance.document['services']['components'] else 'kimi'
    return instance.service_origin(component) + '/api/v1'

DEFAULT_POLL_SECONDS = 0.75
SNAPSHOT_RECOVERY_SECONDS = 60.0
from .kimi_code_server import DEFAULT_MODEL, DEFAULT_HOME, settings


def credential_paths() -> tuple[Path, ...]:
    from .kimi_account_runtime import root
    return (DEFAULT_HOME, root())


class KimiCodeError(RuntimeError):
    pass


class KimiCodeUnavailable(KimiCodeError, NativeAgentUnavailable):
    pass


class KimiCodeDetached(KimiCodeError, NativeAgentDetached):
    """A leaving Worker stopped following a prompt; the prompt keeps running."""


class KimiCodeTurnFailed(KimiCodeError):
    pass


class KimiCodeObservationLost(KimiCodeTurnFailed):
    """An accepted prompt cannot be observed; its effects must not be replayed."""

    error_code = "provider_observation_lost"


@dataclass
class KimiCodeTurnResult:
    session_id: str
    turn_id: str
    response: str
    usage: dict[str, Any]
    duration_ms: int
    tool_policy_receipt: dict[str, Any] | None = None


def _safe_nonnegative_int(value: object) -> int:
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError):
        return 0


# Prompts steered into a running prompt (``KimiCodeClient.steer``), by the
# running prompt's id: their user messages continue that prompt's turn.
_STEERED_LOCK = threading.Lock()
_STEERED: dict[str, set[str]] = {}


def _steered_into(prompt_id: str) -> set[str]:
    with _STEERED_LOCK:
        return set(_STEERED.get(prompt_id) or ())


def _record_steered(prompt_id: str, steered_prompt_id: str) -> None:
    with _STEERED_LOCK:
        _STEERED.setdefault(prompt_id, set()).add(steered_prompt_id)
        # Bounded: entries of long-finished turns are dropped first.
        while len(_STEERED) > 256:
            _STEERED.pop(next(iter(_STEERED)))


def _usage_delta(before: object, after: object) -> dict[str, Any]:
    previous = before if isinstance(before, dict) else {}
    current = after if isinstance(after, dict) else {}
    aliases = {
        "input_tokens": "input_tokens",
        "cached_input_tokens": "cache_read_tokens",
        "cache_creation_tokens": "cache_creation_tokens",
        "output_tokens": "output_tokens",
    }
    result: dict[str, Any] = {}
    for target, source in aliases.items():
        try:
            result[target] = max(0, int(current.get(source) or 0) - int(previous.get(source) or 0))
        except (TypeError, ValueError):
            result[target] = 0
    result["total_tokens"] = (
        result["input_tokens"]
        + result["cache_creation_tokens"]
        + result["output_tokens"]
    )
    try:
        result["total_cost_usd"] = max(
            0.0,
            float(current.get("total_cost_usd") or 0) - float(previous.get("total_cost_usd") or 0),
        )
    except (TypeError, ValueError):
        result["total_cost_usd"] = 0.0
    return result


class KimiCodeClient:
    unavailable_type = KimiCodeUnavailable

    def __init__(
        self,
        base_url: str | None = None,
        poll_seconds: float = DEFAULT_POLL_SECONDS,
        events_root: str | Path | None = None,
        home: str | Path | None = None,
    ) -> None:
        self.base_url = str(base_url or default_base_url()).rstrip("/")
        self.poll_seconds = max(0.2, float(poll_seconds or DEFAULT_POLL_SECONDS))
        self.home = Path(home or DEFAULT_HOME).expanduser()
        self.events_root = Path(events_root).expanduser() if events_root is not None else self.home / "server" / "events"

    def _request(
        self,
        method: str,
        path: str,
        payload: dict[str, Any] | None = None,
        *,
        query: dict[str, Any] | None = None,
        timeout: float = 30.0,
    ) -> Any:
        url = f"{self.base_url}/{path.lstrip('/')}"
        if query:
            clean_query = {key: value for key, value in query.items() if value is not None}
            url += "?" + urlencode(clean_query)
        body = None
        headers = {"Accept": "application/json"}
        if payload is not None:
            body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            headers["Content-Type"] = "application/json"
        request = Request(url, data=body, method=method.upper(), headers=headers)
        try:
            from management_portal.execution.accounts.observation import active, urlopen as observation_urlopen
            open_response = observation_urlopen if active() else urlopen
            with open_response(request, timeout=timeout) as response:
                raw = response.read()
        except HTTPError as exc:
            try:
                detail = exc.read().decode("utf-8", errors="replace")
            except Exception as read_error:
                logging.getLogger(__name__).debug("Kimi Code HTTP %s error body unreadable (%s)", exc.code,
                                                  type(read_error).__name__)
                detail = str(exc)
            raise KimiCodeError(f"Kimi Code HTTP {exc.code}: {detail[:500]}") from exc
        except (URLError, TimeoutError, OSError) as exc:
            raise KimiCodeUnavailable(f"Kimi Code backend unavailable: {exc}") from exc
        try:
            envelope = json.loads(raw.decode("utf-8"))
        except Exception as exc:
            raise KimiCodeError("Kimi Code returned an invalid JSON response") from exc
        if not isinstance(envelope, dict):
            raise KimiCodeError("Kimi Code returned an invalid response envelope")
        if int(envelope.get("code") or 0) != 0:
            code = envelope.get("code")
            message = str(envelope.get("msg") or "Kimi Code request failed")
            raise KimiCodeError(f"Kimi Code error {code}: {message}")
        return envelope.get("data")


    def _request_object(self, method, path, *args, **kwargs) -> dict[str, Any]:
        """Object-returning session endpoints treat a missing or non-object payload as empty."""
        data = self._request(method, path, *args, **kwargs)
        return data if isinstance(data, dict) else {}

    def create_session(
        self,
        *,
        cwd: str,
        title: str,
        system_prompt: str = "",
        tools: list[str] | None = None,
        permission_mode: str = "yolo",
        model: str = DEFAULT_MODEL,
    ) -> dict[str, Any]:
        agent_config: dict[str, Any] = {
            "model": str(model or DEFAULT_MODEL),
            "permission_mode": permission_mode,
        }
        if system_prompt:
            agent_config["system_prompt"] = system_prompt
        if tools is not None:
            agent_config["tools"] = list(tools)
        return self._request_object(
            "POST",
            "sessions",
            {
                "title": title or "Portal Resident",
                "metadata": {"cwd": cwd},
                "agent_config": agent_config,
            },
        )

    def update_session_profile(
        self,
        session_id: str,
        *,
        tools: list[str],
        permission_mode: str = "yolo",
        model: str = DEFAULT_MODEL,
    ) -> dict[str, Any]:
        return self._request_object(
            "POST",
            f"sessions/{quote(session_id, safe='')}/profile",
            {
                "agent_config": {
                    "model": str(model or DEFAULT_MODEL),
                    "tools": list(tools),
                    "permission_mode": permission_mode,
                }
            },
        )

    def session_tools(self, session_id: str) -> list[dict[str, Any]]:
        """The tools registered for a live session: ``name``, ``source``, ``active``."""

        data = self._request_object("GET", "tools", query={"session_id": session_id}, timeout=15.0)
        tools = data.get("tools")
        return [tool for tool in tools if isinstance(tool, dict)] if isinstance(tools, list) else []

    def require_deny_all_tools(self, session_id: str) -> None:
        """Check the running server contract, not a lossy session snapshot."""
        data = self._request_object("GET", "tools", query={"session_id": session_id}, timeout=15.0)
        version = data.get("portal_deny_all_version")
        if type(version) is not int or version != 1:
            raise KimiCodeTurnFailed(
                "Kimi text_only requires native deny-all-tools v1; prepare the supported runtime before submission"
            )


    def get_snapshot(self, session_id: str) -> dict[str, Any]:
        data = self._request_object("GET", f"sessions/{quote(session_id, safe='')}/snapshot", timeout=30.0)
        session = data.get("session")
        if isinstance(session, dict) and "last_turn_reason" in session:
            session["last_turn_reason"] = canonical_status_spelling(session["last_turn_reason"])
        return data

    def _sequence_before_prompt(self, session_id):
        snapshot = self.get_snapshot(session_id)
        return _safe_nonnegative_int(snapshot.get("as_of_seq"))

    def get_status(self, session_id: str) -> dict[str, Any]:
        return self._request_object("GET", f"sessions/{quote(session_id, safe='')}/status", timeout=15.0)

    def resolve_approval(
        self,
        session_id: str,
        approval_id: str,
        *,
        decision: str,
        feedback: str = "",
    ) -> dict[str, Any]:
        payload = {"decision": decision}
        if feedback:
            payload["feedback"] = feedback
        return self._request_object(
            "POST",
            f"sessions/{quote(session_id, safe='')}/approvals/{quote(approval_id, safe='')}",
            payload,
        )

    def dismiss_question(self, session_id: str, question_id: str) -> dict[str, Any]:
        return self._request_object(
            "POST",
            f"sessions/{quote(session_id, safe='')}/questions/{quote(question_id, safe='')}:dismiss",
            {},
        )

    def list_messages(self, session_id: str) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        before_id = ""
        seen_cursors: set[str] = set()
        while True:
            page = self._request_object(
                "GET",
                f"sessions/{quote(session_id, safe='')}/messages",
                query={"page_size": 100, "before_id": before_id or None},
                timeout=30.0,
            )
            batch = [item for item in page.get("items") or [] if isinstance(item, dict)]
            items.extend(batch)
            if not page.get("has_more") or not batch:
                break
            cursor = str(batch[-1].get("id") or "")
            if not cursor or cursor in seen_cursors:
                break
            seen_cursors.add(cursor)
            before_id = cursor
        items.sort(key=lambda item: (str(item.get("created_at") or ""), str(item.get("id") or "")))
        return items

    def fork_session(self, session_id: str = "", *, source_session_id: str = "", title: str = "",
                     metadata: dict[str, Any] | None = None, **options) -> dict[str, Any]:
        session_id = source_session_id or session_id
        if not session_id:
            raise ValueError("The session has no Provider history to fork yet")
        payload: dict[str, Any] = {}
        if title:
            payload["title"] = title
        if metadata:
            payload["metadata"] = dict(metadata)
        data = self._request(
            "POST",
            f"sessions/{quote(session_id, safe='')}:fork",
            payload,
        )
        return {**data, "session_id": str(data.get("id") or "")} if isinstance(data, dict) else {}

    def compact_session(
        self, session_id: str, instruction: str = "", *,
        cancelled: Callable[[], bool] | None = None,
        detach_requested: Callable[[], bool] | None = None,
        **options,
    ) -> dict[str, Any]:
        from ..native.session_compaction import kimi_wire_path, read_kimi_latest_compaction
        path = kimi_wire_path(self.home, session_id)
        before = read_kimi_latest_compaction(path) if path else None

        def check_control() -> None:
            if cancelled is not None and cancelled():
                self.abort_session(session_id)
                raise InterruptedError("Kimi compaction cancelled")
            if detach_requested is not None and detach_requested():
                raise KimiCodeDetached("Worker handover: Kimi compaction keeps running")

        check_control()
        payload = {"instruction": instruction} if instruction else {}
        self._request(
            "POST",
            f"sessions/{quote(session_id, safe='')}:compact",
            payload,
        )
        idle_samples = 0
        while idle_samples < 2:
            check_control()
            try:
                status = self.get_status(session_id)
            except KimiCodeUnavailable:
                time.sleep(self.poll_seconds)
                continue
            if status.get("busy"):
                idle_samples = 0
            else:
                idle_samples += 1
            if idle_samples < 2:
                time.sleep(self.poll_seconds)
        path = kimi_wire_path(self.home, session_id)
        after = read_kimi_latest_compaction(path) if path else None
        compacted = after is not None and (before is None or before.ref != after.ref)
        return {"session_id": session_id, "compacted": compacted,
                "reason": "" if compacted else "nothing_to_compact"}

    def steer(self, session_key: str = "", session_id: str = "", *, prompt_id: str = "", turn_id: str = "", text: str, control_id: str = "") -> dict[str, Any]:
        """Give the running prompt more input; Kimi Code takes it at the turn's next step.

        Kimi Code queues a prompt submitted during a turn, and ``:steer``
        moves a queued prompt into the running one.  A prompt left queued
        would run as a turn of its own after this one, outside Portal, so one
        that could not be steered is aborted.
        """

        session_id = session_id or session_key
        prompt_id = prompt_id or turn_id
        session = quote(session_id, safe="")
        prompts = self._request_object("GET", f"sessions/{session}/prompts")
        active = prompts.get("active")
        if not isinstance(active, dict) or str(active.get("prompt_id") or "") != prompt_id:
            return {"steered": False, "reason": "no_active_turn"}
        key = re.sub(r"[^0-9a-zA-Z]", "", control_id)[-40:] or hashlib.sha256(text.encode()).hexdigest()[:24]
        steered_id = f"portal-steer-{prompt_id[-24:]}-{key}"
        if steered_id in _steered_into(prompt_id):
            return {"steered": True, "duplicate": True}
        submitted = self._request_object("POST", f"sessions/{session}/prompts", {
            "content": [{"type": "text", "text": text}],
            "prompt_id": steered_id,
        })
        if str(submitted.get("status") or "") != "queued":
            # The running prompt ended in between and this one started a turn
            # of its own: stop it; Portal runs the input as its next turn.
            self._abort_prompt(session, steered_id)
            return {"steered": False, "reason": "turn_closing"}
        try:
            self._request("POST", f"sessions/{session}/prompts/{quote(steered_id, safe='')}:steer", {})
        except KimiCodeError:
            self._abort_prompt(session, steered_id)
            return {"steered": False, "reason": "turn_closing"}
        _record_steered(prompt_id, steered_id)
        return {"steered": True, "prompt_id": steered_id}

    def _abort_prompt(self, session: str, prompt_id: str) -> None:
        try:
            self._request("POST", f"sessions/{session}/prompts/{quote(prompt_id, safe='')}:abort", {})
        except KimiCodeError:
            pass

    def stop_subagent(self, session_key: str = "", session_id: str = "", *, tool_use_id: str) -> dict[str, Any]:
        """Stop one subagent run the session's model started (its Agent call id); the turn goes on.

        Kimi Code runs each subagent as a task of the main agent, named by the
        call that started it; cancelling the task ends the run as cancelled.
        """

        if not tool_use_id:
            return {"stopped": False, "reason": "unknown_subagent"}
        session = quote(session_id or session_key, safe="")
        data = self._request_object("GET", f"sessions/{session}/tasks", timeout=15.0)
        items = data.get("items")
        runs = [task for task in items or [] if isinstance(task, dict) and task.get("kind") == "subagent"
                and str(task.get("parent_tool_call_id") or "") == tool_use_id]
        if not runs:
            return {"stopped": False, "reason": "unknown_subagent"}
        running = [task for task in runs if task.get("status") == "running"]
        if not running:
            return {"stopped": False, "reason": "subagent_finished"}
        task = quote(str(running[-1].get("id") or ""), safe="")
        try:
            result = self._request_object("POST", f"sessions/{session}/tasks/{task}:cancel", {})
        except KimiCodeUnavailable:
            raise
        except KimiCodeError:
            # It ended in between (Kimi Code: the task already finished).
            return {"stopped": False, "reason": "subagent_finished"}
        if result.get("cancelled") is False:
            return {"stopped": False, "reason": "subagent_finished"}
        return {"stopped": True}

    def abort_session(self, session_id: str) -> dict[str, Any]:
        return self._request_object("POST", f"sessions/{quote(session_id, safe='')}:abort", {})

    def _journal_turn_result(self, session_id: str, after_seq: int) -> tuple[dict[str, Any], str]:
        if not re.fullmatch(r"session_[A-Za-z0-9._-]+", session_id):
            return {}, ""
        path = self.events_root / f"{session_id}.jsonl"
        usage_totals = {
            "input_other": 0,
            "cache_read": 0,
            "cache_creation": 0,
            "output": 0,
        }
        error_message = ""
        try:
            stream = path.open("r", encoding="utf-8")
        except OSError:
            return {}, ""
        with stream:
            for raw_line in stream:
                try:
                    row = json.loads(raw_line)
                except (TypeError, ValueError):
                    continue
                envelope = row.get("envelope") if isinstance(row, dict) else None
                if not isinstance(envelope, dict):
                    continue
                try:
                    seq = int(envelope.get("seq") or 0)
                except (TypeError, ValueError):
                    seq = 0
                if seq <= after_seq:
                    continue
                payload = envelope.get("payload") if isinstance(envelope.get("payload"), dict) else {}
                event_type = str(payload.get("type") or envelope.get("type") or "")
                if event_type == "turn.step.completed":
                    native_usage = payload.get("usage") if isinstance(payload.get("usage"), dict) else {}
                    usage_totals["input_other"] += _safe_nonnegative_int(native_usage.get("inputOther"))
                    usage_totals["cache_read"] += _safe_nonnegative_int(native_usage.get("inputCacheRead"))
                    usage_totals["cache_creation"] += _safe_nonnegative_int(native_usage.get("inputCacheCreation"))
                    usage_totals["output"] += _safe_nonnegative_int(native_usage.get("output"))
                elif event_type in {"error", "turn.step.interrupted"}:
                    error_message = str(payload.get("message") or error_message)
                elif event_type == "turn.ended" and isinstance(payload.get("error"), dict):
                    error_message = str(payload["error"].get("message") or error_message)
        total = sum(usage_totals.values())
        if total <= 0:
            return {}, error_message
        return {
            "input_tokens": usage_totals["input_other"],
            "cached_input_tokens": usage_totals["cache_read"] + usage_totals["cache_creation"],
            "cache_creation_tokens": usage_totals["cache_creation"],
            "output_tokens": usage_totals["output"],
            "total_tokens": total,
        }, error_message

    def _open_event_stream(self, session_id: str) -> KimiLiveStream:
        try:
            return KimiLiveStream(self.base_url, session_id)
        except (OSError, ConnectionError) as exc:
            raise KimiCodeUnavailable(str(exc)) from exc

    def close_session(self, session_key, session_id):
        if session_id:
            self.abort_session(session_id)
            # Abort only stops the turn. Archive also drains and disposes the
            # native session handle, while keeping its history resumable.
            self._request("POST", f"sessions/{quote(session_id, safe='')}:archive", {})
        return {"closed": True}

    def interrupt(self, session_key, session_id, *, turn_id=""):
        if not session_id:
            return {"interrupted": False}
        self.abort_session(session_id)
        return {"interrupted": True}

    def run_turn(
        self, *, session_id: str, prompt: str, tools=None, native_tools=None,
        reattach_turn: bool = False, turn_id: str = "", detach_requested=None,
        cancelled=None, event_callback=None, system_prompt_append="", prepend_system_prompt=False,
        permission_mode="yolo", model="", disabled_tools=None, deny_all_tools=False,
        checkpoint_final=None, observed_final=None, **options,
    ) -> KimiCodeTurnResult:
        # The durable message list and live block stream name items differently.
        # Save the terminal observation before delivery so a replacement Worker
        # can retry the very same event, even after the stream has closed.
        def observe(event):
            params = event.get("params") or {}
            item = params.get("item") or {}
            if (checkpoint_final and event.get("method") == "item/completed"
                    and item.get("type") == "agentMessage" and item.get("phase") == "final_answer"):
                checkpoint_final({"kimi_final": event})
            if event_callback:
                event_callback(event)

        allowed = list(native_tools if native_tools is not None else tools or [])
        if deny_all_tools:
            if allowed or permission_mode != "manual":
                raise KimiCodeTurnFailed("Restricted Kimi turn requires no tools and manual mode")
            self.require_deny_all_tools(session_id)
        if reattach_turn:
            if deny_all_tools:
                raise KimiCodeTurnFailed('Restricted turn recovery requires the original native policy receipt; no resubmission allowed')
            if cancelled is not None and cancelled():
                raise InterruptedError("Kimi turn cancelled before resume")
            try:
                return self.resume_turn(session_id=session_id, prompt_id=turn_id, tools=allowed,
                                        event_callback=observe, detach_requested=detach_requested, observed_final=observed_final)
            except KimiCodeTurnFailed as exc:
                if "without a final response" not in str(exc) or (cancelled is not None and cancelled()):
                    raise
                from ..turn_continuation import ProviderTurnEnded
                raise ProviderTurnEnded("missing_final_response", input_received=True) from exc
        elif prepend_system_prompt and system_prompt_append:
            prompt = f"{system_prompt_append}\n\n{prompt}"
        with_stream = self._open_event_stream(session_id)
        try:
            return self._run_turn(session_id=session_id, live_stream=with_stream, prompt=prompt,
                                  tools=allowed, permission_mode=permission_mode or "yolo", model=model or DEFAULT_MODEL,
                                  event_callback=observe, disabled_tools=disabled_tools,
                                  deny_all_tools=deny_all_tools,
                                  detach_requested=detach_requested)
        finally:
            with_stream.close()

    def _run_turn(
        self,
        *,
        session_id: str,
        live_stream: KimiLiveStream,
        prompt: str,
        tools: list[str],
        permission_mode: str = "yolo",
        model: str = DEFAULT_MODEL,
        event_callback: Callable[[dict[str, Any]], None] | None = None,
        disabled_tools: list[str] | None = None,
        deny_all_tools: bool = False,
        detach_requested: Callable[[], bool] | None = None,
    ) -> KimiCodeTurnResult:
        """Run one turn.  ``disabled_tools`` replaces the tools switched off for the session.

        The Kimi Code server runs the prompt; this call follows it.  When
        ``detach_requested`` turns true (a Worker handover) it stops following
        with ``KimiCodeDetached``, and the prompt runs on for ``resume_turn``.
        """

        started_at = time.monotonic()
        profile = self.update_session_profile(
            session_id,
            tools=tools,
            permission_mode=permission_mode,
            model=model,
        )
        before_usage = profile.get("usage") if isinstance(profile.get("usage"), dict) else {}
        before_seq = self._sequence_before_prompt(session_id)
        submission = self._request_object(
            "POST",
            f"sessions/{quote(session_id, safe='')}/prompts",
            {
                "content": [{"type": "text", "text": prompt}],
                "model": str(model or DEFAULT_MODEL),
                "permission_mode": permission_mode,
                **({'deny_all_tools': True} if deny_all_tools else {}),
                **({} if disabled_tools is None else {"disabled_tools": list(disabled_tools)}),
            },
        )
        prompt_id = str(submission.get("prompt_id") or "")
        user_message_id = str(submission.get("user_message_id") or "")
        if not prompt_id:
            raise KimiCodeTurnFailed("Kimi Code prompt submission returned no prompt_id")
        policy_receipt = (submission.get('metadata') or {}).get('portal_tool_policy')

        def emit(event: dict[str, Any]) -> None:
            if event_callback:
                event_callback(event)

        emit({
            "timestamp": _now_iso(),
            "method": "turn/started",
            "params": {
                "thread": {"id": session_id},
                "turn": {"id": prompt_id},
                "userMessageId": user_message_id,
            },
        })
        if deny_all_tools and policy_receipt != {'version':1,'policy':'deny_all','session_id':session_id,
                'prompt_id':prompt_id,'effective_tools':[],'source':'kimi.native.prompt'}:
            raise KimiCodeTurnFailed('Native restricted prompt policy receipt missing or mismatched; do not resubmit')
        result = self._follow_prompt(
            session_id=session_id, prompt_id=prompt_id, user_message_id=user_message_id, tools=tools,
            before_usage=before_usage, before_seq=before_seq,
            model=model,
            started_at=started_at, emit=emit, detach_requested=detach_requested, live_stream=live_stream,
        )
        return replace(result, tool_policy_receipt=policy_receipt if deny_all_tools else None)

    def _follow_prompt(
        self,
        *,
        session_id: str,
        prompt_id: str,
        user_message_id: str,
        tools: list[str],
        before_usage: dict[str, Any],
        before_seq: int,
        started_at: float,
        emit: Callable[[dict[str, Any]], None],
        detach_requested: Callable[[], bool] | None = None,
        resumed: bool = False,
        observed_final: dict | None = None,
        live_stream: KimiLiveStream,
        model: str = "",
    ) -> KimiCodeTurnResult:
        """Follow a submitted prompt to its end: its progress, approvals and answer.

        ``resumed``: the prompt was submitted by an earlier attempt, and it
        has ended once the session is not busy.
        """

        prior = (observed_final or {}).get("params") or {}
        replay_final = resumed and prior.get("threadId") == session_id and prior.get("turnId") == prompt_id

        def deliver(event):
            # Once checkpointed, the final item belongs to the previous observer.
            item = event.get("params", {}).get("item", {})
            if replay_final and (event.get("method") == "item/agentMessage/delta"
                                 or item.get("type") == "agentMessage"):
                return
            emit(event)

        live = KimiLiveItems(session_id, deliver, prompt_id=prompt_id, joining=resumed,
                             request_timing=None)
        from .kimi_code_server import model_catalog
        windows = model_catalog()["context_windows"]
        live.context_window = windows.get(model, 0)
        resolved_approvals: set[str] = set()
        dismissed_questions: set[str] = set()
        allowed_tools = {str(item) for item in tools if str(item)}
        observed_busy = False

        last_snapshot: dict[str, Any] = {}
        retry_delay = self.poll_seconds
        unavailable_since = None
        while True:
            if detach_requested is not None and detach_requested():
                raise KimiCodeDetached(f"Worker handover: prompt {prompt_id} keeps running")
            try:
                snapshot = self.get_snapshot(session_id)
                retry_delay = self.poll_seconds
                unavailable_since = None
            except KimiCodeUnavailable:
                now = time.monotonic()
                if unavailable_since is None:
                    unavailable_since = now
                if now - unavailable_since >= SNAPSHOT_RECOVERY_SECONDS:
                    raise KimiCodeObservationLost(
                        "Kimi 本地服务持续不可读，已停止等待；原输入已受理，执行结果未知。"
                        "请核对原会话后决定恢复，不会自动重发或续跑。"
                    ) from None
                live_stream.drain(live.observe)
                time.sleep(retry_delay)
                retry_delay = next_delay(retry_delay, 5.0, multiplier=1.5)
                continue
            last_snapshot = snapshot
            session = snapshot.get("session") if isinstance(snapshot.get("session"), dict) else {}
            agent_config = session.get("agent_config") if isinstance(session.get("agent_config"), dict) else {}
            observed_model = str(agent_config.get("model") or "")
            if observed_model in windows:
                live.context_window = windows[observed_model]
            live_stream.drain(live.observe)
            in_flight = snapshot.get("in_flight_turn") if isinstance(snapshot.get("in_flight_turn"), dict) else {}
            for approval in snapshot.get("pending_approvals") or []:
                if not isinstance(approval, dict):
                    continue
                approval_id = str(approval.get("approval_id") or "")
                if not approval_id or approval_id in resolved_approvals:
                    continue
                tool_name = str(approval.get("tool_name") or "")
                approved = any(fnmatchcase(tool_name, pattern) for pattern in allowed_tools)
                self.resolve_approval(
                    session_id,
                    approval_id,
                    decision="approved" if approved else "rejected",
                    feedback="" if approved else "Portal non-owner policy does not allow this tool.",
                )
                resolved_approvals.add(approval_id)
            for question in snapshot.get("pending_questions") or []:
                if not isinstance(question, dict):
                    continue
                question_id = str(question.get("question_id") or "")
                if not question_id or question_id in dismissed_questions:
                    continue
                self.dismiss_question(session_id, question_id)
                dismissed_questions.add(question_id)
            observed_busy = observed_busy or bool(session.get("busy")) or bool(in_flight)
            busy = bool(session.get("busy")) or bool(in_flight)
            snapshot_messages = snapshot.get("messages") if isinstance(snapshot.get("messages"), dict) else {}
            submitted_user_seen = any(
                str(item.get("id") or "") == user_message_id
                for item in snapshot_messages.get("items") or []
                if isinstance(item, dict)
            )
            reason = str(session.get("last_turn_reason") or "")
            if not busy and (observed_busy or resumed):
                break
            if not busy and submitted_user_seen and reason in TERMINAL_STATUSES:
                break
            if not busy and time.monotonic() - started_at >= max(1.0, self.poll_seconds * 2):
                if any(
                    str(item.get("prompt_id") or "") == prompt_id
                    for item in snapshot_messages.get("items") or []
                    if isinstance(item, dict)
                ):
                    break
            time.sleep(self.poll_seconds)

        # Drain events through the terminal boundary before finalizing immutable items.
        for _ in range(5):
            live_stream.drain(live.observe)
            if live.ended:
                break
            time.sleep(self.poll_seconds)
        live.finish()
        response = live.response
        if replay_final:
            emit(observed_final)
            response = str(prior["item"]["text"])
        elif resumed and not response:
            # Neither observer completed the final live block. Only in this case
            # may the durable message supply it, using the original message ID.
            for message in reversed(self.list_messages(session_id)):
                if message.get("role") != "assistant" or message.get("prompt_id") != prompt_id:
                    continue
                text = "\n".join(
                    str(part.get("text") or "") for part in message.get("content") or []
                    if isinstance(part, dict) and part.get("type") == "text"
                ).strip()
                if not text:
                    continue
                identity = str(message.get("id") or "")
                emit({"timestamp": _now_iso(), "method": "item/completed", "params": {
                    "threadId": session_id, "turnId": prompt_id,
                    "item": {**({"id": f"kimi-recovered:{session_id}:{prompt_id}:{identity}"} if identity else {}),
                             "type": "agentMessage", "phase": "final_answer", "text": text},
                }})
                response = text
                break
        session = last_snapshot.get("session") if isinstance(last_snapshot.get("session"), dict) else {}
        cumulative_usage = session.get("usage") if isinstance(session.get("usage"), dict) else {}
        reason = str(session.get("last_turn_reason") or "")
        journal_usage, journal_error = self._journal_turn_result(session_id, before_seq)
        if resumed:
            # Where the prompt began in the journal is unknown here; the
            # Backend reads the turn's usage from the session (observe_turn_usage).
            journal_usage, journal_error, before_usage, cumulative_usage = {}, "", {}, {}
        if reason == "failed" and not response:
            detail = f": {journal_error}" if journal_error else ""
            raise KimiCodeTurnFailed(f"Kimi Code turn failed before returning a response{detail}")
        if not response:
            raise KimiCodeTurnFailed("Kimi Code turn completed without a final response from the live event stream")
        usage = journal_usage or _usage_delta(before_usage, cumulative_usage)
        emit({
            "timestamp": _now_iso(),
            "method": "turn/completed",
            "params": {
                "threadId": session_id,
                "turn": {"id": prompt_id, "status": reason or "completed"},
                "usage": usage,
            },
        })
        return KimiCodeTurnResult(
            session_id=session_id,
            turn_id=prompt_id,
            response=response,
            usage=usage,
            duration_ms=int((time.monotonic() - started_at) * 1000),
        )

    def resume_turn(
        self,
        *,
        session_id: str,
        prompt_id: str,
        event_callback: Callable[[dict[str, Any]], None] | None = None,
        tools: list[str] | None = None,
        detach_requested: Callable[[], bool] | None = None,
        observed_final: dict | None = None,
    ) -> KimiCodeTurnResult:
        """Follow a prompt an earlier attempt submitted, like ``run_turn`` does.

        A prompt still running is followed to its end (its approvals answered
        by ``tools``). The durable answer is used only when neither the
        checkpoint nor the joined stream supplies a completed answer.
        """

        safe_session_id = str(session_id or "").strip()
        safe_prompt_id = str(prompt_id or "").strip()
        if not safe_session_id or not safe_prompt_id:
            raise ValueError("session_id and prompt_id are required")
        user_message_id = next(
            (
                str(message.get("id") or "")
                for message in self.list_messages(safe_session_id)
                if (
                    isinstance(message, dict)
                    and str(message.get("role") or "") == "user"
                    and str(message.get("prompt_id") or "") == safe_prompt_id
                )
            ),
            "",
        )

        def emit(event: dict[str, Any]) -> None:
            if event_callback:
                event_callback(event)

        live_stream = self._open_event_stream(safe_session_id)
        try:
            return self._follow_prompt(
                session_id=safe_session_id, prompt_id=safe_prompt_id, user_message_id=user_message_id,
                tools=list(tools or []), before_usage={},
                before_seq=0, started_at=time.monotonic(), emit=emit, detach_requested=detach_requested,
                resumed=True, live_stream=live_stream, observed_final=observed_final,
            )
        finally:
            live_stream.close()


def runtime_client(runtime_root, *args, **kwargs):
    """Select the wire client for the executable serving this account or probe."""
    from .kimi.runtime_patch import package_directory

    manifest = package_directory(runtime_root) / "package.json"
    if manifest.is_file():
        version = json.loads(manifest.read_text(encoding="utf-8"))["version"]
        if version == "2.5.3":
            from .kimi_transcript_client import KimiTranscriptClient
            from .session_features import MARKER
            return KimiTranscriptClient(*args, native_questions=(Path(runtime_root) / MARKER).is_file(), **kwargs)
    return KimiCodeClient(*args, **kwargs)


_CLIENT: KimiCodeClient | None = None
_CLIENT_ROOT: Path | None = None
_CLIENT_LOCK = threading.Lock()


def shared_client() -> KimiCodeClient:
    from management_common.code_environment import provider_entry
    global _CLIENT, _CLIENT_ROOT
    with _CLIENT_LOCK:
        root = provider_entry("kimi_runtime_current").resolve()
        if _CLIENT is None or _CLIENT_ROOT != root:
            _CLIENT = runtime_client(
                root,
                default_base_url(),
                float(settings().get("poll_seconds", DEFAULT_POLL_SECONDS)),
                DEFAULT_HOME / "server" / "events",
            )
            _CLIENT_ROOT = root
        return _CLIENT
