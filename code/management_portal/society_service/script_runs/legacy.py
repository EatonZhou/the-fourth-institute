"""Drain only pre-cutover native processes. New admissions always have native_process."""
import json

from . import runtime, store


def collect(identifier):
    root = runtime.RUN_ROOT / identifier
    result = root / "result.json"
    try:
        data = json.loads(result.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return False
    fields = {"status", "finished_at", "duration_seconds", "exit_code", "error_code",
              "stdout_truncated", "stderr_truncated", "outputs", "artifacts", "stderr_tail"}
    if not isinstance(data, dict) or data.keys() - fields:
        raise ValueError("Invalid pre-cutover ScriptRun result")
    store.finish(identifier, data)
    for name in ("runner.json", "payload.json", "result.json"):
        (root / name).unlink(missing_ok=True)
    return True
