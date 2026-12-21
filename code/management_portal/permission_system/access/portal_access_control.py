from __future__ import annotations

from management_common.state import deletions

from management_common.clock import utc_now_offset_seconds as _now_iso
from . import access_audit_store
from .identity_store import IdentityState, account_record, database as identity_database, revoke_user_tokens, session_account

import copy
import hashlib
import hmac
import os
import re
from contextlib import contextmanager
from typing import Any, Callable, Iterable, Iterator, Mapping


from management_common.principal.principal_core import is_user_or_resident, validate_user_id
from management_common.text_values import stripped_text
from management_portal.permission_system.account_categories import CATEGORIES as USER_CATEGORIES, DEFAULT as USER_CATEGORY_DEFAULT


ACCESS_SCHEMA = "tfi.portal-access"
USER_STATUSES = frozenset({"active", "disabled"})
USERNAME_RE = re.compile(r"[A-Za-z0-9_.@+-]{1,80}")
EMAIL_RE = re.compile(r"[^\s@]{1,64}@[^\s@]{1,189}")
PORTAL_SERVICE_ACTORS = frozenset({"portal"})


def is_active_user_or_resident(actor: object) -> bool:
    """A Resident, or a User whose account is not disabled or deleted.

    Callers ask it before the permission system decides the rest
    (decision_b820faf42218). A Portal service identity never passes.
    """
    identity = str(actor or "").strip()
    return bool(identity) and get_portal_access_store().is_active(identity) and is_user_or_resident(identity)


def _normalize_user(username: str, value: object) -> dict[str, Any]:
    if value is None:
        raw: Mapping[str, Any] = {}
        new_user = True
    elif isinstance(value, Mapping):
        raw = value
        new_user = False
    else:
        raise ValueError("Portal user does not match current contract")
    allowed_fields = {
        "username", "display_name", "email", "status", "session_version", "created_at",
        "updated_at", "updated_by", "category",
    }
    if not new_user and (set(raw) - allowed_fields or not allowed_fields <= set(raw)):
        raise ValueError("Portal user does not match current contract")
    status = stripped_text(raw.get("status") or "active").casefold()
    if status not in USER_STATUSES:
        raise ValueError("Portal user status is invalid")
    # Portal 管理员, 一般用户 or 实习用户 (decision_600ae27b0538 §2); the permission scheme places Users by it.
    category = stripped_text(raw.get("category")) or USER_CATEGORY_DEFAULT
    if category not in USER_CATEGORIES:
        raise ValueError("Portal user category is invalid")
    try:
        session_version = max(0, int(raw.get("session_version") or 0))
    except (TypeError, ValueError):
        raise ValueError("Portal user session_version is invalid") from None
    return {
        "username": username,
        "display_name": stripped_text(raw.get("display_name")) or username,
        "email": stripped_text(raw.get("email")),
        "status": status,
        "session_version": session_version,
        "created_at": stripped_text(raw.get("created_at")),
        "updated_at": stripped_text(raw.get("updated_at")),
        "updated_by": stripped_text(raw.get("updated_by")),
        "category": category,
    }


class AccessVersionConflict(RuntimeError):
    """The account records changed after the caller read the revision it passed back."""

    def __init__(self, expected: object, current: object) -> None:
        super().__init__("账号记录的版本已经变化")
        self.expected_version = expected
        self.current_version = current


