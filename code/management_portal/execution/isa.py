"""ExecutionService instruction handlers and its kernel (decision_4527448ad07f).

ExecutionService owns model-interface registration and calls, execution
accounts, their scheduler settings and token usage.
"""
from __future__ import annotations
from management_common.clock import utc_now

from .accounts.busy import account_busy_counts
from .providers.declarations import DECLARATIONS, account_runtime

import copy
import hashlib
import json
import math
import re
from contextlib import contextmanager, nullcontext
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from management_common.database.time import epoch_seconds, instant
from management_portal.execution.providers import model_api_store; from management_portal.execution.usage import usage_read_model
from management_portal.hatg.contracts import InstructionError, invalid, not_found
from management_portal.hatg.kernel import InstructionKernel, Invocation, OwnerBinding
from management_portal.hatg.maintenance import recover_projections


MAX_USAGE_WINDOW_DAYS = 60
# Registry fields and their instruction names.
MODEL_API_FIELDS = {
    "base_url": "base_url",
    "default_model": "default_model",
    "secret_file": "api_key_file",
    "timeout_seconds": "timeout_s",
    "retries": "max_retries",
    "headers": "default_headers",
    "enabled": "enabled",
    "label": "label",
    "provider": "provider",
    "kind": "kind",
    "models": "models",
    "default_parameters": "default_parameters",
    "routes": "routes",
    "protocols": "protocols",
}
_SERVER: Any = None


def attach_server(server: Any) -> None:
    """The ExecutionService process hands its live scheduler to the handlers."""

    global _SERVER
    _SERVER = server
    attach_catalog_reader(server.quota_monitor.observed_catalog if server is not None else None)


def _client():
    from .service_client import get_execution_service

    return get_execution_service()


# -- model interfaces --------------------------------------------------------------


def _registry():
    from management_portal.execution.providers.ai_provider_registry import AIProviderRegistry

    return AIProviderRegistry()


def _public_api(item: dict[str, Any], version: int, *, routes=None) -> dict[str, Any]:
    result: dict[str, Any] = {"api_id": str(item.get("id") or "")}
    for public, stored in MODEL_API_FIELDS.items():
        if stored in item:
            result[public] = copy.deepcopy(item[stored])
    result.setdefault("enabled", True)
    result["version"] = version
    from management_portal.execution.providers.ai_provider_registry import DECLARED_PROTOCOL_OPTIONS, AIProviderRegistry
    offered = AIProviderRegistry.harness_protocols(item)
    result["harness_protocols"] = [name for name in DECLARED_PROTOCOL_OPTIONS if name in offered]
    result["compatible_harness_protocols"] = AIProviderRegistry.compatible_harness_protocols(item)
    result["harness_parameter_contracts"] = AIProviderRegistry.harness_parameter_contracts(item)
    if routes is None:
        routes = model_api_store.route_bindings(result["api_id"])
    if routes:
        result["routes"] = routes
    return result


def _stored_fields(values: dict[str, Any]) -> dict[str, Any]:
    unknown = sorted(set(values) - set(MODEL_API_FIELDS))
    if unknown:
        raise invalid("模型接口不接受字段：" + "、".join(unknown))
    stored = {MODEL_API_FIELDS[name]: copy.deepcopy(value) for name, value in values.items()}
    headers = stored.get("default_headers")
    if headers is not None and (
        not isinstance(headers, dict) or any("authorization" in str(key).lower() for key in headers)
    ):
        raise invalid("headers 只能放不含密钥的附加请求头")
    secret = stored.get("api_key_file")
    if secret is not None and not Path(str(secret)).is_absolute():
        raise invalid("secret_file 必须是绝对路径")
    if "models" in stored:
        _validate_models(stored["models"])
    if stored.get("protocols") is not None:
        _validate_protocols(stored["protocols"])
    return stored


def _validate_protocols(protocols: Any) -> None:
    from management_portal.execution.providers.ai_provider_registry import ANTHROPIC_AUTH, DECLARED_PROTOCOL_OPTIONS
    if not isinstance(protocols, dict) or set(protocols) - set(DECLARED_PROTOCOL_OPTIONS):
        raise invalid("protocols 只能声明 " + "、".join(DECLARED_PROTOCOL_OPTIONS))
    for name, options in protocols.items():
        if not isinstance(options, dict) or set(options) - DECLARED_PROTOCOL_OPTIONS[name]:
            raise invalid(f"protocols.{name} 只接受：" + ("、".join(sorted(DECLARED_PROTOCOL_OPTIONS[name])) or "空对象"))
    chat = protocols.get('openai_chat') or {}
    if 'supports_prompt_cache_key' in chat and type(chat['supports_prompt_cache_key']) is not bool:
        raise invalid('protocols.openai_chat.supports_prompt_cache_key 必须是布尔值')
    anthropic = protocols.get("anthropic_messages") or {}
    url = anthropic.get("base_url")
    if url is not None and not (isinstance(url, str) and re.fullmatch(r"https?://\S+", url.strip())):
        raise invalid("protocols.anthropic_messages.base_url 必须是 http(s) 地址")
    if anthropic.get("auth", "bearer") not in ANTHROPIC_AUTH:
        raise invalid("protocols.anthropic_messages.auth 只能是 " + "、".join(ANTHROPIC_AUTH))
    if "google_genai" in protocols:
        url = protocols["google_genai"].get("base_url")
        if not isinstance(url, str) or not re.fullmatch(r"https?://\S+", url.strip()):
            raise invalid("protocols.google_genai.base_url 必须明确填写 http(s) SDK 根地址（不含 v1beta）")


def _check_api_kind(entry: dict[str, Any]) -> None:
    from .providers.model_api.api_protocols import PROTOCOLS
    from management_portal.execution.providers.model_api_wire import KINDS
    if entry.get("kind") not in PROTOCOLS:
        raise invalid("不支持的模型接口协议")
    if entry.get("protocols") and entry.get("kind") not in KINDS:
        raise invalid("该模型接口不能声明附加模型协议")


def _api_users(api_id: str) -> list[dict[str, Any]]:
    from .accounts.registrations import registrations
    return [row for row in registrations() if row["config"].get("api_id") == api_id]


def _required_protocol(provider: str) -> tuple[str, str]:
    from .providers.catalog import AGENT_PROVIDERS
    definition = AGENT_PROVIDERS.get(provider)
    return (definition.api_protocol, definition.label) if definition else ("", provider)


