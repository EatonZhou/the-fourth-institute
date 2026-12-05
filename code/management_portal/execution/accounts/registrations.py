"""Versioned execution identities, owned by ExecutionService.

Scheduler settings and login observations have their own owners. Registration
contains only identity, initial capacity and non-secret Provider configuration.
"""
from __future__ import annotations

import re

from psycopg.types.json import Jsonb

from management_common.clock import utc_now_iso_micros as now
from management_common.account_concurrency import (
    DEFAULT_ACCOUNT_CONCURRENCY,
    MAX_ACCOUNT_CONCURRENCY,
    MIN_ACCOUNT_CONCURRENCY,
)
from management_portal.hatg.contracts import InstructionError, invalid, not_found


IDENTIFIER = re.compile(r"^[a-z][a-z0-9_-]{0,127}$")
from .registration_store import (
    DDL as DDL, _database as _database, _decode, database, disabled_account_ids as disabled_account_ids,
    registration, registrations as registrations,
)


def config_fields(provider, kind):
    """The config keys a registration of this Provider and kind accepts."""
    if kind == "api_profile":
        return {"api_id"}
    from ..providers.declarations import DECLARATIONS
    definition = DECLARATIONS.get(provider)
    fields = set(definition.account_config_fields) if definition else set()
    return fields | ({"account_dir"} if kind == "subscription_login" else set())


def default_route(rows):
    """A sole route is a catalog convenience, never an account-selection policy."""
    enabled = [row for row in rows if row["enabled"]]
    return enabled[0]["route_id"] if len(enabled) == 1 else ""


def _validate(data):
    from ..providers.declarations import PROVIDER_KINDS
    if not IDENTIFIER.fullmatch(str(data.get("account_id") or "")):
        raise invalid("account_id 只允许小写字母、数字、下划线和短横线")
    provider, kind = data.get("provider"), data.get("kind")
    if provider not in PROVIDER_KINDS or kind not in PROVIDER_KINDS[provider]:
        raise invalid("Provider 不支持这个账号种类")
    route = data.get("route_id", "")
    if not isinstance(route, str) or (route and not IDENTIFIER.fullmatch(route)):
        raise invalid("route_id 格式无效")
    config = data.get("config", {})
    allowed = config_fields(provider, kind)
    if not isinstance(config, dict) or set(config) - allowed:
        raise invalid("config 含不支持的 Provider 字段")
    if kind == "api_profile" and not IDENTIFIER.fullmatch(str(config.get("api_id") or "")):
        raise invalid("api_profile 必须指定 config.api_id")
    if kind == "subscription_login" and "account_dir" not in config:
        raise invalid("订阅账号必须指定 config.account_dir")
    if "account_dir" in config:
        from management_common.provider.account_paths import canonical_directory
        try:
            canonical_directory(config["account_dir"])
        except ValueError as exc:
            raise invalid(str(exc)) from None
    if "models" in config and (not isinstance(config["models"], list) or any(not isinstance(v, (str, dict)) for v in config["models"])):
        raise invalid("models 必须是模型数组")
    if type(data.get("enabled", True)) is not bool:
        raise invalid("enabled 必须是 boolean")


def _validate_concurrency(limit):
    if type(limit) is not int or not MIN_ACCOUNT_CONCURRENCY <= limit <= MAX_ACCOUNT_CONCURRENCY:
        raise invalid(f"max_concurrency 必须在 {MIN_ACCOUNT_CONCURRENCY}–{MAX_ACCOUNT_CONCURRENCY} 之间")


def new_registration(data):
    """Resolve and validate settings for a new account."""
    data = dict(data)
    data.setdefault("max_concurrency", DEFAULT_ACCOUNT_CONCURRENCY)
    _validate_concurrency(data["max_concurrency"])
    config = data.get('config', {})
    if data.get('kind') == 'subscription_login' and isinstance(config, dict) and config.get('account_dir') in (None, ''):
        from management_common.provider.account_paths import default_account_directory
        try:
            directory = default_account_directory(data.get('provider'), data.get('account_id'))
        except ValueError as exc:
            raise invalid(str(exc)) from None
        data['config'] = {**config, 'account_dir': directory}
    return data


