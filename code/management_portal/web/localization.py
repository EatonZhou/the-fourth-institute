"""Presentation-only localization shared by Portal HTTP and browser catalogs."""
from __future__ import annotations

from management_common.feature_contributions import contributions

import json
from functools import lru_cache
from http.cookies import CookieError, SimpleCookie
from pathlib import Path
from typing import Mapping

LANGUAGES = ("original", "auto", "zh-CN", "en")
PORTAL_ROOT = Path(__file__).resolve().parents[1]
CATALOG_PATH = PORTAL_ROOT / "static" / "portal_translations.json"
FEATURES_DIRECTORY = PORTAL_ROOT / "features"


def normalize_language(value: object) -> str:
    return value if isinstance(value, str) and value in LANGUAGES else "auto"


def preferred_locale(accept_language: str, *, default: str = "zh-CN") -> str:
    choices = []
    for index, item in enumerate(str(accept_language or "").split(",")):
        language, *parameters = item.strip().lower().split(";")
        quality = 1.0
        for parameter in parameters:
            if parameter.strip().startswith("q="):
                try:
                    quality = float(parameter.strip()[2:])
                except ValueError:
                    quality = 0.0
        if not 0 < quality <= 1:
            continue
        if language == "zh" or language.startswith("zh-"):
            choices.append((-quality, index, "zh-CN"))
        elif language == "en" or language.startswith("en-"):
            choices.append((-quality, index, "en"))
    return min(choices)[2] if choices else default


def request_locale(headers: Mapping, *, language: object = None, default: str = "en") -> str:
    explicit = headers.get("X-Portal-Language", "")
    if explicit in {"original", "zh-CN", "en"}:
        return explicit
    cookie = SimpleCookie()
    try:
        cookie.load(headers.get("Cookie", ""))
    except (CookieError, AttributeError):  # a malformed Cookie header, or one that is not text
        pass
    selected = normalize_language(language if language is not None else (
        cookie["portal_language"].value if "portal_language" in cookie else "auto"))
    if selected != "auto":
        return selected
    # Machine clients without a locale retain English protocol diagnostics.
    return preferred_locale(headers.get("Accept-Language", ""), default=default)


def catalog_paths() -> list[Path]:
    """The core catalog and the catalogs of the features in this package."""
    fragments = (FEATURES_DIRECTORY / feature.key / "translations.json" for _key, feature in contributions("features.manifest"))
    return [CATALOG_PATH, *(path for path in fragments if path.is_file())]


def merge_catalogs(paths) -> tuple[dict[str, dict[str, str]], list[tuple[Path, str]]]:
    """The merged catalog, and the ``(path, source)`` a later catalog translates differently."""
    merged, conflicts = {}, []
    for path in paths:
        for source, translations in json.loads(path.read_text(encoding="utf-8")).items():
            if merged.setdefault(source, translations) != translations:
                conflicts.append((path, source))
    return merged, conflicts


@lru_cache(maxsize=1)
def catalog() -> dict[str, dict[str, str]]:
    # The browser catalog build rejects conflicts; here the first catalog wins.
    return merge_catalogs(catalog_paths())[0]