def _check_api_protocol(provider: str, api_id: str) -> None:
    """An api_profile account's Model API must speak the protocol its harness uses."""
    protocol, label = _required_protocol(provider)
    entry = next((item for item, _version in model_api_store.apis() if item["id"] == api_id), None)
    from .providers.catalog import AGENT_PROVIDERS
    if protocol and entry is not None and not AGENT_PROVIDERS[provider].supports_api(entry):
        raise invalid(f"模型 API {api_id} 无法提供 {label} 需要的 {protocol} 协议")


def _check_api_users_keep_protocols(api_id: str, entry: dict[str, Any]) -> None:
    from .providers.catalog import AGENT_PROVIDERS
    stranded = [row["account_id"] for row in _api_users(api_id)
                if row["provider"] in AGENT_PROVIDERS and not AGENT_PROVIDERS[row["provider"]].supports_api(entry)]
    if stranded:
        raise InstructionError("instruction.conflict", "执行账号仍需要该模型 API 的协议：" + "、".join(stranded),
                               details={"reason": "account.api_in_use", "account_ids": stranded})


def _validate_models(models: Any) -> None:
    from .providers.ai_provider_registry import HARNESS_PROTOCOLS

    # Only the shape that readers index by is checked; other per-model
    # metadata (aliases, support_efforts, supported_parameters…) passes through.
    if not isinstance(models, list) or not all(
        isinstance(model, dict) and isinstance(model.get("id"), str)
        and model["id"] and model["id"] == model["id"].strip() for model in models
    ):
        raise invalid("models 必须是数组，每项是含 id 的对象；id 非空且不含首尾空白")
    ids = [model["id"] for model in models]
    if len(set(ids)) != len(ids):
        raise invalid("models 中的模型 id 不能重复")
    for model in models:
        overrides = model.get("reasoning_efforts_by_protocol", {})
        if not isinstance(overrides, dict) or set(overrides).difference(HARNESS_PROTOCOLS):
            raise invalid(f"模型 {model['id']} 的 reasoning_efforts_by_protocol 必须按上游协议声明")
        for efforts in (model.get("reasoning_efforts", []), *overrides.values()):
            if not isinstance(efforts, list) or not all(isinstance(value, str) and value.strip() for value in efforts):
                raise invalid(f"模型 {model['id']} 的 reasoning_efforts 必须是字符串数组")


def _host_registration_allowed(actor: str) -> bool:
    """Whether ``actor`` may point a registration at something of the host: an existing directory or service identity."""
    from management_portal import permission_system
    return permission_system.allows(actor, "BrowseProviderAccountDirectories", {})


def _loopback(url: Any) -> bool:
    from urllib.parse import urlsplit
    host = (urlsplit(str(url or "").strip()).hostname or "").lower()
    return host in {"localhost", "0.0.0.0", "::", "::1"} or host.endswith(".localhost") or host.startswith("127.")


def _require_host_fields_allowed(actor: str, values: dict[str, Any], current: dict[str, Any] | None = None) -> None:
    """A key file path names a file of the host, and a loopback address reaches the host's own services
    (the site's relays among them): setting either is for those who may register host resources."""
    current = current or {}
    protocols = values.get("protocols") if isinstance(values.get("protocols"), dict) else {}
    was = current.get("protocols") if isinstance(current.get("protocols"), dict) else {}
    urls = [(values.get("base_url"), current.get("base_url")), (values.get("anthropic_base_url"), None)]
    urls += [(setting.get("base_url"), (was.get(name) or {}).get("base_url") if isinstance(was.get(name), dict) else None)
             for name, setting in protocols.items() if isinstance(setting, dict)]
    key_file = values.get("secret_file") if "secret_file" in values else values.get("api_key_file")
    changed_key_file = bool(key_file) and key_file != current.get("api_key_file")
    if (changed_key_file or any(_loopback(new) and new != old for new, old in urls)) and not _host_registration_allowed(actor):
        raise InstructionError("instruction.forbidden", "指定主机上的密钥文件路径，或使用本机回环地址作为接口地址，需要共享管理权限；"
                               "请用一次性 secret 提交密钥，并填写服务商的接口地址")


def _use_scope(inv: Invocation) -> list[str]:
    from management_portal.resources import aibackend_store
    try:
        return aibackend_store.normalize_grantees(inv.argument("use_scope") or [])
    except ValueError as exc:
        raise invalid(str(exc)) from None


def list_model_apis(inv: Invocation) -> dict[str, Any]:
    from .accounts import backends
    from management_portal.resources.aibackend_store import api_key
    entries = model_api_store.apis()
    routes = model_api_store.route_bindings_many(item["id"] for item, _version in entries)
    access = backends.access(inv.caller, (api_key(item["id"]) for item, _version in entries))
    apis = []
    for item, version in entries:
        allowed = access[api_key(item["id"])]
        if not (allowed["use"] or allowed["manage"]):
            continue
        public = _public_api(item, version, routes=routes[item["id"]])
        if not allowed["manage"]:
            # Where the key is kept is for those who manage the backend.
            public.pop("secret_file", None)
        apis.append({**public, "aibackend": allowed})
    return {"apis": apis}


def _api_route_transaction():
    from management_common.postgres.database import atomic_transaction
    from .accounts import registrations
    return atomic_transaction(model_api_store.database().database, registrations.database().database)


def create_model_api(inv: Invocation) -> dict[str, Any]:
    api_id = str(inv.argument("api_id") or "").strip()
    if not api_id:
        raise invalid("api_id 不能为空")
    values = {name: inv.argument(name) for name in MODEL_API_FIELDS if inv.argument(name) is not None}
    _require_host_fields_allowed(inv.caller, values)
    item = {"id": api_id, "kind": "openai_compatible_chat", "enabled": True, **_stored_fields(values)}
    _check_api_kind(item)
    if "default_model" not in values and "models" not in values:
        from .providers.model_api.api_catalog import CatalogUnavailable, discover_catalog
        from urllib.parse import urlsplit
        endpoint = str(item.get("base_url") or "").rstrip("/")
        host = urlsplit(endpoint).hostname or ""
        providers = {"api.openai.com": "openai", "api.anthropic.com": "anthropic", "openrouter.ai": "openrouter",
                     "api.deepseek.com": "deepseek", "generativelanguage.googleapis.com": "google"}
        item.setdefault("provider", providers.get(host, host))
        if endpoint == "https://api.openai.com/v1" and item["kind"] in {"openai_compatible_chat", "openai_responses"}:
            item.setdefault("protocols", {"openai_chat": {}, "openai_responses": {}})
        elif item["kind"] == "openai_compatible_chat":
            from .providers.ai_provider_registry import AIProviderRegistry
            protocols = AIProviderRegistry.harness_protocols(item)
            if "anthropic_messages" in protocols and not AIProviderRegistry.declares_protocols(item):
                # Preserve DeepSeek's implicit /anthropic endpoint when materializing the declaration.
                base, auth = AIProviderRegistry.harness_endpoint(item, "anthropic_messages")
                protocols["anthropic_messages"] = {"base_url": base, "auth": auth}
            protocols["openai_chat"].setdefault("supports_prompt_cache_key", False)
            item["protocols"] = protocols
        registry = _registry()
        key = inv.argument("secret")
        try:
            item.update(discover_catalog(item, key if key is not None else registry.configured_secret(item)))
        except (OSError, ValueError) as exc:
            category = str(exc) if isinstance(exc, CatalogUnavailable) else "unavailable"
            raise InstructionError("instruction.invalid_arguments", "无法读取服务商模型目录",
                                   details={"reason": "model_api.catalog_unavailable", "category": category}) from None
    use_scope = _use_scope(inv)
    try:
        from .providers.model_api.api_accounts import check_identity, ensure_routes
        with _api_route_transaction():
            check_identity(api_id)
            accounts = []
            created = model_api_store.create_api(
                item, inv.caller, secret=inv.argument("secret"),
                before_secret=lambda entry: accounts.extend(ensure_routes(entry, inv.caller)),
            )
    except InstructionError:
        raise
    except ValueError as exc:
        raise invalid(str(exc)) from exc
    if not created:
        raise InstructionError("instruction.conflict", f"模型接口已经存在：{api_id}")
    from .accounts import backends
    backends.api_registered(api_id, inv.caller, use_scope)
    return {"api": _public_api(item, 1), "accounts": accounts}