def create_registration(data, actor, *, require_existing=False):
    if require_existing:
        # Validate before defaults and again at the actual filesystem boundary.
        from management_common.provider.account_paths import canonical_directory
        config = data.get("config")
        value = config.get("account_dir") if isinstance(config, dict) else None
        try:
            if data.get("kind") != "subscription_login" or not canonical_directory(value).is_dir():
                raise ValueError("Existing subscription directory is required")
        except (OSError, ValueError):
            raise invalid("复用登录必须指定现有的主机规范绝对目录") from None
    data = new_registration(data)
    if not data.get("route_id") and data.get("provider") != "provider_api" and not (
            data.get("provider") == "kimi" and data.get("kind") == "service"):
        data["route_id"] = str(data.get("account_id") or "").removeprefix("codex_") if data.get("provider") == "codex" else data.get("account_id", "")
    _validate(data)
    from ..providers.declarations import DECLARATIONS
    definition = DECLARATIONS.get(data["provider"])
    if data["kind"] == "subscription_login" and definition and not definition.supports_platform():
        raise invalid(definition.subscription_platform_error)
    created = None
    try:
        with database().transaction("registrations") as c:
            if c.execute("SELECT 1 FROM registrations WHERE account_id=%s", (data["account_id"],)).fetchone():
                return None
            _check_relationships(c, data)
            from management_common.provider.account_paths import prepare_registration_directory
            try:
                created = (prepare_registration_directory(data, require_existing=True) if require_existing
                           else prepare_registration_directory(data))
            except (OSError, ValueError) as exc:
                raise invalid(str(exc)) from None
            _check_relationships(c, data)
            return _decode(c.execute("""INSERT INTO registrations
                (account_id,provider,kind,route_id,config,max_concurrency,enabled,version,created_at,created_by,updated_at,updated_by)
                VALUES (%s,%s,%s,%s,%s,%s,%s,1,%s,%s,%s,%s)
                ON CONFLICT(account_id) DO NOTHING RETURNING *""",
                (data["account_id"], data["provider"], data["kind"], data.get("route_id", ""),
                 Jsonb(data.get("config", {})), data["max_concurrency"], data.get("enabled", True),
                 now(), actor, now(), actor)).fetchone())
    except BaseException:
        if created is not None:
            try:
                created.rmdir()  # Only our still-empty directory; never Provider files.
            except OSError:
                pass
        raise


def update_registration(account_id, changes, expected_version, actor):
    if set(changes) - {"config", "route_id", "enabled", "max_concurrency"}:
        raise invalid("账号身份与 Provider 不能修改")
    with database().transaction("registrations") as c:
        row = _decode(c.execute("SELECT * FROM registrations WHERE account_id=%s FOR UPDATE", (account_id,)).fetchone())
        if row is None:
            raise not_found("执行账号不存在")
        _check_version(account_id, row["version"], expected_version, "账号登记版本已改变")
        if "max_concurrency" in changes:
            _validate_concurrency(changes["max_concurrency"])
        row.update(changes)
        _validate(row)
        if row["kind"] == "subscription_login":
            if not row["config"].get("account_dir"):
                raise invalid("订阅登记必须保留 config.account_dir")
            from management_common.provider.account_paths import registered_home, prepare_registration_directory
            if not registered_home(row).is_dir():
                raise invalid("账号目录不存在")
            try:
                prepare_registration_directory(row)
            except (OSError, ValueError) as exc:
                raise invalid(str(exc)) from None
        _check_relationships(c, row)
        return _decode(c.execute("""UPDATE registrations SET config=%s,route_id=%s,enabled=%s,
            max_concurrency=%s,version=version+1,updated_at=%s,updated_by=%s WHERE account_id=%s RETURNING *""",
            (Jsonb(row["config"]), row["route_id"], row["enabled"], row["max_concurrency"], now(), actor, account_id)).fetchone())


def _check_relationships(c, row):
    directory = row.get("config", {}).get("account_dir")
    if directory and c.execute("SELECT 1 FROM registrations WHERE config->>'account_dir'=%s AND account_id<>%s",
                               (directory, row["account_id"])).fetchone():
        raise InstructionError("instruction.conflict", "账号目录已在本实例登记")
    if row["provider"] != "provider_api" and c.execute("SELECT 1 FROM registrations WHERE provider=%s AND route_id=%s AND account_id<>%s",
                                                       (row["provider"], row.get("route_id", ""), row["account_id"])).fetchone():
        raise InstructionError("instruction.conflict", "Provider 路线已被其他账号登记")


def delete_registration(account_id):
    """Remove the execution identity; account directories belong to the host."""
    with database().transaction("registrations") as c:
        return bool(c.execute("DELETE FROM registrations WHERE account_id=%s", (account_id,)).rowcount)


def _check_version(object_id, current, expected, message):
    """Compare the caller's envelope version when given; a missing one updates the current state."""
    if expected is not None and current != expected:
        raise InstructionError("instruction.version_conflict", message, details={
            "object_id": object_id, "expected_version": expected, "current_version": current})
