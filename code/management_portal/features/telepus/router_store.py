from __future__ import annotations
from management_common.clock import utc_now

import os
import re
import logging
import secrets
from contextlib import contextmanager, nullcontext
from contextvars import ContextVar
from functools import lru_cache
from datetime import timedelta
from typing import Any

from management_common.clock import utc_now_iso as now_iso
from management_common.json_columns import jsonb_text
from . import postgres as telepus_postgres
from .database_time import iso_time


TELEGRAM_BOT_TOKEN_RE = re.compile(r"\b\d{8,12}:AA[A-Za-z0-9_-]{20,}\b")
MODES = ("assistant", "exact")


def document(value: Any) -> str:
    return jsonb_text(value, ensure_ascii=False, sort_keys=True)


SCHEMA_DDL = """
CREATE TABLE IF NOT EXISTS meta (
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL
);

-- One row per Telegram chat: who it acts as, where its messages go and how far
-- the reply refresh has read the target's Conversation.
CREATE TABLE IF NOT EXISTS chat_state (
  chat_id TEXT PRIMARY KEY,
  chat_type TEXT NOT NULL DEFAULT '',
  telegram_user_id TEXT NOT NULL DEFAULT '',
  portal_actor TEXT NOT NULL DEFAULT '',
  mode TEXT NOT NULL DEFAULT 'assistant',
  exact_resident_id TEXT NOT NULL DEFAULT '',
  watch_resident_id TEXT NOT NULL DEFAULT '',
  waiting_notice JSONB NOT NULL DEFAULT '{}',
  watch_cursor BIGINT NOT NULL DEFAULT 0,
  created_at TIMESTAMPTZ NOT NULL,
  updated_at TIMESTAMPTZ NOT NULL
);

-- Each message this chat delivered to Portal; open until its input ends.
CREATE TABLE IF NOT EXISTS inputs (
  message_id TEXT PRIMARY KEY,
  chat_id TEXT NOT NULL,
  resident_id TEXT NOT NULL,
  platform_message_id BIGINT NOT NULL DEFAULT 0,
  excerpt TEXT NOT NULL DEFAULT '',
  open BOOLEAN NOT NULL DEFAULT TRUE,
  created_at TIMESTAMPTZ NOT NULL,
  updated_at TIMESTAMPTZ NOT NULL
);
CREATE INDEX IF NOT EXISTS inputs_open_idx ON inputs(chat_id, open);

-- Which Portal message a Telegram message shows, so a Telegram reply quotes it.
CREATE TABLE IF NOT EXISTS message_links (
  chat_id TEXT NOT NULL,
  telegram_message_id BIGINT NOT NULL,
  resident_id TEXT NOT NULL,
  message_id TEXT NOT NULL,
  created_at TIMESTAMPTZ NOT NULL,
  excerpt TEXT NOT NULL DEFAULT '',
  PRIMARY KEY (chat_id, telegram_message_id)
);

-- A question set being answered in Telegram, one question at a time.
CREATE TABLE IF NOT EXISTS question_sessions (
  session_id TEXT PRIMARY KEY,
  chat_id TEXT NOT NULL,
  resident_id TEXT NOT NULL,
  source_message_id TEXT NOT NULL,
  answer_message_id TEXT NOT NULL,
  questions_json JSONB NOT NULL,
  question_source JSONB NOT NULL DEFAULT '{}',
  answers_json JSONB NOT NULL DEFAULT '{}',
  step INTEGER NOT NULL DEFAULT 0,
  lendable BOOLEAN NOT NULL DEFAULT FALSE,
  telegram_message_id BIGINT NOT NULL DEFAULT 0,
  status TEXT NOT NULL DEFAULT 'open',
  created_at TIMESTAMPTZ NOT NULL,
  updated_at TIMESTAMPTZ NOT NULL,
  UNIQUE (chat_id, answer_message_id)
);

CREATE TABLE IF NOT EXISTS attachment_deliveries (
  token TEXT PRIMARY KEY,
  chat_id TEXT NOT NULL,
  telegram_user_id TEXT NOT NULL,
  portal_actor TEXT NOT NULL,
  source_message_id TEXT NOT NULL DEFAULT '',
  attachment_json JSONB NOT NULL,
  is_callback BOOLEAN NOT NULL DEFAULT FALSE,
  status TEXT NOT NULL DEFAULT 'pending',
  telegram_message_id TEXT NOT NULL DEFAULT '',
  last_error TEXT NOT NULL DEFAULT '',
  created_at TIMESTAMPTZ NOT NULL,
  updated_at TIMESTAMPTZ NOT NULL,
  expires_at TIMESTAMPTZ NOT NULL
);

CREATE TABLE IF NOT EXISTS processed_updates (
  update_id BIGINT PRIMARY KEY,
  processed_at TIMESTAMPTZ NOT NULL
);
CREATE INDEX IF NOT EXISTS processed_update_expiry ON processed_updates(processed_at);
"""