def update_model_api(inv: Invocation) -> dict[str, Any]:
    api_id = inv.argument("api_id")
    current, version = next(((item, version) for item, version in model_api_store.apis()
                             if item["id"] == api_id), (None, None))
    if current is None:
        raise not_found(f"模型接口不存在：{api_id}")
    if getattr(inv, "expected_version", None) is not None:
        version = inv.expected_version_for(api_id)
    try:
        changes = dict(inv.argument("changes") or {})
        secret = changes.pop("secret", inv.argument("secret"))
        _require_host_fields_allowed(inv.caller, changes, current)
        stored = _stored_fields(changes)
        _check_api_kind({**current, **stored})
    except InstructionError:
        raise
    except ValueError as exc:
        raise invalid(str(exc)) from exc
    # Compare values because the edit form submits every field.
    changed = {name for name, value in stored.items() if current.get(name) != value}
    if changed & {"kind", "provider", "protocols"}:
        _check_api_users_keep_protocols(api_id, {**current, **stored})
    affected = _api_runtime_changes(api_id, changed, secret is not None)
    try:
        from .providers.model_api.api_accounts import ensure_routes
        with _api_route_transaction():
            accounts = []
            updated = model_api_store.update_api(
                api_id, stored, inv.caller, secret=secret, expected_version=version,
                before_secret=lambda entry: accounts.extend(ensure_routes(entry, inv.caller)),
            )
    except InstructionError:
        raise
    except ValueError as exc:
        raise invalid(str(exc)) from exc
    if updated is None:
        if model_api_store.api_version(api_id) is not None:
            raise InstructionError("instruction.version_conflict", "模型接口已更新，请刷新后再保存。")
        raise not_found(f"模型接口不存在：{api_id}")
    _refresh_api_accounts(api_id, affected)
    item, version = updated
    return {"api": _public_api(item, version), "version": version, "accounts": accounts}


def delete_model_api(inv: Invocation) -> dict[str, Any]:
    api_id = inv.argument("api_id")
    users = [row["account_id"] for row in _api_users(api_id)]
    if users:
        raise InstructionError("instruction.conflict", "仍有执行账号使用该模型 API：" + "、".join(users),
                               details={"reason": "account.api_in_use", "account_ids": users})
    if not model_api_store.delete_api(api_id):
        raise not_found(f"模型接口不存在：{api_id}")
    from .accounts import backends
    backends.api_deleted(api_id)
    return {"api_id": api_id}


_JSON_FENCE = re.compile(r"```(?:json)?[ \t]*\n?(.*?)```", re.S | re.I)
_NO_JSON = object()


def _response_validator(schema: object) -> Any:
    """A validator for the caller's JSON Schema; a malformed schema is an argument error."""

    from jsonschema import exceptions as schema_exceptions, validators

    if not isinstance(schema, dict) or not schema:
        raise invalid("response_schema 必须是非空的 JSON Schema 对象")
    validator_class = validators.validator_for(schema)
    try:
        validator_class.check_schema(schema)
    except schema_exceptions.SchemaError as exc:
        raise invalid(f"response_schema 不是有效的 JSON Schema：{exc.message}") from exc
    return validator_class(schema)


def _answer_text(message: dict[str, Any]) -> str:
    content = message.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(
            str(part.get("text") or "") for part in content if isinstance(part, dict)
        )
    return ""


def _first_json_value(text: str) -> Any:
    """The first JSON object or array in the answer, preferring fenced code blocks."""

    decoder = json.JSONDecoder()
    for candidate in [*(match.group(1) for match in _JSON_FENCE.finditer(text)), text]:
        for index, char in enumerate(candidate):
            if char not in "{[":
                continue
            try:
                value, _ = decoder.raw_decode(candidate, index)
            except ValueError:
                continue
            return value
    return _NO_JSON


def _structured_answer(api_id: str, message: dict[str, Any], validator: Any) -> Any:
    """Parse the answer as JSON and check it against the caller's schema.

    A model can answer differently on another try, so both failures are
    retryable; a malformed schema was already rejected before the call.
    """

    from jsonschema import exceptions as schema_exceptions

    value = _first_json_value(_answer_text(message))
    if value is _NO_JSON:
        raise InstructionError("instruction.failed", f"{api_id} 的回答中没有 JSON", retryable=True)
    error = schema_exceptions.best_match(validator.iter_errors(value))
    if error is not None:
        location = "/".join(str(item) for item in error.absolute_path) or "（根）"
        raise InstructionError(
            "instruction.failed",
            f"{api_id} 的回答不符合 response_schema：{location} {error.message}",
            retryable=True,
        )
    return value


