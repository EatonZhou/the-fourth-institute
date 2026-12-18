"""Every slow instruction emits one timing record. Representative calls also
include stack frequencies, sampled by a single background thread.
"""
from __future__ import annotations

import _thread
import collections
import json
import os
import queue
from time import perf_counter
import sys
import threading
import time
import traceback
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

SAMPLE_AFTER = 0.5
INTERVAL = 0.05
LOG_AFTER = 2.0
DETAIL_INTERVAL = 60.0
_PORTAL = Path(__file__).resolve().parents[2].as_posix() + "/"

_running: dict[int, dict[str, Any]] = {}
# Keys contain only the operation and scope, never request arguments or locals.
_detail_after: dict[tuple[str, str, str], float] = {}
_events = queue.SimpleQueue()
_workers = {}


def _after_fork():
    global _events
    _workers.clear()
    _running.clear()
    _detail_after.clear()
    _events = queue.SimpleQueue()


if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_after_fork)


def _sample_calls(due: list[dict[str, Any]]) -> None:
    # A frame keeps its request locals alive. Confine the snapshot to this
    # call so the long-lived sampler never holds completed requests while idle.
    frames = sys._current_frames()
    try:
        for call in due:
            frame = frames.get(call['thread_id'])
            if frame is None:
                continue
            try:
                stack = traceback.StackSummary.extract(traceback.walk_stack(frame), lookup_lines=False)
                stack.reverse()
            finally:
                del frame
            portal = [_frame(entry) for entry in stack
                      if _PORTAL in entry.filename.replace('\\', '/')
                      and '/site-packages/' not in entry.filename.replace('\\', '/')]
            innermost = ' < '.join([_frame(stack[-1]), *reversed(portal[-3:])])
            if not call.get("finished"):
                call['samples'] += 1
                call['inclusive'].update(set(portal))
                call['innermost'][innermost] += 1
    finally:
        frames.clear()


def _frame(entry: traceback.FrameSummary) -> str:
    path = entry.filename.replace('\\', '/')
    if "/site-packages/" in path:
        path = path.split("/site-packages/", 1)[1]
    elif _PORTAL in path:
        path = path.split(_PORTAL, 1)[1]
    else:
        path = path.rsplit("/", 1)[-1]
    return f"{path}:{entry.lineno} {entry.name}"


def _finish(call, ended):
    seconds = ended - call["started"]
    key = call["key"]
    if call["selected"]:
        if seconds >= LOG_AFTER and call["samples"]:
            _detail_after[key] = ended + DETAIL_INTERVAL
        else:
            _detail_after.pop(key, None)
    if seconds >= LOG_AFTER:
        owner, instruction, scope = key
        line = "HATG slow instruction profile: " + json.dumps({
            "owner": owner, "instruction": instruction, "scope": scope, "seconds": round(seconds, 3),
            "samples": call["samples"], "interval": INTERVAL, "sampled_after": SAMPLE_AFTER,
            "frames": call["inclusive"].most_common(16) if call["samples"] else [],
            "innermost": call["innermost"].most_common(6) if call["samples"] else [],
        }, ensure_ascii=False, separators=(",", ":"))
        try:
            print(line, file=sys.stderr, flush=True)
        except (OSError, ValueError):
            pass  # Diagnostics must survive a closed or redirected stream.


def _sample():
    deadline = perf_counter() + INTERVAL
    while True:
        try:
            call, ended = _events.get(timeout=max(0, deadline - perf_counter()) if _running else None)
        except queue.Empty:
            pass
        else:
            if ended is None:
                _running[id(call)] = call
            else:
                _running.pop(id(call), None)
                _finish(call, ended)
        if perf_counter() < deadline:
            continue
        now = time.monotonic()
        for key in [key for key, until in _detail_after.items() if until <= now]:
            del _detail_after[key]
        due = []
        for call in _running.values():
            if call.get("finished") or now - call["started"] < SAMPLE_AFTER:
                continue
            if not call["selected"]:
                key = call["key"]
                if key in _detail_after:
                    continue
                _detail_after[key] = float("inf")
                call["inclusive"] = collections.Counter()
                call["innermost"] = collections.Counter()
                call["selected"] = True
            due.append(call)
        if due:
            _sample_calls(due)
        deadline = perf_counter() + INTERVAL


@contextmanager
def track(owner: str, instruction: str, *, scope: str = "handler") -> Iterator[None]:
    if not _workers:
        ticket = object()
        if _workers.setdefault("sampler", ticket) is ticket:
            try:
                # Thread.start() waits for its bootstrap event on the request thread.
                _thread.start_new_thread(_sample, ())
            except RuntimeError:
                _workers.pop("sampler", None)
                yield
                return
    call = {
        "key": (owner, instruction, scope), "selected": False,
        "thread_id": threading.get_ident(), "started": time.monotonic(), "samples": 0,
    }
    _events.put((call, None))
    try:
        yield
    finally:
        call["finished"] = True
        _events.put((call, time.monotonic()))
