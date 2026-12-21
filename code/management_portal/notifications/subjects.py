from __future__ import annotations

import re
from dataclasses import dataclass


_TOKEN_RE = re.compile(r"^[a-zA-Z0-9_-]+$")


@dataclass(frozen=True, slots=True)
class ChangeSubject:
    """Structural address only. Visibility always depends on the receiving actor."""

    domain: str
    kind: str
    topic: str = ""
    target_id: str = ""


def decode_subject(subject: str) -> ChangeSubject | None:
    """Decode the wire formats below once, before a notification fans out."""
    if not isinstance(subject, str):
        return None
    parts = subject.split(".", 5)
    if not all(_TOKEN_RE.fullmatch(part) for part in parts):
        return None
    match parts:
        case ["portal", "gateway", "reconnected"]:
            return ChangeSubject("gateway", "reconnected")
        case ["portal", "task", "changed", "identity"]:
            return ChangeSubject("task", "changed", "identity")
        case ["portal", "execution", ("activity" | "changed") as kind, target]:
            return ChangeSubject("execution", kind, target_id=target)
        case ["portal", "lineage", ("runtime" | "changed") as kind, target]:
            return ChangeSubject("lineage", kind, target_id=target)
        case ["portal", "resident", "changed", target, scope]:
            return ChangeSubject("resident", "changed", scope, target)
        case ["portal", ("resource" | "projection") as domain, "changed", topic, target]:
            return ChangeSubject(domain, "changed", topic, target)
    return None


def _token(value: object, name: str) -> str:
    clean = str(value or "").strip()
    if not clean or not _TOKEN_RE.fullmatch(clean):
        raise ValueError(f"invalid notification {name}: {clean!r}")
    return clean


def notification_subject(
    domain: str,
    resource_id: str,
    *,
    scope: str = "",
    resource_type: str = "",
) -> str:
    clean_domain = _token(domain, "domain")
    clean_id = _token(resource_id, "resource id")
    if clean_domain == "resource":
        clean_type = _token(resource_type, "resource type")
        return f"portal.resource.changed.{clean_type}.{clean_id}"
    if clean_domain == "execution":
        clean_scope = _token(scope or "changed", "scope")
        return f"portal.execution.{clean_scope}.{clean_id}"
    if clean_domain == "resident":
        clean_scope = _token(scope or "identity", "scope")
        return f"portal.resident.changed.{clean_id}.{clean_scope}"
    if clean_domain == "lineage":
        if scope == "runtime":
            return f"portal.lineage.runtime.{clean_id}"
        return f"portal.lineage.changed.{clean_id}"
    raise ValueError(f"unsupported notification domain: {clean_domain}")


def resource_projection_subject(adapter: object) -> str:
    """Notify Portal that one ResourceService projection partition changed."""

    clean_adapter = _token(adapter, "resource adapter")
    return f"portal.resource.changed.projection.{clean_adapter}"


def business_projection_subject(projection: object, target_id: object) -> str:
    """Address a service-owned business projection change for Portal."""

    clean_projection = _token(projection, "business projection")
    clean_target = _token(target_id, "projection target")
    return f"portal.projection.changed.{clean_projection}.{clean_target}"