def complete_chat(inv: Invocation) -> dict[str, Any]:
    registry = _registry()
    api_id = inv.argument("api_id")
    item = registry.get(api_id)
    options = dict(inv.argument("options") or {})
    for forbidden in ("model", "messages", "stream"):
        options.pop(forbidden, None)
    messages = list(inv.argument("messages") or [])
    schema = inv.argument("response_schema")
    from .providers.model_api.api_protocols import protocol_adapter
    adapter = protocol_adapter(item.get("kind", "openai_compatible_chat"))
    adapter.validate(options, require_questions=True)
    if adapter.name == "typesafe_system_one":
        if schema is not None:
            raise invalid("Jev 使用 options.questions 定义结构化问题，不支持 response_schema")
        answer = adapter.execute(registry, item, inv.argument("model") or item["default_model"],
            messages, options, float(item.get("timeout_s") or 90), 0,
            lambda: False, lambda observation: None, lambda call: call())
        return {"message": {"role": "assistant", "content": answer.content},
                "structured": answer.structured, "usage": dict(answer.response.get("usage") or {})}
    validator = None
    if schema is not None:
        validator = _response_validator(schema)
        messages.insert(0, {
            "role": "system",
            "content": "只输出一个 JSON 值，它必须满足下面的 JSON Schema；不要输出任何其他文字。\n"
            + json.dumps(schema, ensure_ascii=False),
        })
    payload = {
        "model": inv.argument("model") or str(item.get("default_model") or ""),
        "messages": messages,
        **options,
    }
    if not payload["model"]:
        raise invalid(f"{api_id} 没有默认模型，请提供 model")
    if adapter.name in ("openai_responses", "anthropic_messages"):
        answer = adapter.execute(registry, item, payload["model"], messages, options,
            float(item.get("timeout_s") or 360), 0, lambda: False, lambda observation: None, lambda call: call())
        message = {"role": "assistant", "content": answer.content}
        result = {"message": message, "usage": dict(answer.response.get("usage") or {})}
        if validator is not None:
            result["structured"] = _structured_answer(api_id, message, validator)
        return result
    response = registry.request(
        api_id, "chat/completions", payload,
        timeout_seconds=float(item.get("timeout_s") or 360),
    )
    choices = response.get("choices") if isinstance(response.get("choices"), list) else []
    message = choices[0].get("message") if choices and isinstance(choices[0], dict) else None
    if not isinstance(message, dict) or not str(message.get("content") or "").strip():
        raise InstructionError("instruction.failed", f"{api_id} 没有返回消息")
    result: dict[str, Any] = {"message": message, "usage": dict(response.get("usage") or {})}
    if validator is not None:
        result["structured"] = _structured_answer(api_id, message, validator)
    return result


def probe_model_api(inv: Invocation) -> dict[str, Any]:
    """Which harness protocols an endpoint serves; the arguments override a registration."""
    from management_portal.execution.providers.ai_provider_registry import AIProviderRegistry
    from .providers.model_api.api_probe import probe
    api_id = inv.argument("api_id")
    entry: dict[str, Any] = {"id": api_id or "probe"}
    if api_id:
        entry = next((item for item, _version in model_api_store.apis() if item["id"] == api_id), None)
        if entry is None:
            raise not_found(f"模型接口不存在：{api_id}")
    draft = {name: inv.argument(name) for name in ("base_url", "default_model", "secret_file", "headers")
             if inv.argument(name) is not None}
    _require_host_fields_allowed(inv.caller, {**draft, "anthropic_base_url": inv.argument("anthropic_base_url")},
                                 entry if api_id else None)
    try:
        entry = {**entry, **_stored_fields(draft)}
    except ValueError as exc:
        raise invalid(str(exc)) from exc
    if not re.fullmatch(r"https?://\S+", str(entry.get("base_url") or "").strip()):
        raise invalid("base_url 必须是 http(s) 地址")
    if not str(entry.get("default_model") or "").strip():
        raise invalid("请提供 default_model")
    anthropic_base_url = str(inv.argument("anthropic_base_url") or "").strip()
    if anthropic_base_url and not re.fullmatch(r"https?://\S+", anthropic_base_url):
        raise invalid("anthropic_base_url 必须是 http(s) 地址")
    secret = inv.argument("secret")
    if secret is None and AIProviderRegistry.secret_path(entry):
        try:
            secret = AIProviderRegistry.read_secret(AIProviderRegistry.secret_path(entry))
        except (OSError, ValueError):
            raise invalid("无法读取接口的密钥文件") from None
    return {"model": entry["default_model"],
            "results": probe(entry, str(secret or "").strip(), anthropic_base_url=anthropic_base_url)}


# -- accounts, scheduling and usage ------------------------------------------------


def _registration_public(row, actor, *, login_states=None, can_update=None):
    from .accounts.login import get_login_state, observed_login_state
    from management_portal import permission_system
    if login_states is not None:
        login_state = observed_login_state(row, states=login_states)
    else:
        try:
            login_state = get_login_state(row)
        except InstructionError as exc:
            if exc.details.get("reason") != "account.login_unavailable":
                raise
            login_state = "unavailable"
    result = {**row, "login_state": login_state}
    runtime = account_runtime(row["provider"])
    if runtime.has_home(row) and (
            can_update if can_update is not None else permission_system.allows(
                actor, "UpdateProviderAccount", {"account_id": row["account_id"]})):
        result.update(runtime.host_fields(row))
    return result


def list_providers(inv):
    from .accounts.registrations import default_route, registrations
    from .providers.catalog import AGENT_PROVIDERS, PROVIDER_KINDS
    from .providers.updates import provider_runtime_status
    include_runtime = inv.argument("include_runtime") is not False
    runtime_status = provider_runtime_status(refresh=inv.argument("refresh") is True) if include_runtime else {}
    rows = registrations()
    # Everyone may register an account in the directory Portal makes for it; the prefix of those
    # directories is a host path, shown to those who may choose a directory themselves.
    can_register = _host_registration_allowed(getattr(inv, 'caller', ''))
    providers = []
    for provider, kinds in PROVIDER_KINDS.items():
        definition = AGENT_PROVIDERS.get(provider)
        if definition:
            kinds = definition.advertised_account_kinds(kinds)
        capabilities = definition.runtime_capabilities() if definition else {}
        if definition and definition.account_operations:
            capabilities = {**capabilities, "account": {
                name: operation.describe() for name, operation in definition.account_operations.items()
            }}
        own = [row for row in rows if row["provider"] == provider]
        default = default_route(own)
        item = {"provider": provider, "title": definition.label if definition else "Model API",
                          "kinds": list(kinds), "capabilities": capabilities,
                          "default_route_id": default, "account_count": len(own),
                          # The Model API protocol an api_profile account needs ("" accepts any).
                          "api_protocol": definition.api_protocol if definition else "",
                          "api_upstream_protocols": list(definition.api_upstream_protocols) if definition and definition.api_protocol else []}
        if can_register and 'subscription_login' in kinds:
            from management_common.provider.account_paths import default_account_directory_prefix
            item['account_directory_prefix'] = default_account_directory_prefix(provider)
        if include_runtime:
            from .providers.updates import observed_preparation
            item["runtime"] = runtime_status.get(provider, {"installed_version": "", "available_version": "",
                                                           "pending_switch": False, "checked_at": "", "check_error": ""})
            item["preparation"] = observed_preparation(provider)
        providers.append(item)
    return {"providers": providers}


