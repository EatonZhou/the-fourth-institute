"""Read the native conversation store for usage and committed compact checkpoints."""
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import sqlite3
from urllib.parse import parse_qs, urlsplit

from ...native.session_compaction import NativeCompaction, summary_history


def _pb_fields(buf):
    pos, end = 0, len(buf)
    while pos < end:
        tag = shift = 0
        while pos < end:
            b = buf[pos]
            pos += 1
            tag |= (b & 0x7F) << shift
            if not (b & 0x80):
                break
            shift += 7
        field, wtype = tag >> 3, tag & 7
        if wtype == 0:
            val = shift = 0
            while pos < end:
                b = buf[pos]
                pos += 1
                val |= (b & 0x7F) << shift
                if not (b & 0x80):
                    break
                shift += 7
            yield field, wtype, val
        elif wtype == 1:
            pos += 8
        elif wtype == 2:
            ln = shift = 0
            while pos < end:
                b = buf[pos]
                pos += 1
                ln |= (b & 0x7F) << shift
                if not (b & 0x80):
                    break
                shift += 7
            yield field, wtype, buf[pos:pos + ln]
            pos += ln
        elif wtype == 5:
            pos += 4
        else:
            return


def _step_usage(blob):
    """Extract canonical single-request token usage from CortexStepGeneratorMetadata."""
    vals = {}
    for f1, w1, v1 in _pb_fields(blob):
        if f1 == 1 and w1 == 2:
            for f2, w2, v2 in _pb_fields(v1):
                if f2 == 4 and w2 == 2:
                    for f3, w3, v3 in _pb_fields(v2):
                        if w3 == 0:
                            vals[f3] = int(v3)
    uncached = vals.get(2, 0) + vals.get(4, 0)
    cached = vals.get(5, 0)
    thinking = vals.get(9, 0)
    output = vals.get(3, 0) or (vals.get(10, 0) + thinking)
    input_tokens = uncached + cached
    usage = {
        "input_tokens": input_tokens,
        "cached_input_tokens": cached,
        "output_tokens": output,
        "reasoning_output_tokens": thinking,
        "total_tokens": input_tokens + output,
    }
    return {k: v for k, v in usage.items() if v > 0}


def _read_steps(env, sid, after_idx=-1):
    """Read per-step usage rows from Antigravity's conversation SQLite database."""
    home = env.get("GEMINI_HOME") if isinstance(env, dict) else ""
    db_path = Path(home) / "antigravity-acp" / "conversations" / f"{sid}.db" if home and sid else None
    if not db_path or not db_path.is_file():
        return after_idx, []
    try:
        with sqlite3.connect(db_path, timeout=1.0) as conn:
            rows = conn.execute(
                "SELECT idx, data FROM gen_metadata WHERE idx > ? ORDER BY idx",
                (after_idx,),
            ).fetchall()
    except sqlite3.Error:
        return after_idx, []
    if not rows:
        return after_idx, []
    steps = [u for _, data in rows if isinstance(data, (bytes, memoryview)) and (u := _step_usage(bytes(data)))]
    return int(rows[-1][0]), steps


_INVALID_ARGUMENT = b"INVALID_ARGUMENT (code 400):"
BAD_REQUEST_MESSAGE = "Antigravity INVALID_ARGUMENT (HTTP 400): Google rejected the model request."


def continuation_key(session_id, route, model):
    """Match a continuation to its native conversation without exposing the session ID."""
    if not all((session_id, route, model)):
        return ""
    return hashlib.sha256(json.dumps([session_id, route, model]).encode()).hexdigest()


_VERIFY = b"PERMISSION_DENIED (code 403): Verify your account to continue."
VERIFICATION_REQUIRED = "Antigravity requires Google account verification (HTTP 403)"


def _field(data, number):
    return next((v for k, w, v in _pb_fields(data) if k == number and w == 2), b"")


def _verification_link(report):
    for k, wire, value in _pb_fields(report):
        if k != 10 or wire != 2:
            continue
        info = json.loads(value)
        if (info.get("@type") != "type.googleapis.com/google.rpc.ErrorInfo"
                or info.get("reason") != "VALIDATION_REQUIRED"):
            continue
        link = info.get("metadata", {}).get("validation_url", "")
        url = urlsplit(link)
        query = parse_qs(url.query, keep_blank_values=True)
        if (url.scheme == "https" and url.netloc == "accounts.google.com"
                and url.path == "/v3/signin/continue" and not url.fragment
                and set(query) <= {"plt", "continue", "sarp", "scc", "flowName", "authuser"}
                and len(query.get("plt", [])) == 1 and query["plt"][0]
                and query.get("continue") == ["https://developers.google.com/gemini-code-assist/auth/auth_success_gemini"]):
            return link
    return ""


