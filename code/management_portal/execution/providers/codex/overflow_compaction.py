"""Recover an oversized native window without replacing the Resident's thread."""

from __future__ import annotations

from management_common.canonical_json import canonical_json
import hashlib
import json
import logging
import os
from pathlib import Path

from ...harness.history import approximate_value_tokens
from .rollout_history import _is_rollback_event


def _shorten(text):
    if not isinstance(text, str) or len(text) <= 4096:
        return text
    raw = text.encode()
    digest = hashlib.sha256(raw).hexdigest()
    return f"{text[:2048]}\n[Archived tool output: {len(raw)} bytes, sha256 {digest}]\n{text[-1024:]}"


def projected_items(path: Path):
    items = []
    usable = True
    with path.open("rb") as stream:
        for line in stream:
            row = json.loads(line)
            kind, item = row["type"], row["payload"]
            if kind == "session_meta" and item.get("forked_from_id"):
                usable = False  # Its inherited prefix is stored in the parent rollout.
            elif kind == "compacted":
                usable = isinstance(item.get("replacement_history"), list)
                items = list(item["replacement_history"]) if usable else []
            elif kind == "event_msg" and _is_rollback_event(item):
                usable = False
            elif kind == "response_item":
                items.append(item)
    if not usable:
        raise ValueError("Codex rollout does not contain the complete current window")

    if not items:
        raise ValueError("Codex rollout contains no history to compact")
    return archived_tool_outputs(items)


def archived_tool_outputs(items):
    """Project large text results while retaining call IDs, arguments, media and ordering."""
    items = list(items)
    for index, item in enumerate(items):
        if item.get("type") not in {"function_call_output", "custom_tool_call_output"}:
            continue
        output = item.get("output")
        if isinstance(output, list):
            reduced = [
                {**part, "text": _shorten(part["text"])}
                if isinstance(part, dict) and part.get("type") in {"text", "input_text"} and "text" in part
                else part for part in output
            ]
        else:
            reduced = _shorten(output)
        if output != reduced:
            items[index] = {**item, "output": reduced}
    return items


def project_append_edits(items, *, include_replacements=False):
    """Keep the complete appended text without importing two copies of the old file."""
    projected = list(items)
    for index, item in enumerate(items):
        if item.get("type") != "function_call" or item.get("name") not in {"edit", "Edit"}:
            continue
        raw = item.get("arguments")
        if not isinstance(raw, str) or len(raw) < 8192:
            continue
        try:
            args = json.loads(raw)
        except ValueError:
            continue
        if not isinstance(args, dict):
            continue
        old, new = args.get("old_string"), args.get("new_string")
        if not isinstance(old, str) or len(old) < 4096 or not isinstance(new, str):
            continue
        if new.startswith(old):
            digest = hashlib.sha256(old.encode("utf-8", "surrogatepass")).hexdigest()
            prefix = f"[Archived unchanged edit prefix: {len(old)} characters, sha256 {digest}]"
            args.update(old_string=prefix, new_string=prefix + new[len(old):])
        elif include_replacements:
            prefix = os.path.commonprefix((old, new))
            old_tail, new_tail = old[len(prefix):], new[len(prefix):]
            suffix = os.path.commonprefix((old_tail[::-1], new_tail[::-1]))[::-1]
            if max(len(prefix), len(suffix)) < 4096:
                continue
            def shared(text):
                if len(text) < 4096:
                    return text
                digest = hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest()
                return f"{text[:128]}[Archived unchanged edit text: {len(text)} characters, sha256 {digest}]{text[-128:]}"
            left, right = shared(prefix), shared(suffix)
            args.update(old_string=left + old_tail[:len(old_tail)-len(suffix)] + right,
                        new_string=left + new_tail[:len(new_tail)-len(suffix)] + right)
        else:
            continue
        projected[index] = {**item, "arguments": json.dumps(args, ensure_ascii=False, separators=(",", ":"))}
    return projected


def _body(item):
    return canonical_json(item.get("content"))