class PortalAccessStore:
    """Shared User identity, active-account state and session invalidation."""

    def __init__(self) -> None:
        self.state = IdentityState("access")
        self._cached: tuple[tuple[object, int], dict[str, Any]] | None = None





    def _transaction(self):
        return self.state.transaction()

    @contextmanager
    def _writing(self) -> Iterator[Any]:
        """The account transaction for writes that other records commit with; a rollback drops the cache ``_write`` filled."""
        try:
            with self._transaction() as connection:
                yield connection
        except BaseException:
            self._cached = None
            raise

    def _revision(self) -> int:
        return self.state.revision()

    def require_revision(self, expected: object) -> None:
        """Raise ``AccessVersionConflict`` unless the account revision is ``expected``.

        Call it inside the account transaction that makes the write: the
        identity lock is then held, so no other account write can come
        between this comparison and the caller's own.
        """
        if expected is None:
            return
        with self._transaction():
            current = self._revision()
        if str(current) != str(expected):
            raise AccessVersionConflict(expected, current)

    def _normalize(self, raw: object) -> dict[str, Any]:
        if (
            not isinstance(raw, Mapping)
            or set(raw) - {"schema", "users", "updated_at"}
            or "updated_at" not in raw
        ):
            raise ValueError("Portal access store does not match current contract")
        payload = raw
        users = payload.get("users")
        normalized_users: dict[str, dict[str, Any]] = {}
        if not isinstance(users, Mapping):
            raise ValueError("Portal access users must be an object")
        for raw_username, value in users.items():
            username = stripped_text(raw_username)
            if not USERNAME_RE.fullmatch(username):
                raise ValueError("Portal access username is invalid")
            normalized_users[username] = _normalize_user(username, value)
        return {
            "schema": ACCESS_SCHEMA,
            "users": normalized_users,
            "updated_at": stripped_text(payload.get("updated_at")),
        }

    def _read_uncached(self) -> dict[str, Any]:
        return self._normalize(self.state.read({"schema": ACCESS_SCHEMA, "users": {}, "updated_at": ""}))

    def _current(self) -> dict[str, Any]:
        """The cached state; shared, so callers copy what they hand out."""
        if self.state.in_transaction():
            return self._read_uncached()
        # Independent account stores can have the same numeric revision.
        signature = identity_database(), self._revision()
        cached = self._cached
        if cached is not None and signature == cached[0]:
            return cached[1]
        payload = self._read_uncached()
        self._cached = (signature, payload)
        return payload

    def snapshot(self, *, read_only: bool = False) -> dict[str, Any]:
        if read_only:
            return self._normalize(self.state.readonly({"schema": ACCESS_SCHEMA, "users": {}, "updated_at": ""}))
        return copy.deepcopy(self._current())

    def user(self, username: object, *, read_only: bool = False) -> dict[str, Any]:
        name = stripped_text(username)
        if read_only or self.state.in_transaction():
            data = self._normalize(account_record(name, read_only=read_only))
        else:
            data = self._current()
        return self._user_record(data["users"], name)

    @staticmethod
    def _user_record(users: Mapping[str, dict[str, Any]], username: str) -> dict[str, Any]:
        configured = users.get(username)
        user = copy.deepcopy(configured) if configured is not None else _normalize_user(username, None)
        user["configured"] = configured is not None
        return user

    def _account(self, actor: str) -> Mapping[str, Any]:
        """The account fields a session check reads, shared and read-only (``user`` copies them)."""
        return self._current()["users"].get(actor) or _normalize_user(actor, None)

    def is_configured(self, username: object) -> bool:
        return stripped_text(username) in self._current()["users"]

    @staticmethod
    def is_service_actor(username: object) -> bool:
        """Return whether the identity is an internal Portal service principal."""

        return stripped_text(username).casefold() in PORTAL_SERVICE_ACTORS

    def is_active(self, username: object) -> bool:
        actor = stripped_text(username)
        if not actor:
            return False
        account = self._current()["users"].get(actor)
        if account is not None:
            return account["status"] == "active"
        if actor.startswith("resident_"):
            return True
        return not self.is_deleted(actor)

    def is_deleted(self, username: str) -> bool:
        with self.state.connection() as connection:
            return deletions.get(connection, "user", username) is not None


    def session_version(self, username: object) -> int:
        return int(self._account(stripped_text(username)).get("session_version") or 0)

    def active_session_version(self, actor: str) -> int | None:
        """Check eligibility and revocation together, including password-only accounts."""
        if not actor or not USERNAME_RE.fullmatch(actor):
            return None
        status, version, has_password = session_account(actor)
        if status is not None:
            return int(version) if status == "active" and version >= 0 else None
        # Deletions have a separate lifecycle. Always check them live.
        if has_password and (actor.startswith("resident_") or not self.is_deleted(actor)):
            return 0
        return None








    def project_catalog(self) -> list[dict[str, str]]:
        from management_portal.permission_system.runtime_ports import resource_facts

        catalog: list[dict[str, str]] = []
        for item in resource_facts().projects():
            if not isinstance(item, Mapping):
                continue
            project_id = stripped_text(item.get("id"))
            if not project_id:
                continue
            catalog.append({"id": project_id})
        return catalog

    def project_ids(self) -> list[str]:
        return [project["id"] for project in self.project_catalog()]

    def list_users(self, credential_usernames: Iterable[object] = ()) -> list[dict[str, Any]]:
        configured = self._current()["users"]
        names = {
            stripped_text(value)
            for value in credential_usernames
            if stripped_text(value)
        } | set(configured)
        if names:
            with self.state.connection() as connection:
                rows = connection.execute(
                    f"SELECT resource_id FROM {deletions.table()} WHERE kind='user' AND resource_id=ANY(%s)",
                    (list(names),),
                )
                names.difference_update(row["resource_id"] for row in rows)
        return [self._user_record(configured, username) for username in sorted(names, key=str.casefold)]

    def _write(self, payload: Mapping[str, Any]) -> None:
        normalized = self._normalize(payload)
        normalized["updated_at"] = _now_iso()
        self.state.replace(normalized)
        self._cached = None

    def upsert_user(
        self,
        username: str,
        *,
        actor: str,
        display_name: object | None = None,
        email: object | None = None,
        status: object | None = None,
        revoke_sessions: bool = False,
        revoke_personal_tokens: bool = True,
        require_new: bool = False,
        expected_revision: object | None = None,
    ) -> dict[str, Any]:
        clean_username = validate_user_id(username)
        with self._writing() as connection:
            self.require_revision(expected_revision)
            payload = self._read_uncached()
            if ((require_new and clean_username in payload["users"])
                    or (clean_username not in payload["users"] and deletions.get(connection, "user", clean_username))):
                raise FileExistsError("username already exists or has been deleted")
            current = _normalize_user(
                clean_username,
                payload["users"].get(clean_username),
            )
            now = _now_iso()
            if display_name is not None:
                current["display_name"] = stripped_text(display_name) or clean_username
            if email is not None:
                normalized_email = stripped_text(email)
                if normalized_email and (
                    len(normalized_email) > 254
                    or not EMAIL_RE.fullmatch(normalized_email)
                ):
                    raise ValueError("email address is invalid")
                if normalized_email:
                    duplicate = next((
                        other_username
                        for other_username, other in payload["users"].items()
                        if other_username != clean_username
                        and stripped_text(other.get("email")).casefold() == normalized_email.casefold()
                    ), "")
                    if duplicate:
                        raise ValueError("email address is already assigned to another user")
                current["email"] = normalized_email
            if status is not None:
                normalized_status = stripped_text(status).casefold()
                if normalized_status not in {"active", "disabled"}:
                    raise ValueError("status must be active or disabled")
                current["status"] = normalized_status
            if revoke_sessions:
                current["session_version"] += 1
            if (revoke_sessions and revoke_personal_tokens) or current["status"] == "disabled":
                revoke_user_tokens(clean_username)
            current["created_at"] = current["created_at"] or now
            current["updated_at"] = now
            current["updated_by"] = stripped_text(actor)
            payload["users"][clean_username] = current
            self._write(payload)
        self.audit(
            actor,
            "user_access_updated",
            target=clean_username,
            details={
                "status": current["status"],
                "email_configured": bool(current["email"]),
                "sessions_revoked": bool(revoke_sessions),
            },
        )
        return self.user(clean_username)

    def set_category(self, username: str, category: str, *, actor: str,
                     before_commit: Callable[[Any], None] | None = None) -> bool:
        """Write a User's category into the account record; returns whether it changed.

        ``before_commit`` gets the open transaction, for records that commit
        with the account (the User's place in the permission trees).
        """
        clean_username = stripped_text(username)
        if category not in USER_CATEGORIES:
            raise ValueError("Portal user category is invalid")
        with self._writing() as connection:
            payload = self._read_uncached()
            current = payload["users"].get(clean_username)
            if current is None:
                raise KeyError(clean_username)
            if current["category"] == category:
                return False
            current.update({"category": category, "updated_at": _now_iso(), "updated_by": stripped_text(actor)})
            self._write(payload)
            if before_commit is not None:
                before_commit(connection)
        return True

    def delete_user(self, username: str, *, actor: str) -> dict[str, Any]:
        """Record the deletion and reserve the username against reuse.

        The User leaves the permission trees in the same transaction (decision_b820faf42218 §5.7).
        """
        from management_portal import permission_system

        clean_username = stripped_text(username)
        if not USERNAME_RE.fullmatch(clean_username):
            raise ValueError("invalid username")
        # Build the process-wide cleanup store before the transaction opens: its
        # first construction creates the directory schema on its own connection,
        # which would wait forever on this transaction's uncommitted CREATE SCHEMA.
        from management_common.directory.cleanup_store import get_directory_cleanup_store
        get_directory_cleanup_store()
        with self._writing() as connection:
            payload = self._read_uncached()
            current = payload["users"].pop(clean_username, None)
            if current is None:
                raise KeyError(clean_username)
            from management_portal.hatg.kernel import current_instruction_id
            cause = current_instruction_id() or f"delete-user:{clean_username}"
            deletions.record(connection, "user", clean_username, title=current["display_name"],
                             deleted_by=actor, cause=cause)
            revoke_user_tokens(clean_username)
            # Revoke all sign-in material in the transaction removing the user.
            for table in ("passwords", "two_factor_users", "passkey_users", "password_reset_tokens",
                          "user_access_tokens", "user_invitations"):
                connection.execute(f"DELETE FROM {table} WHERE username=%s", (clean_username,))
            self._write(payload)
            deletions.enqueue_cleanup(connection, "Web", cause, objects=[{"kind":"user","resource_id":clean_username}],
                                      actor=actor, subject=clean_username)
            permission_system.sync_user(clean_username, deleted=True, connection=connection)
            from management_common.directory.retention import RetentionStore
            from management_portal.permission_system.runtime_ports import resource_facts
            retention = RetentionStore()
            retention.queue.lock(connection)
            retention.release_owner(clean_username, connection=connection,
                                    preserved_paths=resource_facts().registered_paths(connection=connection))
        return {"username": clean_username, "deleted": True}

    def audit(
        self,
        actor: object,
        action: object,
        *,
        target: object = "",
        details: Mapping[str, Any] | None = None,
    ) -> None:
        if action in {"test_browser_session_provisioned", "user_identity_deleted", "user_deleted"}:
            return
        event = {
            "at": _now_iso(),
            "actor": stripped_text(actor),
            "action": stripped_text(action),
            "target": stripped_text(target),
            "details": dict(details or {}),
        }
        with access_audit_store.database().transaction() as connection:
            access_audit_store.append(connection, event)

    def recent_audit(self, limit: int = 50) -> list[dict[str, Any]]:
        return access_audit_store.recent(max(1, min(int(limit or 50), 200)))