def _registered_account(account_id):
    from .accounts.registrations import registration
    row = registration(account_id)
    if row is None:
        raise not_found(f"执行账号不存在：{account_id}")
    return row


def register_provider_account(inv):
    from .accounts import registrations as store
    from .accounts import hosting as host
    data = {name: inv.argument(name) for name in
            ("account_id", "provider", "kind", "route_id", "config", "max_concurrency", "enabled")
            if inv.argument(name) is not None}
    given = data.get("config") if isinstance(data.get("config"), dict) else {}
    if ((inv.argument("reuse_existing") is True or given.get("account_dir") or data.get("kind") == "service")
            and not _host_registration_allowed(inv.caller)):
        # An existing directory may hold someone's login, and a service identity is the site's own.
        raise InstructionError("instruction.forbidden", "使用主机上已有的目录或服务身份登记账号需要共享管理权限；"
                               "省略 config.account_dir 可在系统生成的目录中登记自己的账号")
    use_scope = _use_scope(inv)
    if inv.argument("reuse_existing") is True:
        from .accounts.directory_discovery import validate_reuse_directory
        validate_reuse_directory(data)
    data = store.new_registration(data)
    store._validate(data)
    if store.registration(data["account_id"]) is not None:
        raise InstructionError("instruction.conflict", "执行账号已经登记")
    secret = inv.argument("secret")
    if secret is not None and data["kind"] != "api_profile":
        raise invalid("只有 api_profile 接收 secret")
    if data["kind"] == "api_profile":
        api_id = data["config"]["api_id"]
        if model_api_store.api_version(api_id) is None:
            raise not_found("请先登记 config.api_id 对应的模型 API")
        from management_portal import permission_system
        if not permission_system.allows(inv.caller, "UpdateModelApi", {"api_id": api_id}):
            # A route joins the model API's backend: it spends that API's key and capacity.
            raise InstructionError("instruction.forbidden", "为模型 API 增加执行路线需要对它所属的 AI 接入有管理权限")
        _check_api_protocol(data["provider"], api_id)
        if secret is not None:
            affected = _api_runtime_changes(api_id, set(), True)
            model_api_store.update_api(api_id, {}, inv.caller, secret=secret)
    row = (store.create_registration(data, inv.caller, require_existing=True)
           if inv.argument("reuse_existing") is True else store.create_registration(data, inv.caller))
    if row is None:
        raise InstructionError("instruction.conflict", "执行账号已经登记")
    from .accounts import backends
    backends.account_registered(row, inv.caller, use_scope)
    runtime = account_runtime(row["provider"])
    if runtime.has_home(row):
        with _runtime_step("home", account_id=row["account_id"]):
            host.ensure_account_home(row["provider"], row["account_id"])
    _apply_account_change(runtime.change(None, row), None, row)
    if secret is not None:
        _refresh_api_accounts(api_id, affected, exclude=row["account_id"])
    return {"registration": _registration_public(row, inv.caller)}


@contextmanager
def _runtime_step(stage, *, account_id=None, api_id=None):
    """A failed host operation must not masquerade as a rejected storage write."""
    try:
        yield
    except InstructionError as error:
        if stage != "remove":
            error.commit_state = "committed"
        raise
    except Exception:
        deleting = stage == "remove"
        message = ("账号运行环境清理失败，登记已保留，请重试删除。" if deleting else
                   "配置已保存，账号运行环境更新失败，请检查服务状态后重新测试。")
        raise InstructionError("instruction.owner_unavailable", message, retryable=deleting,
                               commit_state="not_committed" if deleting else "committed",
                               details={"reason": "account.runtime_failed", "stage": stage,
                                        **({"api_id": api_id} if api_id else {"account_id": account_id})}) from None


def _apply_account_change(change, previous, current):
    if change.release:
        with _runtime_step("release", account_id=previous["account_id"]):
            change.release(previous)
    if change.prepare:
        with _runtime_step("prepare", account_id=current["account_id"]):
            change.prepare(current)


def _api_runtime_changes(api_id, fields, secret_changed):
    """Check running work before writing. Bound sessions survive a restart."""
    from .accounts import busy
    affected = {name: definition.account_runtime for name, definition in DECLARATIONS.items()
                if definition.account_runtime.affected_by_api(fields, secret_changed)}
    if affected:
        running = sorted(row["account_id"] for row in _api_users(api_id)
                         if row["provider"] in affected and row["enabled"]
                         and busy.account_busy_counts(row)["execution_count"])
        if running:
            raise InstructionError("instruction.conflict",
                                   "使用该模型 API 的账号正在执行任务：" + "、".join(running) + "；请等任务结束后再保存。",
                                   details={"reason": "account.running", "account_ids": running})
    return affected


def _refresh_api_accounts(api_id, affected, *, exclude=None):
    if not affected:
        return
    # The write may have provisioned new routes. Read the committed membership.
    rows = _api_users(api_id)
    for provider, runtime in affected.items():
        selected = [row for row in rows if row["provider"] == provider and row["account_id"] != exclude
                    and row["enabled"]]
        if selected:
            with _runtime_step("refresh", api_id=api_id):
                runtime.refresh(selected)


def _registration_expected_version(inv, object_id, *, minimum):
    expected = inv.expected_version_for(object_id)
    if expected is not None and (type(expected) is not int or expected < minimum):
        raise invalid(f"调用信封 expected_version 必须是大于等于 {minimum} 的整数")
    return expected


def update_provider_account_registration(inv):
    from .accounts import registrations as store
    account_id = inv.argument("account_id")
    previous = _registered_account(account_id)
    changes = dict(inv.argument("changes") or {})
    config = changes.get("config", previous["config"])
    if not isinstance(config, dict):
        raise invalid("config 必须是对象")
    changed_directory = previous["kind"] == "subscription_login" and config.get("account_dir") != previous["config"]["account_dir"]
    if changed_directory:
        from management_common.provider.account_paths import canonical_directory
        try:
            directory = canonical_directory(config.get("account_dir", ""))
        except ValueError as exc:
            raise invalid(str(exc)) from None
        if not directory.is_dir():
            raise invalid("账号目录不存在")
        from .accounts.login import login_store
        login = login_store().get(account_id)
        if login and login.get("state") in {"starting", "awaiting_user"}:
            raise InstructionError("instruction.conflict", "账号正在登录")
    api_id = config.get("api_id")
    changed_api = previous["kind"] == "api_profile" and bool(api_id) and api_id != previous["config"].get("api_id")
    if changed_api:
        if model_api_store.api_version(api_id) is None:
            raise not_found("请先登记 config.api_id 对应的模型 API")
        _check_api_protocol(previous["provider"], api_id)
    runtime = account_runtime(previous["provider"])
    plan = runtime.change(previous, {**previous, **changes}, directory_changed=changed_directory, api_changed=changed_api)
    if changed_directory or plan.requires_idle:
        _require_idle(previous)
    expected = _registration_expected_version(inv, account_id, minimum=1)
    row = store.update_registration(account_id, changes, previous["version"] if expected is None else expected, inv.caller)
    _apply_account_change(plan, previous, row)
    return {"registration": _registration_public(row, inv.caller)}