def _carry_items(source, replacement):
    """Preserve the compactor's user context, including media and repeated requests."""
    known = {_body(item) for item in source if item.get("type") == "message"}
    old_checkpoints = {item.get("encrypted_content") for item in source if item.get("type") == "compaction"}
    checkpoints = [item for item in replacement if item.get("type") == "compaction"]
    if (len(checkpoints) != 1 or not checkpoints[0].get("encrypted_content")
            or checkpoints[0]["encrypted_content"] in old_checkpoints):
        raise ValueError("Provider did not commit a new encrypted compaction")
    seen = {}
    carry = []
    for item in replacement:
        kind = item.get("type")
        if kind == "additional_tools":
            continue  # Native resume renders the original thread's tools.
        if kind == "message":
            body = _body(item)
            role = item["role"]
            if role in {"developer", "system"} and body not in known:
                continue  # Scratch thread's generated instructions.
            content = item["content"]
            if role == "user" and body not in known and len(content) == 1 and any(
                part.get("text", "").startswith("<environment_context>") for part in content
            ):
                continue
            if role == "user" and len(body) > 512 and all(part.get("type") == "input_text" for part in content):
                # Preserve occurrences and order. Large identical scheduler envelopes
                # can otherwise exhaust native cross-window retention on their own.
                if body in seen:
                    item = {**item, "content": [{"type": "input_text", "text":
                        f"[Repeated user message, identical to compacted message {seen[body]}.]"}]}
                else:
                    seen[body] = len(carry) + 1
        carry.append(item)
    return carry


def _model_item(item):
    # Codex may allocate fresh item IDs on injection.
    return {k: v for k, v in item.items() if k not in {"id", "internal_chat_message_metadata_passthrough"}}


def _digest(items):
    digest = hashlib.sha256()
    for item in items:
        digest.update(canonical_json(_model_item(item), ensure_ascii=True).encode())
        digest.update(b"\n")
    return digest.hexdigest()


def _instruction(item):
    return item.get("type") == "message" and item.get("role") in {"developer", "system"}


def _native_header(item):
    if _instruction(item) or item.get("type") == "additional_tools":
        return True
    content = item.get("content") or []
    return (item.get("type") == "message" and item.get("role") == "user" and len(content) == 1
            and content[0].get("type") == "input_text"
            and content[0].get("text", "").strip().startswith("<environment_context>")
            and content[0]["text"].strip().endswith("</environment_context>"))


def carry_proof(items):
    header = []
    for item in items:
        if not _instruction(item):
            break
        header.append(_digest([item]))
    return {"count": len(items), "sha256": _digest(items), "header": header,
            "body_sha256": _digest(items[len(header):])}


def matches_carry(compaction, proof):
    count = proof["count"]
    if not compaction or count <= 0 or len(compaction.replacement_history) < count:
        return False
    actual = compaction.replacement_history
    if "header" not in proof:  # Already checkpointed by an older Worker.
        return _digest(actual[-count:]) == proof["sha256"]
    # Native resume rebuilds its header around retained developer messages.
    # The complete business suffix, including the encrypted checkpoint, must
    # still be byte-equivalent in model order and multiplicity.
    body_start = len(actual) - count + len(proof["header"])
    if _digest(actual[body_start:]) != proof["body_sha256"]:
        return False
    expected = iter(proof["header"])
    pending = next(expected, None)
    for item in actual[:body_start]:
        if not _native_header(item):
            return False
        if pending is not None and _digest([item]) == pending:
            pending = next(expected, None)
    return pending is None


def _compaction_windows(items, *, target_tokens=192 * 1024):
    """Compact complete exchanges even when a long turn has no further user message."""
    window = []
    size = 0
    pending = set()
    for item in items:
        kind = item.get("type")
        # A single imported turn can contain many tool exchanges. A completed
        # exchange is also a safe boundary, including between parallel batches.
        new_user_turn = kind == "message" and item.get("role") == "user"
        after_tool_result = window and window[-1].get("type") in {"function_call_output", "custom_tool_call_output"}
        if size >= target_tokens and not pending and (new_user_turn or after_tool_result):
            yield window
            window = []
            size = 0
        if kind in {"function_call", "custom_tool_call"}:
            pending.add(item.get("call_id"))
        elif kind in {"function_call_output", "custom_tool_call_output"}:
            pending.discard(item.get("call_id"))
        window.append(item)
        size += approximate_value_tokens(item)
    if window:
        yield window