@lru_cache(maxsize=8)
def _install_schema(pid, dsn, schema):
    with telepus_postgres.connect(dsn, schema) as conn:
        if conn.execute("SELECT to_regclass(?) IS NOT NULL AND to_regclass(?) IS NOT NULL",
                        (schema + ".meta", schema + ".attachment_expiry")).fetchone()[0]:
            return
        conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(?, 0))", ("portal:schema:" + schema,))
        conn.execute(f'CREATE SCHEMA IF NOT EXISTS "{schema}"')
        if not conn.execute("SELECT to_regclass(current_schema() || '.meta')").fetchone()[0]:
            from .weixin_schema import NOTIFICATION_DDL, init_tables, install_route_notifications

            conn.executescript(SCHEMA_DDL)
            init_tables(conn)
            conn.executescript(NOTIFICATION_DDL)
            install_route_notifications(conn.raw, schema)
            conn.execute("ALTER TABLE notification_deliveries "
                         "ADD COLUMN external_message_id TEXT NOT NULL DEFAULT '', "
                         "ADD COLUMN quote_fingerprints JSONB NOT NULL DEFAULT '[]', "
                         "ADD COLUMN is_summary BOOLEAN NOT NULL DEFAULT FALSE")

        conn.execute("CREATE INDEX IF NOT EXISTS attachment_expiry ON attachment_deliveries(expires_at, token)")