# Stable vocabularies: hatg.contracts.ERROR_STATUS and web.http_errors.
# These codes identify categories, not arbitrary domain diagnostics. Translate
# their category while retaining the diagnostic verbatim; never parse it to
# recover parameters. This is the only translator for same-origin envelopes.
ERROR_LABELS = {
    "instruction.unknown": ("未知指令", "Unknown instruction"),
    "instruction.invalid_arguments": ("指令参数无效", "Invalid instruction arguments"),
    "instruction.forbidden": ("无权执行指令", "Instruction forbidden"),
    "instruction.not_found": ("指令对象不存在", "Instruction object not found"),
    "instruction.version_conflict": ("指令版本冲突", "Instruction version conflict"),
    "instruction.idempotency_conflict": ("指令幂等键冲突", "Instruction idempotency conflict"),
    "instruction.in_progress": ("指令仍在执行", "Instruction in progress"),
    "instruction.payload_too_large": ("指令请求过大", "Instruction payload too large"),
    "instruction.unprocessable": ("指令无法处理", "Unprocessable instruction"),
    "instruction.bad_gateway": ("上游响应异常", "Bad gateway"),
    "instruction.conflict": ("指令冲突", "Instruction conflict"),
    "instruction.owner_unavailable": ("指令服务暂不可用", "Instruction service unavailable"),
    "instruction.projection_pending": ("指令已提交，投影尚待确认", "Instruction committed; projection pending"),
    "instruction.failed": ("指令失败", "Instruction failed"),
    "operation.invalid": ("请求无效", "Invalid request"),
    "operation.unauthenticated": ("需要身份认证", "Authentication required"),
    "operation.forbidden": ("无访问权限", "Access forbidden"),
    "operation.not_found": ("请求对象不存在", "Requested object not found"),
    "operation.method_not_allowed": ("请求方法不允许", "Method not allowed"),
    "operation.conflict": ("请求冲突", "Request conflict"),
    "operation.too_large": ("请求过大", "Request too large"),
    "operation.unprocessable": ("请求无法处理", "Unprocessable request"),
    "operation.rate_limited": ("请求过于频繁", "Rate limited"),
    "operation.failed": ("请求失败", "Request failed"),
    "operation.bad_gateway": ("上游响应异常", "Bad gateway"),
    "operation.unavailable": ("服务暂不可用", "Service unavailable"),
    "operation.timeout": ("请求超时", "Request timed out"),
    "permission.denied": ("无访问权限", "Permission denied"),
    "resource.unavailable": ("资源服务暂不可用", "Resource service unavailable"),
    "resource_service_unavailable": ("资源服务暂不可用", "Resource service unavailable"),
    "git_checkout_required": ("目录不是 Git 检出", "Directory is not a Git checkout"),
}


def error_message(message: str, code: object, details: object, locale: str) -> str:
    label = ERROR_LABELS.get(code) if isinstance(code, str) else None
    if locale not in {"zh-CN", "en"} or label is None:
        return message
    heading = label[0 if locale == "zh-CN" else 1]
    # These fields are supplied by socket_rpc and resources.errors respectively.
    field = {"instruction.owner_unavailable": "owner", "git_checkout_required": "path"}.get(code)
    value = details.get(field) if field and isinstance(details, dict) else None
    if isinstance(value, str) and value:
        heading += f" ({value})"
    # Direct concatenation: placeholder-like text in body or parameters is data.
    if not message or message == heading:
        return heading
    return heading + (f"：{message}" if locale == "zh-CN" else f": {message}")


def localize_error(payload: object, locale: str) -> object:
    if not isinstance(payload, dict):
        return payload
    result = dict(payload)
    if isinstance(result.get("error"), dict):
        result["error"] = localize_error(result["error"], locale)
    for name in ("error", "message"):
        if isinstance(result.get(name), str):
            result[name] = error_message(result[name], result.get("code"), result.get("details"), locale)
    return result


class PortalLocaleMiddleware:
    """Localize error display fields, preserving structured instruction receipts."""
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        headers = {key.decode("latin-1").title(): value.decode("latin-1") for key, value in scope.get("headers", [])}
        # Header names are case insensitive, including X-Portal-Language.
        from email.message import Message
        request_headers = Message()
        for key, value in headers.items():
            request_headers[key] = value
        locale = request_locale(request_headers)
        if locale == "original":
            return await self.app(scope, receive, send)
        start = None
        chunks = []

        async def localized_send(event):
            nonlocal start
            if event["type"] == "http.response.start":
                response_headers = dict(event.get("headers", []))
                if event["status"] >= 400 and b"application/json" in response_headers.get(b"content-type", b""):
                    start = event
                    return
            if event["type"] == "http.response.body" and start is not None:
                chunks.append(event.get("body", b""))
                if event.get("more_body"):
                    return
                raw = b"".join(chunks)
                try:
                    payload = json.loads(raw)
                    raw = json.dumps(localize_error(payload, locale), ensure_ascii=False).encode("utf-8")
                except (ValueError, UnicodeDecodeError):
                    pass
                output = [(key, value) for key, value in start.get("headers", []) if key not in {b"content-length", b"content-language", b"vary"}]
                vary = dict(start.get("headers", [])).get(b"vary", b"")
                output.extend([(b"content-length", str(len(raw)).encode()), (b"content-language", locale.encode()), (b"vary", b", ".join(filter(None, [vary, b"Accept-Language, Cookie, X-Portal-Language"])) )])
                await send({**start, "headers": output})
                await send({**event, "body": raw})
                start = None
                return
            await send(event)
        await self.app(scope, receive, localized_send)