def _require_idle(row):
    busy = account_busy_counts(row)
    if any(busy.values()):
        raise InstructionError("instruction.conflict", "账号仍有绑定会话或排队、运行中的执行",
                               details={"reason": "account.busy", **busy})


def get_provider_account_deletion_plan(inv):
    from .accounts.busy import deletion_plan
    row = _registered_account(inv.argument("account_id"))
    return {"plan": deletion_plan(row, inv.caller)}


def delete_provider_account(inv):
    from .accounts import registrations as store
    from .accounts import hosting as host
    from .accounts.login import delete_login_data
    from .scheduler.recovery import LeaseRecovery
    row = _registered_account(inv.argument("account_id"))
    if _SERVER is not None:
        recovery = _SERVER.scheduler.recovery
    else:
        from management_common.portal.database import portal_database
        from .scheduler.changes import SchedulerChanges
        recovery = LeaseRecovery(SchedulerChanges(portal_database(schema="execution_runtime")))
    if inv.argument("registration_version") is not None and inv.argument("registration_version") != row["version"]:
        raise InstructionError("instruction.conflict", "账号登记已更改，请重新查看删除计划")
    recovery.cancel_unclaimed_account_checks(row["account_id"], actor=inv.caller)
    _require_idle(row)
    from .accounts.busy import configured_residents
    if configured_residents(row):
        raise InstructionError("instruction.conflict", "仍有 Resident 配置使用这个账号，请刷新删除计划")
    with _runtime_step("remove", account_id=row["account_id"]):
        account_runtime(row["provider"]).remove(row)
        delete_login_data(row["account_id"])
        host.remove_account_runtime(row["provider"], row["account_id"])
    store.delete_registration(row["account_id"])
    from .accounts import backends
    backends.account_deleted(row)
    return {"account_id": row["account_id"]}


def get_execution_settings(inv: Invocation) -> dict[str, Any]:
    from .service_settings import ExecutionSettings

    return {"settings": ExecutionSettings().get()}


def _accounts_snapshot(refresh: bool, *, account_facts=None) -> dict[str, Any]:
    if _SERVER is not None:
        if refresh:
            _SERVER.quota_monitor.request_refresh()
        if account_facts is not None:
            return _SERVER.quota_monitor.snapshot(account_facts=account_facts)
        return _SERVER.quota_monitor.snapshot()
    if account_facts is not None:
        snapshot = _client().accounts(force_refresh=refresh, include_read_facts=True)
        account_facts.update(snapshot.pop("account_facts", {}))
        return snapshot
    return _client().accounts(force_refresh=refresh)


def _public_observation_time(sample: dict[str, Any]) -> dict[str, Any]:
    if "observed_at" not in sample:
        return sample
    value = sample["observed_at"]
    if value is None or type(value) is int or (type(value) is float and math.isfinite(value)):
        return sample
    try:
        seconds = epoch_seconds(instant(value)) if isinstance(value, str) else None
    except (ValueError, OverflowError):
        seconds = None
    return {**sample, "observed_at": seconds}


def list_provider_accounts(inv: Invocation) -> dict[str, Any]:
    account_facts = {}
    snapshot = _accounts_snapshot(bool(inv.argument("refresh")), account_facts=account_facts)
    observed_accounts = [dict(item) for item in snapshot.get("accounts") or [] if isinstance(item, dict)]
    accounts = [dict(item) for item in observed_accounts]
    from .accounts.registrations import registrations
    from .accounts.login import login_store
    rows = account_facts.get("registrations")
    if rows is None:
        rows = registrations()
    login_states = account_facts.get("login_states")
    if login_states is None:
        login_states = login_store().login_states(
            row["account_id"] for row in rows if row["kind"] == "subscription_login")
    by_id = {row["account_id"]: row for row in rows}
    observed_by_id = {item.get("account_id") or item.get("id"): item for item in observed_accounts}
    present = {item.get("account_id") or item.get("id") for item in accounts}
    accounts.extend({"account_id": key, "provider": row["provider"]} for key, row in by_id.items() if key not in present)
    from management_portal import permission_system
    gated_ids = [row["account_id"] for row in rows if account_runtime(row["provider"]).has_home(row)]
    can_update = dict(zip(gated_ids, permission_system.allows_calls(
        inv.caller, "UpdateProviderAccount", [{"account_id": identifier} for identifier in gated_ids]
    ), strict=True))
    for item in accounts:
        row = by_id.get(item.get("account_id") or item.get("id"))
        if row:
            public = _registration_public(row, inv.caller, login_states=login_states, can_update=can_update.get(row["account_id"], False))
            item.update({"registration": public, "kind": row["kind"], "enabled": row["enabled"],
                         "login_state": public["login_state"], "registration_version": row["version"]})
            observed = observed_by_id.get(row["account_id"])
            if observed is not None:
                observed.update(kind=row["kind"], enabled=row["enabled"], login_state=public["login_state"])
    from .accounts import backends
    from management_portal.resources.aibackend_store import account_key, registration_key
    keys = {str(item.get("account_id") or item.get("id") or ""):
            registration_key(by_id[item.get("account_id") or item.get("id")])
            if (item.get("account_id") or item.get("id")) in by_id
            else account_key(str(item.get("account_id") or item.get("id") or ""))
            for item in accounts if item.get("account_id") or item.get("id")}
    # Accounts that are not registered (Provider built-ins) have no backend and stay as they were.
    access = backends.access(inv.caller, (keys[account] for account in keys if account in by_id))
    visible = []
    for item in accounts:
        allowed = access.get(keys.get(str(item.get("account_id") or item.get("id") or ""), ""))
        if allowed is None:
            visible.append(item)
        elif allowed["use"] or allowed["manage"]:
            item["aibackend"] = allowed
            visible.append(item)
    accounts = visible
    account_id = inv.argument("account_id")
    if account_id:
        accounts = [item for item in accounts if str(item.get("account_id") or item.get("id") or "") == account_id]
        if not accounts:
            raise not_found(f"执行账号不存在：{account_id}")
        if inv.argument("refresh") and accounts[0].get("provider") == "antigravity":
            if _SERVER is not None:
                _SERVER.quota_monitor.request_account_quota(account_id)
            else:
                _client().request_account_quota(account_id)
    for item in accounts:
        if isinstance(item.get("rate_limits"), list):
            item["rate_limits"] = [
                _public_observation_time(window) if isinstance(window, dict) else window
                for window in item["rate_limits"]
            ]
        if isinstance(item.get("refresh_cards"), dict):
            item["refresh_cards"] = _public_observation_time(item["refresh_cards"])
    from .accounts.accounts import default_execution_accounts
    from .accounts.selection import select
    from .providers.catalog import AGENT_PROVIDERS

    catalog = default_execution_accounts(tolerate_unavailable=True)
    default_routes = {}
    for provider, adapter in catalog.adapters.items():
        if adapter.accounts():
            try:
                # Default routes use the same complete observation as this list,
                # including when the response is filtered to one account.
                if provider in AGENT_PROVIDERS:
                    selected = select(provider, accounts=observed_accounts, registered_accounts=rows)
                    default_routes[provider] = catalog.resolve(provider, selected["route_id"], bound=True).route_id
                else:
                    default_routes[provider] = catalog.resolve(provider).route_id
            except ValueError:
                default_routes[provider] = ""
    from .accounts.migration_types import default_model_order
    pairs = ((item["migration_type"]["id"], model) for item in accounts if item.get("migration_type")
             for model in (item.get("selection_catalog") or {}).get("models", []))
    return {"accounts": accounts, "default_routes": default_routes,
            "quota_model_defaults": default_model_order(pairs)}