class RouterStore:
    """Bridge state in the Telepus PostgreSQL schema (``telepus_postgres``)."""

    def __init__(self, schema: str | None = None):
        self.schema = telepus_postgres.schema_name(schema)
        self._transaction = ContextVar("telepus_transaction", default=None)
        self._dsn = telepus_postgres.database_url()

    def connect(self):
        active = self._transaction.get()
        return nullcontext(active) if active is not None else telepus_postgres.connect(self._dsn, self.schema)

    @contextmanager
    def transaction(self, *, connection=None):
        self.init_schema()
        session = nullcontext(connection) if connection is not None else self.connect()
        with session as conn, conn.raw.transaction():
            token = self._transaction.set(conn)
            try:
                yield conn
            finally:
                self._transaction.reset(token)

    def init_schema(self) -> None:
        _install_schema(os.getpid(), self._dsn, self.schema)

    # -- chats -------------------------------------------------------------------

    @staticmethod
    def _chat(row: Any, chat_id: str) -> dict[str, Any]:
        if not row:
            return {"chat_id": str(chat_id), "chat_type": "", "telegram_user_id": "", "portal_actor": "",
                    "mode": "assistant", "exact_resident_id": "", "watch_resident_id": "", "watch_cursor": 0}
        return {
            "chat_id": row["chat_id"], "chat_type": row["chat_type"],
            "telegram_user_id": row["telegram_user_id"], "portal_actor": row["portal_actor"],
            "mode": row["mode"] if row["mode"] in MODES else "assistant",
            "exact_resident_id": row["exact_resident_id"], "watch_resident_id": row["watch_resident_id"],
            "watch_cursor": int(row["watch_cursor"] or 0),
            "created_at": iso_time(row["created_at"]), "updated_at": iso_time(row["updated_at"]),
        }

    def get_chat_state(self, chat_id: str) -> dict[str, Any]:
        self.init_schema()
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM chat_state WHERE chat_id = ?", (str(chat_id),)).fetchone()
        return self._chat(row, chat_id)

    def upsert_chat_state(self, chat_id: str, **fields: Any) -> dict[str, Any]:
        """Change the named fields of a chat; others keep their values."""
        self.init_schema()
        allowed = {"chat_type", "telegram_user_id", "portal_actor", "mode", "exact_resident_id",
                   "watch_resident_id", "watch_cursor"}
        unknown = set(fields) - allowed
        if unknown:
            raise ValueError(f"unknown chat fields: {sorted(unknown)}")
        if "mode" in fields and fields["mode"] not in MODES:
            raise ValueError("invalid chat mode")
        now = now_iso()
        with self.connect() as conn:
            conn.execute(
                "INSERT INTO chat_state(chat_id, created_at, updated_at) VALUES(?, ?, ?) ON CONFLICT(chat_id) DO NOTHING",
                (str(chat_id), now, now),
            )
            if fields:
                assignments = ", ".join(f"{name} = ?" for name in fields)
                conn.execute(
                    f"UPDATE chat_state SET {assignments}, updated_at = ? WHERE chat_id = ?",
                    (*fields.values(), now, str(chat_id)),
                )
            row = conn.execute("SELECT * FROM chat_state WHERE chat_id = ?", (str(chat_id),)).fetchone()
        return self._chat(row, chat_id)

    def watch_cursor(self, chat_id: str, resident_id: str, cursor: int) -> None:
        """Advance the refresh cursor only while the chat still watches that Resident."""
        self.init_schema()
        with self.connect() as conn:
            conn.execute(
                "UPDATE chat_state SET watch_cursor = GREATEST(watch_cursor, ?), updated_at = ? "
                "WHERE chat_id = ? AND watch_resident_id = ?",
                (int(cursor), now_iso(), str(chat_id), str(resident_id)),
            )

    def watched_chats(self, limit: int = 100, channel: str = "telegram") -> list[dict[str, Any]]:
        self.init_schema()
        from .configuration import prefix
        scope = prefix() if channel == "telegram" else ""
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM chat_state WHERE watch_resident_id != '' AND channel=? AND chat_id LIKE ? ORDER BY updated_at DESC LIMIT ?",
                (channel, scope + "%", int(limit)),
            ).fetchall()
        return [self._chat(row, row["chat_id"]) for row in rows]

    # -- inputs and replies ----------------------------------------------------------

    def record_input(self, chat_id: str, resident_id: str, message_id: str, platform_message_id: int,
                     excerpt: str = "") -> None:
        self.init_schema()
        now = now_iso()
        with self.connect() as conn:
            conn.execute(
                "INSERT INTO inputs(message_id, chat_id, resident_id, platform_message_id, excerpt, open, "
                "created_at, updated_at) VALUES(?, ?, ?, ?, ?, TRUE, ?, ?) ON CONFLICT(message_id) DO NOTHING",
                (str(message_id), str(chat_id), str(resident_id), int(platform_message_id or 0),
                 str(excerpt or ""), now, now),
            )

    def input(self, message_id: str) -> dict[str, Any] | None:
        self.init_schema()
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM inputs WHERE message_id = ?", (str(message_id),)).fetchone()
        return dict(row) if row else None

    def open_inputs(self, chat_id: str, resident_id: str = "", *, with_version=False) -> list[dict[str, Any]]:
        self.init_schema()
        columns = "*, xmin::text AS version" if with_version else "*"
        sql = f"SELECT {columns} FROM inputs WHERE chat_id = ? AND open"
        params: list[Any] = [str(chat_id)]
        if resident_id:
            sql += " AND resident_id = ?"
            params.append(str(resident_id))
        with self.connect() as conn:
            rows = conn.execute(sql + " ORDER BY created_at", params).fetchall()
        return [dict(row) for row in rows]

    def close_observed_input(self, entry):
        with self.connect() as conn:
            return bool(conn.execute(
                "UPDATE inputs SET open=FALSE, updated_at=? WHERE message_id=? AND open AND xmin::text=?",
                (now_iso(), entry["message_id"], entry["version"])).rowcount)

    def close_input(self, message_id: str) -> None:
        self.init_schema()
        with self.connect() as conn:
            conn.execute("UPDATE inputs SET open = FALSE, updated_at = ? WHERE message_id = ?",
                         (now_iso(), str(message_id)))

    def telegram_input_ids(self, chat_id: str, message_ids: list[str]) -> set[str]:
        if not message_ids:
            return set()
        self.init_schema()
        marks = ", ".join("?" for _ in message_ids)
        with self.connect() as conn:
            rows = conn.execute(
                f"SELECT message_id FROM inputs WHERE chat_id = ? AND message_id IN ({marks})",
                (str(chat_id), *map(str, message_ids)),
            ).fetchall()
        return {str(row["message_id"]) for row in rows}

    def reopen_input(self, message_id: str) -> None:
        self.init_schema()
        with self.connect() as conn:
            conn.execute("UPDATE inputs SET open = TRUE, updated_at = ? WHERE message_id = ?",
                         (now_iso(), str(message_id)))

    def drop_question_session(self, session_id: str) -> None:
        """Forget a session whose prompt never reached Telegram, so the next refresh opens it again."""
        self.init_schema()
        with self.connect() as conn:
            conn.execute("DELETE FROM question_sessions WHERE session_id = ? AND telegram_message_id = 0",
                         (str(session_id),))

    def rewind_watch_cursor(self, chat_id: str, resident_id: str, cursor: int) -> None:
        """Move the watch cursor back after a failed send; replies already sent stay claimed."""
        self.init_schema()
        with self.connect() as conn:
            conn.execute(
                "UPDATE chat_state SET watch_cursor = LEAST(watch_cursor, ?), updated_at = ? "
                "WHERE chat_id = ? AND watch_resident_id = ?",
                (int(cursor), now_iso(), str(chat_id), str(resident_id)))

    def link_message(self, chat_id: str, telegram_message_id: int, resident_id: str, message_id: str,
                     excerpt: str = "") -> None:
        if not telegram_message_id or not message_id:
            return
        self.init_schema()
        with self.connect() as conn:
            conn.execute(
                "INSERT INTO message_links(chat_id, telegram_message_id, resident_id, message_id, created_at, excerpt) "
                "VALUES(?, ?, ?, ?, ?, ?) ON CONFLICT(chat_id, telegram_message_id) DO UPDATE SET "
                "resident_id = excluded.resident_id, message_id = excluded.message_id, excerpt = excluded.excerpt",
                (str(chat_id), int(telegram_message_id), str(resident_id), str(message_id), now_iso(), str(excerpt)),
            )

    def linked_message(self, chat_id: str, telegram_message_id: int) -> dict[str, Any] | None:
        if not telegram_message_id:
            return None
        self.init_schema()
        with self.connect() as conn:
            row = conn.execute(
                "SELECT resident_id, message_id FROM message_links WHERE chat_id = ? AND telegram_message_id = ?",
                (str(chat_id), int(telegram_message_id)),
            ).fetchone()
            if row is None:
                # Inputs accepted before inbound links were introduced remain quotable.
                row = conn.execute(
                    "SELECT resident_id, message_id FROM inputs WHERE chat_id=? AND platform_message_id=?",
                    (str(chat_id), int(telegram_message_id)),
                ).fetchone()
        return dict(row) if row else None

    def linked_message_by_text(self, chat_id: str, excerpt: str) -> dict[str, Any] | None:
        from .quote_text import quote_text
        needle = quote_text(excerpt)
        if not needle:
            return None
        self.init_schema()
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT resident_id,message_id,telegram_message_id,excerpt,created_at FROM ("
                "SELECT resident_id,message_id,telegram_message_id,excerpt,created_at FROM message_links WHERE chat_id=? "
                "UNION ALL SELECT resident_id,message_id,platform_message_id,excerpt,created_at FROM inputs "
                "WHERE chat_id=? AND platform_message_id<>0) AS recent ORDER BY created_at DESC LIMIT 500",
                (str(chat_id), str(chat_id)),
            ).fetchall()
        matches = {}
        for row in rows:
            if needle in quote_text(row['excerpt']):
                matches[(row['resident_id'], row['message_id'])] = dict(row)
                if len(matches) > 1:
                    return None
        return next(iter(matches.values()), None)

    # -- question sets -------------------------------------------------------------------

    @staticmethod
    def _question(row: Any) -> dict[str, Any] | None:
        if not row:
            return None
        return {
            "session_id": row["session_id"], "chat_id": row["chat_id"], "resident_id": row["resident_id"],
            "source_message_id": row["source_message_id"], "answer_message_id": row["answer_message_id"],
            "question_source": row["question_source"],
            "questions": row["questions_json"] if isinstance(row["questions_json"], list) else [],
            "answers": row["answers_json"] if isinstance(row["answers_json"], dict) else {},
            "step": int(row["step"] or 0), "lendable": bool(row["lendable"]),
            "telegram_message_id": int(row["telegram_message_id"] or 0), "status": row["status"],
        }

    def open_question_session(self, *, chat_id: str, resident_id: str, source_message_id: str,
                              answer_message_id: str, questions: list[dict[str, Any]], lendable: bool, question_source=None) -> dict[str, Any] | None:
        """A new session for this question set; None when the chat already has one for it."""
        self.init_schema()
        now = now_iso()
        session_id = "q" + secrets.token_hex(6)
        with self.connect() as conn:
            cursor = conn.execute(
                "INSERT INTO question_sessions(session_id, chat_id, resident_id, source_message_id, answer_message_id, "
                "questions_json, lendable, created_at, updated_at,question_source) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(chat_id, answer_message_id) DO NOTHING",
                (session_id, str(chat_id), str(resident_id), str(source_message_id), str(answer_message_id),
                 document(questions), bool(lendable), now, now, document(question_source or {})),
            )
            if cursor.rowcount != 1:
                return None
            row = conn.execute("SELECT * FROM question_sessions WHERE session_id = ?", (session_id,)).fetchone()
        return self._question(row)

    def question_session(self, session_id: str, chat_id: str) -> dict[str, Any] | None:
        self.init_schema()
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM question_sessions WHERE session_id = ? AND chat_id = ?",
                               (str(session_id), str(chat_id))).fetchone()
        return self._question(row)

    def question_session_for_message(self, chat_id: str, telegram_message_id: int) -> dict[str, Any] | None:
        if not telegram_message_id:
            return None
        self.init_schema()
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM question_sessions WHERE chat_id = ? AND telegram_message_id = ? AND status = 'open'",
                (str(chat_id), int(telegram_message_id)),
            ).fetchone()
        return self._question(row)

    def active_question(self, chat_id: str) -> dict[str, Any] | None:
        self.init_schema()
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM question_sessions WHERE chat_id=? AND status='open' "
                               "ORDER BY created_at LIMIT 1", (chat_id,)).fetchone()
        return self._question(row)

    def update_question_session(self, session_id: str, **fields: Any) -> None:
        self.init_schema()
        columns = {"answers": "answers_json", "step": "step", "status": "status",
                   "telegram_message_id": "telegram_message_id"}
        values = [document(value) if name == "answers" else value for name, value in fields.items()]
        assignments = ", ".join(f"{columns[name]} = ?" for name in fields)
        with self.connect() as conn:
            conn.execute(f"UPDATE question_sessions SET {assignments}, updated_at = ? WHERE session_id = ?",
                         (*values, now_iso(), str(session_id)))

    # -- shared bookkeeping ------------------------------------------------------------------

    def append_audit(self, event_type: str, *, chat_id: str = "", telegram_user_id: str = "",
                     portal_actor: str = "", payload: dict[str, Any] | None = None) -> None:
        # Logs carry event types only. Payloads may include personal chat content.
        logging.getLogger(__name__).info("Telepus event %s", event_type)

    def mark_update_processed(self, update_id: int) -> bool:
        from .configuration import prefix
        import hashlib
        scope = prefix()
        if scope:
            # Legacy Telegram update IDs are positive. Keep those rows untouched.
            update_id = -1 - (int.from_bytes(hashlib.sha256(f"{scope}{update_id}".encode()).digest()[:8], "big") >> 1)
        self.init_schema()
        with self.connect() as conn:
            cur = conn.execute(
                "INSERT INTO processed_updates(update_id, processed_at) VALUES(?, ?) ON CONFLICT DO NOTHING",
                (int(update_id), now_iso()),
            )
            return cur.rowcount > 0

    def prune_processed_updates(self, *, limit=500):
        with self.connect() as conn:
            return conn.execute(
                "DELETE FROM processed_updates WHERE update_id IN (SELECT update_id FROM processed_updates "
                "WHERE processed_at < now() - interval '7 days' ORDER BY processed_at LIMIT ? FOR UPDATE SKIP LOCKED)",
                (limit,),
            ).rowcount

    def get_meta(self, key: str, default: str = "") -> str:
        self.init_schema()
        with self.connect() as conn:
            row = conn.execute("SELECT value FROM meta WHERE key = ?", (str(key),)).fetchone()
        return str(row["value"]) if row else default

    def set_meta(self, key: str, value: str) -> None:
        self.init_schema()
        with self.connect() as conn:
            conn.execute(
                "INSERT INTO meta(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value "
                "WHERE meta.value IS DISTINCT FROM excluded.value",
                (str(key), str(value)),
            )

    def contact_actor(self, telegram_user_id: str) -> str:
        """The Portal User a Telegram user acts as, or "" when unbound.

        Portal owns ``telegram_contacts`` in this schema and writes every
        binding; the bridge only reads it.
        """
        with self.connect() as conn:
            row = conn.execute(
                "SELECT portal_actor FROM telegram_contacts WHERE telegram_user_id = ?",
                (str(telegram_user_id),),
            ).fetchone()
        return str(row["portal_actor"]) if row else ""

    def create_callback_token(self, chat_id: str, payload: dict[str, Any], ttl_seconds: int = 86400) -> str:
        self.init_schema()
        now = utc_now()
        token = secrets.token_urlsafe(6)
        with self.connect() as conn:
            conn.execute(
                "INSERT INTO attachment_deliveries(token,chat_id,attachment_json,created_at,updated_at,expires_at,"
                "is_callback,telegram_user_id,portal_actor) VALUES(?,?,?,?,?,?,TRUE,'','')",
                (token, str(chat_id), document(redact_sensitive(payload)), now, now,
                 now + timedelta(seconds=max(60, int(ttl_seconds)))),
            )
        return token

    def get_callback_payload(self, chat_id: str, token: str) -> dict[str, Any] | None:
        self.init_schema()
        with self.connect() as conn:
            row = conn.execute(
                "SELECT attachment_json AS payload_json, expires_at FROM attachment_deliveries WHERE is_callback AND token = ? AND chat_id = ?",
                (str(token), str(chat_id)),
            ).fetchone()
        if not row or (row["expires_at"] and row["expires_at"] < utc_now()):
            return None
        payload = row["payload_json"]
        return payload if isinstance(payload, dict) else None

    def prune_expired_attachments(self, limit: int = 500) -> int:
        self.init_schema()
        with self.connect() as conn:
            return conn.execute(
                "WITH expired AS (SELECT token FROM attachment_deliveries WHERE expires_at <= now() "
                "ORDER BY expires_at, token LIMIT ? FOR UPDATE SKIP LOCKED) "
                "DELETE FROM attachment_deliveries a USING expired e WHERE a.token=e.token", (limit,),
            ).rowcount

    def create_attachment_delivery(self, *, chat_id: str, telegram_user_id: str, portal_actor: str,
                                   source_message_id: str, attachment: dict[str, Any], ttl_seconds: int = 86400) -> str:
        self.init_schema()
        now = utc_now()
        token = secrets.token_urlsafe(9)
        with self.connect() as conn:
            conn.execute(
                "INSERT INTO attachment_deliveries(token, chat_id, telegram_user_id, portal_actor, source_message_id, "
                "attachment_json, status, created_at, updated_at, expires_at) VALUES(?, ?, ?, ?, ?, ?, 'pending', ?, ?, ?)",
                (token, str(chat_id), str(telegram_user_id), str(portal_actor), str(source_message_id),
                 document(redact_sensitive(attachment)), now, now, now + timedelta(seconds=max(60, int(ttl_seconds)))),
            )
        return token

    def get_attachment_delivery(self, *, chat_id: str, telegram_user_id: str, portal_actor: str,
                                token: str) -> dict[str, Any] | None:
        self.init_schema()
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM attachment_deliveries WHERE NOT is_callback AND token = ? AND chat_id = ? AND telegram_user_id = ? AND portal_actor = ?",
                (str(token), str(chat_id), str(telegram_user_id), str(portal_actor)),
            ).fetchone()
        if not row:
            return None
        status = str(row["status"] or "pending")
        if row["expires_at"] < utc_now() and status != "sent":
            status = "expired"
        attachment = row["attachment_json"]
        return {"token": str(row["token"]), "source_message_id": str(row["source_message_id"]),
                "attachment": attachment if isinstance(attachment, dict) else {}, "status": status,
                "last_error": str(row["last_error"] or "")}

    def mark_attachment_sent(self, token: str, telegram_message_id: str = "") -> None:
        self.init_schema()
        with self.connect() as conn:
            conn.execute(
                "UPDATE attachment_deliveries SET status = 'sent', telegram_message_id = ?, last_error = '', updated_at = ? WHERE NOT is_callback AND token = ?",
                (str(telegram_message_id), now_iso(), str(token)),
            )

    def mark_attachment_sending(self, token: str) -> bool:
        self.init_schema()
        stale_before = utc_now() - timedelta(minutes=30)
        with self.connect() as conn:
            cursor = conn.execute(
                "UPDATE attachment_deliveries SET status = 'sending', last_error = '', updated_at = ? "
                "WHERE NOT is_callback AND token = ? AND (status IN ('pending', 'failed') OR (status = 'sending' AND updated_at < ?))",
                (now_iso(), str(token), stale_before),
            )
        return cursor.rowcount == 1

    def mark_attachment_failed(self, token: str, error: str) -> None:
        self.init_schema()
        with self.connect() as conn:
            conn.execute(
                "UPDATE attachment_deliveries SET status = 'failed', last_error = ?, updated_at = ? WHERE NOT is_callback AND token = ? AND status != 'sent'",
                (str(error)[:1000], now_iso(), str(token)),
            )

    def counts(self) -> dict[str, int]:
        self.init_schema()
        tables = ("chat_state", "inputs", "message_links", "question_sessions",
                  "attachment_deliveries", "processed_updates")
        with self.connect() as conn:
            return {table: int(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]) for table in tables}


def redact_sensitive(value: Any) -> Any:
    if isinstance(value, str):
        return TELEGRAM_BOT_TOKEN_RE.sub("[telegram-bot-token-redacted]", value)
    if isinstance(value, dict):
        return {str(key): "[redacted]" if str(key).lower() in {
            "bot_token", "context_token", "qrcode", "verify_code", "typing_ticket", "aes_key", "aeskey"
        } else redact_sensitive(item) for key, item in value.items()}
    if isinstance(value, list):
        return [redact_sensitive(item) for item in value]
    return value