def list_users() -> list[dict]:
    users = get_portal_access_store().list_users(PortalCredentialStore().usernames())
    return [{"id": user["username"], "name": user["display_name"], "type": "human",
             **({"login_enabled": False} if user["status"] == "disabled" else {})}
            for user in users]


class PortalCredentialStore:
    """Atomic access to the existing Portal password authority."""

    MAX_PASSWORD_LENGTH = 256

    def __init__(self) -> None:
        self.state = IdentityState("credentials")



    def usernames(self) -> list[str]:
        with self.state.connection() as connection:
            return [row['username'] for row in connection.execute(
                'SELECT username FROM passwords ORDER BY username'
            ).fetchall()]

    def load(self) -> dict[str, str]:
        payload = self.state.read({})
        if not isinstance(payload, Mapping):
            raise RuntimeError("Portal credentials are unreadable")
        return {stripped_text(username): stripped_text(value) for username, value in payload.items() if stripped_text(username) and stripped_text(value)}

    @staticmethod
    def validate_password(password: str) -> None:
        value = str(password or "")
        if not value:
            raise ValueError("password is required")
        if len(value) > PortalCredentialStore.MAX_PASSWORD_LENGTH:
            raise ValueError("password must contain no more than 256 characters")
        character_classes = sum((
            any(char.islower() for char in value),
            any(char.isupper() for char in value),
            any(char.isdigit() for char in value),
            any(not char.isalnum() for char in value),
        ))
        if character_classes < 3:
            raise ValueError(
                "password must include at least three of: uppercase letters, "
                "lowercase letters, numbers, and symbols"
            )

    @classmethod
    def hash_password(cls, password: str) -> str:
        cls.validate_password(password)
        salt = os.urandom(16)
        key = hashlib.pbkdf2_hmac(
            "sha256", str(password).encode("utf-8"), salt, 260_000
        )
        return f"pbkdf2:sha256:{salt.hex()}:{key.hex()}"

    @staticmethod
    def verify_password(stored: str, provided: str) -> bool:
        # Unknown users perform the same PBKDF2 work as registered users.
        fallback = 'pbkdf2:sha256:' + '00' * 16 + ':' + '00' * 32
        valid = bool(stored)
        try:
            scheme, algorithm, salt_hex, key_hex = (stored or fallback).split(':')
            salt, expected = bytes.fromhex(salt_hex), bytes.fromhex(key_hex)
            if scheme != 'pbkdf2' or algorithm != 'sha256' or len(salt) != 16 or len(expected) != 32:
                raise ValueError('invalid password digest')
        except (ValueError, AttributeError):
            valid, salt, expected = False, bytes(16), bytes(32)
        actual = hashlib.pbkdf2_hmac('sha256', str(provided).encode('utf-8'), salt, 260_000)
        return hmac.compare_digest(actual, expected) and valid

    def verify(self, username: str, password: str) -> bool:
        return self.verify_password(self.load().get(username, ""), password)

    def set_password(self, username: str, password: str) -> None:
        clean_username = validate_user_id(username)
        with self.state.transaction():
            users = self.load()
            users[clean_username] = self.hash_password(password)
            self.state.replace(users)

    def delete_user(self, username: str) -> bool:
        clean_username = stripped_text(username)
        if not USERNAME_RE.fullmatch(clean_username):
            raise ValueError("invalid username")
        with self.state.transaction():
            users = self.load()
            removed = users.pop(clean_username, None) is not None
            if removed:
                self.state.replace(users)
            return removed


_ACCESS_STORE = PortalAccessStore()


def get_portal_access_store() -> PortalAccessStore:
    return _ACCESS_STORE