def verification_url(home, sid):
    """Resolve only the failed check's native challenge, never log or persist the URL."""
    if not sid or not re.fullmatch(r"[a-zA-Z0-9_-]+", sid):
        return ""
    db = Path(home) / "antigravity-acp" / "conversations" / f"{sid}.db"
    try:
        with closing(sqlite3.connect(db.absolute().as_uri() + "?mode=ro", uri=True, timeout=1)) as conn:
            row = conn.execute("SELECT step_payload FROM steps WHERE step_type=17 AND status=3 ORDER BY idx DESC LIMIT 1").fetchone()
        if row:
            report = _field(_field(row[0], 24), 3)
            if _field(report, 2).strip() == _VERIFY:
                return _verification_link(report)
    except (sqlite3.Error, ValueError, AttributeError, TypeError, IndexError):
        pass
    return ""


def _native_error_message(payload, *, generation=False):

    # A failed generation can be committed before its separate error report.
    # Read only the status code and signature, never expose transport details.
    if generation:
        details = _field(payload or b"", 31)
        code = next((v for k, wire, v in _pb_fields(details) if k == 7 and wire == 0), None)
        if code == 403 and _field(details, 2).strip() == _VERIFY:
            return VERIFICATION_REQUIRED
        if code == 400 and _INVALID_ARGUMENT in _field(details, 2):
            return BAD_REQUEST_MESSAGE
        return None
    # Cortex error report -> public diagnostic -> provider status text.
    diagnostic = _field(_field(_field(payload or b"", 24), 3), 2)
    if diagnostic.strip() == _VERIFY:
        return VERIFICATION_REQUIRED
    if diagnostic.startswith(_INVALID_ARGUMENT):
        return BAD_REQUEST_MESSAGE
    if diagnostic.startswith(b"RESOURCE_EXHAUSTED (code 429): Individual quota reached"):
        message = "Antigravity account quota exhausted (HTTP 429)"
        reset = re.search(rb"Resets in ([0-9hms]{1,20})\.", diagnostic)
        return message + (f". Resets in {reset[1].decode('ascii')}." if reset else "")
    return "Antigravity terminated the turn with a native error report"


def _native_tail(env, sid):
    """Return (index, committed error) from the native step stream for this session."""
    home = env.get("GEMINI_HOME")
    if not home or not sid or Path(sid).name != sid:
        return None
    db = Path(home) / "antigravity-acp" / "conversations" / f"{sid}.db"
    if not db.exists():
        return (-1, False)
    try:
        with closing(sqlite3.connect(db.absolute().as_uri() + "?mode=ro", uri=True, timeout=1)) as conn:
            row = conn.execute("""SELECT idx, step_type, status,
                CASE WHEN (step_type=17 AND status=3) OR (step_type=15 AND status=7)
                     THEN step_payload END FROM steps ORDER BY idx DESC LIMIT 1""").fetchone()
    except sqlite3.Error:
        return None
    # Cortex error-report step (17), committed (3).
    if not row:
        return (-1, None)
    if row[1:3] == (15, 7):
        return row[0], _native_error_message(row[3], generation=True)
    return row[0], _native_error_message(row[3]) if row[1:3] == (17, 3) else None


def _checkpoint(sid, idx, payload):
    # CortexStep.checkpoint (30), checkpoint summary (5) and metadata.created_at (5/1).
    fields = {k: v for k, wire, v in _pb_fields(payload) if wire == 2}
    checkpoint = dict((k, v) for k, wire, v in _pb_fields(fields[30]) if wire == 2)
    summary = checkpoint[5].decode("utf-8").strip()
    metadata = {k: v for k, wire, v in _pb_fields(fields[5]) if wire == 2}
    timestamp = {k: v for k, wire, v in _pb_fields(metadata[1]) if wire == 0}
    created = datetime.fromtimestamp(timestamp[1] + timestamp.get(2, 0) / 1e9, timezone.utc).isoformat()
    if not summary:
        raise ValueError("Empty Antigravity checkpoint summary")
    return NativeCompaction(f"{sid}:checkpoint:{idx}", created, created, summary_history(summary))


def _checkpoint_rows(env, sid, after_idx, *, latest=False):
    if not sid or Path(sid).name != sid:
        raise ValueError("Invalid Antigravity session ID")
    db = Path(env["GEMINI_HOME"]) / "antigravity-acp" / "conversations" / f"{sid}.db"
    if not db.is_file():
        return []
    order = "DESC LIMIT 1" if latest else "ASC"
    with closing(sqlite3.connect(db.absolute().as_uri() + "?mode=ro", uri=True, timeout=2)) as conn:
        return conn.execute(
            "SELECT idx, step_payload FROM steps WHERE idx > ? AND step_type=23 AND status=3 "
            f"ORDER BY idx {order}", (after_idx,),
        ).fetchall()


def _committed_checkpoints(env, sid, after_idx):
    for idx, payload in _checkpoint_rows(env, sid, after_idx):
        yield idx, _checkpoint(sid, idx, payload)


def _latest_checkpoint(env, sid):
    rows = _checkpoint_rows(env, sid, -1, latest=True)
    return _checkpoint(sid, *rows[0]) if rows else None