def update_provider_account(inv: Invocation) -> dict[str, Any]:
    low = float(inv.argument("dispatch_interval_min_seconds"))
    high = float(inv.argument("dispatch_interval_max_seconds"))
    if low > high:
        raise invalid("dispatch_interval_min_seconds 不能大于 dispatch_interval_max_seconds")
    close_threshold = None
    if inv.argument("close_threshold_percent") is not None:
        close_threshold = {"value": float(inv.argument("close_threshold_percent")), "unit": "%"}
    elif inv.argument("close_threshold_amount") is not None:
        account = next(
            (item for item in _accounts_snapshot(False).get("accounts") or []
             if str(item.get("account_id") or "") == inv.argument("account_id")),
            {},
        )
        unit = str((account.get("close_threshold") or {}).get("unit") or "")
        if not unit or unit == "%":
            raise invalid("这个账号按百分比计算额度，请使用 close_threshold_percent")
        close_threshold = {"value": float(inv.argument("close_threshold_amount")), "unit": unit}
    settings = _client().configure_account_scheduler(
        inv.argument("account_id"),
        inv.argument("max_concurrency"),
        low,
        high,
        actor=inv.caller,
        close_threshold=close_threshold,
        **({"allow_credits": inv.argument("allow_credits")} if inv.argument("allow_credits") is not None else {}),
    )
    return {"settings": settings}


def _local_zone():
    """Usage periods follow the server's local time zone, as Home Usage does (decision_fc26f883773d)."""
    return datetime.now().astimezone().tzinfo


def _period_start(period: str, now: datetime) -> datetime:
    today = now.astimezone(_local_zone()).replace(hour=0, minute=0, second=0, microsecond=0)
    if period == "week":
        today -= timedelta(days=today.weekday())
    elif period == "month":
        today = today.replace(day=1)
    elif period == "year":
        today = today.replace(month=1, day=1)
    return today.astimezone(timezone.utc)


def _hour(moment: datetime) -> str:
    return moment.replace(minute=0, second=0, microsecond=0).isoformat().replace("+00:00", "Z")


def _usage_rows(start: datetime, end: datetime, provider: str, include_accounts: bool) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Hourly rows over [start, end) read in windows the scheduler accepts, and the source's state."""
    rows: list[dict[str, Any]] = []
    updated_at = ""
    missing: list[dict[str, str]] = []
    windows = 0
    read_windows = []
    cursor = start
    while cursor < end:
        window_end = min(end, cursor + timedelta(days=MAX_USAGE_WINDOW_DAYS))
        if _hour(window_end) <= _hour(cursor):
            break
        windows += 1
        source = _SERVER.scheduler if _SERVER is not None else _client()
        read_started_at = usage_read_model.collection_time()
        window_status = "ok"
        try:
            result = source.token_usage(
                start_hour=_hour(cursor), end_hour=_hour(window_end), provider=provider,
                include_accounts=include_accounts,
            )
        except Exception as exc:  # noqa: BLE001 - one unreadable window leaves the others usable
            window_status = "error"
            missing.append({"start": _hour(cursor), "end": _hour(window_end), "error": str(exc)[:300]})
        else:
            rows.extend(result.get("rows") or [])
            updated_at = max(updated_at, str(result.get("updated_at") or ""))
        read_windows.append({"start": _hour(cursor), "end": _hour(window_end),
                             "read_started_at": read_started_at,
                             "read_finished_at": usage_read_model.collection_time(), "status": window_status})
        cursor = window_end
    if windows and len(missing) == windows:
        raise InstructionError("instruction.owner_unavailable", "token 用量暂时无法读取", retryable=True,
                               details={"missing_windows": missing})
    return rows, {"status": "partial" if missing else "ok", "updated_at": updated_at, "missing_windows": missing, "read_windows": read_windows}


def _usage_roots(actor: str) -> dict[str, dict[str, str]]:
    # Share Home's independently authorized Resident/Lineage scope and one
    # canonical membership batch, rather than reading each Resident again.
    from management_common.portal_runtime_ports import visible_resident_usage_roots

    try:
        return visible_resident_usage_roots(actor=actor)
    except Exception as exc:
        raise InstructionError("instruction.owner_unavailable", "用量归属暂时无法读取", retryable=True) from exc


USAGE_KEYS = ("input_tokens", "cached_input_tokens", "output_tokens", "reasoning_output_tokens")


def _usage_tokens(usage: dict[str, Any], include_cached: bool) -> dict[str, int]:
    """Input includes its cached part and output its reasoning part; excluding cache removes it from input."""
    tokens = {key: int(usage.get(key) or 0) for key in USAGE_KEYS}
    if not include_cached:
        tokens["input_tokens"] = max(0, tokens["input_tokens"] - tokens["cached_input_tokens"])
        tokens["cached_input_tokens"] = 0
    from .contracts import usage_total
    tokens["total_tokens"] = usage_total(usage, include_cached_input=include_cached)
    return tokens