def _compact_windows(session, backend, scratch, source, *, target_tokens=192 * 1024):
    client, cancel = session.client, session.provider_cancelled
    options = backend._compaction_wait_options()
    windows = list(_compaction_windows(source, target_tokens=target_tokens))

    def progress(batch, status):
        session.context.emit("history_compaction", {"batch": batch, "total": len(windows), "status": status})

    batch = 0
    try:
        for batch, window in enumerate(windows, start=1):
            progress(batch, "running")
            for offset in range(0, len(window), 16):
                client.request("thread/inject_items", {"threadId": scratch, "items": window[offset:offset + 16]},
                               cancellation_requested=cancel)
            client.compact_thread(scratch, cancellation_requested=cancel, **options)
        client.unload_for_compaction_config(scratch, cancel)
        compact = backend._latest_compaction(session.route, scratch)
        if not compact:
            raise RuntimeError("Provider did not persist the staged compaction")
        carry = _carry_items(source, compact.replacement_history)
    except Exception:
        if batch:
            progress(batch, "failed")
        raise
    if batch:
        progress(batch, "completed")
    return carry


def compact_import_prefix(session, backend, items):
    """Send the selected prefix to one native compaction on an independent thread."""
    client, cancel = session.client, session.provider_cancelled
    model = session.request.runtime_options.get("model")
    scratch = client.start_thread({
        "cwd": session.request.cwd, "ephemeral": False, "approvalPolicy": "never", "sandbox": "read-only",
        **({"model": model} if model else {}), "config": {"thread_unload_delay_secs": 0},
    }, cancellation_requested=cancel)["thread"]["id"]
    if not scratch or scratch == session.thread_id:
        raise RuntimeError("Provider did not create an independent compaction thread")

    def progress(status):
        session.context.emit("history_compaction", {"batch": 1, "total": 1, "status": status})

    try:
        progress("running")
        for offset in range(0, len(items), 16):
            client.request("thread/inject_items", {"threadId": scratch, "items": items[offset:offset + 16]},
                           cancellation_requested=cancel)
        client.compact_thread(scratch, cancellation_requested=cancel, **backend._compaction_wait_options())
        client.unload_for_compaction_config(scratch, cancel)
        compact = backend._latest_compaction(session.route, scratch)
        if not compact or not compact.replacement_history:
            raise RuntimeError("Provider did not persist the prefix compaction")
        progress("completed")
        return list(compact.replacement_history)
    except Exception:
        progress("failed")
        raise
    finally:
        try:
            client.request("thread/archive", {"threadId": scratch})
        except Exception:
            logging.getLogger(__name__).exception("Could not archive Codex prefix compaction thread %s", scratch)


def staged_compaction(run):
    session, backend = run.session, run.backend
    client, cancel = session.client, session.provider_cancelled
    route, original = session.route, session.thread_id
    path = Path(backend.account_registry.find_thread_rollout(route.account_id, original))
    source = projected_items(path)
    model = run.request.runtime_options.get("model")
    config = {**run.turn_options["config"], "thread_unload_delay_secs": 0}
    scratch = client.start_thread({
        "cwd": run.request.cwd, "ephemeral": False, "approvalPolicy": "never", "sandbox": "read-only",
        **({"model": model} if model else {}), "config": {"thread_unload_delay_secs": 0},
    }, cancellation_requested=cancel)["thread"]["id"]
    if not scratch or scratch == original:
        raise RuntimeError("Provider did not create an independent compaction thread")
    options = backend._compaction_wait_options()

    def install(thread, carry):
        if client.active_turn_id(thread):
            raise RuntimeError("Thread became active during Codex compaction recovery")
        client.unload_for_compaction_config(thread, cancel)
        install_config = {**config, "features.token_budget": True}
        client.request("thread/resume", {"threadId": thread, "excludeTurns": True, "config": install_config},
                       cancellation_requested=cancel)
        client.threads.mark_loaded(thread)
        try:
            client.request("thread/inject_items", {
                "threadId": thread, "items": [{"item": item, "retention": "always"} for item in carry],
            }, cancellation_requested=cancel)
            client.compact_thread(thread, cancellation_requested=cancel, **options)
        finally:
            client.unload_for_compaction_config(thread, cancel)
        actual = backend._latest_compaction(route, thread)
        if not matches_carry(actual, carry_proof(carry)):
            raise RuntimeError("Native window did not retain the complete staged compaction")

    try:
        carry = _compact_windows(session, backend, scratch, source)
        install(scratch, carry)  # Exercise the native retention budget before touching the live window.
    finally:
        client.request("thread/archive", {"threadId": scratch})
    if source != projected_items(path):
        raise RuntimeError("Codex window changed while preparing recovery")
    run.overflow_attempt["carry"] = carry_proof(carry)
    run.persist_recovery_state(run.provider_recovery_state)
    install(original, carry)