def _add_tokens(bucket: dict[str, int], tokens: dict[str, int]) -> None:
    for key, value in tokens.items():
        bucket[key] = bucket.get(key, 0) + value


def _series_bucket(period: str, hour: str) -> str:
    """today: hourly; week and month: daily; year: monthly; all in local time."""
    try:
        local = datetime.fromisoformat(hour.replace("Z", "+00:00")).astimezone(_local_zone())
    except ValueError:
        return hour
    if period == "today":
        return local.isoformat(timespec="seconds")
    if period == "year":
        return local.strftime("%Y-%m")
    return local.strftime("%Y-%m-%d")


def get_usage(inv: Invocation) -> dict[str, Any]:
    collection_started_at = usage_read_model.collection_time()
    now = utc_now()
    period = inv.argument("period")
    start = _period_start(period, now)
    end = now + timedelta(hours=1)
    provider = inv.argument("provider") or "*"
    account_id = inv.argument("account_id") or ""
    rows, source = _usage_rows(start, end, provider, bool(account_id))
    if account_id:
        rows = [row for row in rows if row.get("account_id") == account_id]
    # Home Usage counts cache only when "Include cache" is ticked (decision_fc26f883773d);
    # the instruction defaults the same way so both read the same total.
    include_cached = inv.argument("include_cached") is True
    group_by = inv.argument("group_by")
    visible = _usage_roots(str(getattr(inv, "caller", "") or ""))
    grouped_buckets: dict[str, dict[str, int]] = {}
    totals: dict[str, int] = {}
    series: dict[str, dict[str, int]] = {}
    groups: dict[str, dict[str, int]] = {}
    for row in rows:
        tokens = _usage_tokens(row.get("usage") or {}, include_cached)
        resident_id = str(row.get("resident_id") or "")
        root = visible.get(resident_id) or {}
        key = (root.get(f"{group_by}_id", "") if group_by in {"lineage", "project"} else resident_id) if root else ""
        _add_tokens(totals, tokens)
        _add_tokens(series.setdefault(_series_bucket(period, str(row.get("bucket_hour") or "")), {}), tokens)
        _add_tokens(groups.setdefault(key, {}), tokens)
        bucket = grouped_buckets.setdefault(_series_bucket(period, str(row.get("bucket_hour") or "")), {})
        bucket[key] = bucket.get(key, 0) + tokens["total_tokens"]
    if period == "today":
        local_start = now.astimezone(_local_zone()).replace(hour=0, minute=0, second=0, microsecond=0)
        for hour in range(24):
            grouped_buckets.setdefault((local_start + timedelta(hours=hour)).isoformat(timespec="seconds"), {})
    # Like Home Usage Attribution (decision_fc26f883773d), the ranking names only what the
    # caller may read; the rest is merged into one anonymous entry. Totals stay complete.
    anonymous: dict[str, int] = {}
    named: dict[str, dict[str, int]] = {}
    for key, tokens in groups.items():
        if key:
            named[key] = tokens
        else:
            _add_tokens(anonymous, tokens)
    ranking = [
        {"id": key, "tokens": tokens}
        for key, tokens in sorted(named.items(), key=lambda item: (-item[1].get("total_tokens", 0), item[0]))
    ]
    if anonymous:
        ranking.append({"id": "", "anonymous": True, "tokens": anonymous})
    return {"usage": {
        "period": period,
        "group_by": group_by,
        "include_cached": include_cached,
        "start": _hour(start),
        "end": _hour(end),
        "totals": totals or _usage_tokens({}, include_cached),
        "series": [{"bucket": bucket, "tokens": tokens} for bucket, tokens in sorted(series.items())],
        "ranking": ranking,
        "bucket_groups": usage_read_model.bucket_groups(grouped_buckets),
        "collection_started_at": collection_started_at,
        "collection_finished_at": usage_read_model.collection_time(),
        "collection_windows": source["read_windows"],
        "updated_at": source["updated_at"],
        "source": {"status": source["status"], "provider": provider, "account_id": account_id,
                   "missing_windows": source["missing_windows"]},
    }}


from .providers.usage_events import get_provider_usage_events
from .accounts.login import HANDLERS as LOGIN_HANDLERS
from .accounts.setup import (
    HANDLERS as SETUP_HANDLERS, attach_catalog_reader, observed_account_catalog as observed_account_catalog,
)
from .accounts.configuration import HANDLERS as CONFIGURATION_HANDLERS


HANDLERS = {
    **LOGIN_HANDLERS,
    **SETUP_HANDLERS,
    **CONFIGURATION_HANDLERS,
    "ListProviders": list_providers,
    "RegisterProviderAccount": register_provider_account,
    "UpdateProviderAccountRegistration": update_provider_account_registration,
    "GetProviderAccountDeletionPlan": get_provider_account_deletion_plan,
    "DeleteProviderAccount": delete_provider_account,
    "GetExecutionSettings": get_execution_settings,
    "GetProviderUsageEvents": get_provider_usage_events,
    "ListModelApis": list_model_apis,
    "CreateModelApi": create_model_api,
    "UpdateModelApi": update_model_api,
    "DeleteModelApi": delete_model_api,
    "CompleteChat": complete_chat,
    "CheckModelApi": probe_model_api,
    "ListProviderAccounts": list_provider_accounts,
    "UpdateProviderAccount": update_provider_account,
    "GetUsage": get_usage,
}

def version_of(inv: Invocation, object_id: str) -> Any:
    """A model API's registration version for the model API instructions.

    Account registrations compare their own versions in the handler.
    An account named like a model API must not be compared
    against that API's version.
    """

    if inv.declaration.target != "api_id":
        return None
    return model_api_store.api_version(object_id)


def _account_scope(inv: Invocation):
    if inv.declaration.name not in {"CheckProviderAccount", "DeleteProviderAccount", "RegisterProviderAccount",
                                    "UpdateProviderAccountRegistration"}:
        return nullcontext()
    from .accounts.registrations import database
    db = database().database
    name = f"{db.schema}:account-checks:{inv.argument('account_id')}"
    key = int.from_bytes(hashlib.blake2b(name.encode(), digest_size=8).digest(), "big", signed=True)
    return db.advisory_lock(key)


def binding() -> OwnerBinding:
    return OwnerBinding(owner="execution", handlers=HANDLERS, streams={}, version_of=version_of,
                        execution_scope=_account_scope, recover_projections=recover_projections)


def build_kernel() -> InstructionKernel:
    from management_portal.permission_system import authorize_instruction
    from management_common.portal.database import portal_database
    from management_portal.hatg.store import ExecutionStore

    return InstructionKernel(binding(), authorizer=authorize_instruction, store=ExecutionStore(portal_database(schema="execution_instructions")))
