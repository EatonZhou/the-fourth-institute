"""A Resident's runtime settings: model, reasoning effort, speed, permissions and collaboration mode.

The settings model every Provider shares: normalizing stored or requested
values, merging updates, the permission presets and who set them last.
The Agent Harness configuration it carries is normalized by
``harness_settings``.
"""
from __future__ import annotations

from management_common.text_values import stripped_text
from management_portal.execution.accounts.selection_contract import QUOTA_SETTINGS, quota_updates

from typing import Any
from ..harness.settings import boolean_setting, normalize_agent_harness_settings


EFFORTS = ("none", "minimal", "low", "medium", "high", "xhigh", "max", "ultra")


DERIVED_PERMISSION_FIELDS = ("permissions", "approvals_reviewer", "approval_policy", "sandbox", "sandbox_explicit", "profile")


PERMISSION_PRESETS = (
    {
        "id": "read-only", "label": "Read Only", "permission_profile": ":read-only",
        "sandbox": "read-only", "approval_policy": "on-request", "approvals_reviewer": "",
        "description": "Explicit read-only Codex execution.",
    },
    {
        "id": "ask",
        "label": "Ask for permissions",
        "permission_profile": ":workspace",
        "sandbox": "workspace-write",
        "approval_policy": "on-request",
        "approvals_reviewer": "user",
        "description": "Codex can read and edit files in the current workspace, and run commands. Approval is required to access the internet or edit other files.",
    },
    {
        "id": "auto-review",
        "label": "Auto-review",
        "permission_profile": ":workspace",
        "sandbox": "workspace-write",
        "approval_policy": "on-request",
        "approvals_reviewer": "auto_review",
        "description": "Same workspace-write permissions as Ask for permissions, but eligible on-request approvals are routed through the auto-reviewer subagent.",
    },
    {
        "id": "full-access",
        "label": "Full Access",
        "permission_profile": ":danger-full-access",
        "sandbox": "danger-full-access",
        "approval_policy": "never",
        "approvals_reviewer": "user",
        "description": "Codex can edit files outside this workspace and access the internet without asking for approval. Exercise caution when using.",
    },
)

# Restricted presets other Providers declare in their permission_labels. They
# carry no Codex permission fields; the Provider maps the id to its own mode.
NATIVE_PERMISSION_PRESETS = frozenset({"restricted", "manual", "portal-tools-only"})
# Each Provider's restricted tier under its own name.
RESTRICTED_PERMISSION_PRESETS = NATIVE_PERMISSION_PRESETS | {"ask"}


def carried_permission_preset(preset: object, presets: list[str]) -> str:
    """The preset a session of another Provider keeps: the same id, or the target's restricted tier for a restricted one."""
    text = str(preset or "")
    if text in presets:
        return text
    if text in RESTRICTED_PERMISSION_PRESETS:
        return next((item for item in presets if item in RESTRICTED_PERMISSION_PRESETS), "")
    return ""


def now_settings(
    *,
    backend: str,
    model: str = "",
    reasoning_effort: str = "",
    sandbox: str = "",
    service_tier: str = "",
    permissions: str = "",
    approvals_reviewer: str = "",
    approval_policy: str = "",
    permission_preset: str = "",
) -> dict[str, Any]:
    return normalize_settings({
        "model": model,
        "reasoning_effort": reasoning_effort,
        "sandbox": sandbox,
        "service_tier": service_tier,
        "permissions": permissions,
        "approvals_reviewer": approvals_reviewer,
        "approval_policy": approval_policy,
        "permission_preset": permission_preset or _permission_preset_id({"permissions": permissions, "sandbox": sandbox,
            "approvals_reviewer": approvals_reviewer, "approval_policy": approval_policy}),
    }, backend=backend)


QUEUE_SETTINGS = ("auto_merge", "auto_inject")


def queue_updates(data):
    result = {}
    for key in QUEUE_SETTINGS:
        if key in data:
            if type(data[key]) is not bool:
                raise ValueError(f"{key} must be a boolean")
            result[key] = data[key]
    return result


def normalize_settings(raw: object, *, backend: str = "") -> dict[str, Any]:
    data = raw if isinstance(raw, dict) else {}
    model = _clean_model(data.get("model") or "")
    effort = _clean_effort(data.get("reasoning_effort") or "")
    service_tier = _clean_service_tier(data.get("service_tier") or "")
    collaboration_mode = _clean_collaboration_mode(data.get("collaboration_mode") or "")
    preset = data.get("permission_preset", "")
    if not isinstance(preset, str) or (preset and preset not in NATIVE_PERMISSION_PRESETS and not any(
        entry["id"] == preset for entry in PERMISSION_PRESETS
    )):
        raise ValueError("Unknown permission preset")
    if any(data.get(key) for key in DERIVED_PERMISSION_FIELDS):
        effective = _apply_permission_preset({}, preset)
        if any(data.get(key) and data[key] != effective.get(key) for key in DERIVED_PERMISSION_FIELDS):
            raise ValueError("Permission fields conflict with the Resident permission preset")
    out: dict[str, Any] = {
        "model": model,
        "reasoning_effort": effort,
        "service_tier": service_tier,
        "collaboration_mode": collaboration_mode,
        "permission_preset": preset,
    }
    updated_at = str(data.get("updated_at") or "").strip()
    if updated_at:
        out["updated_at"] = updated_at
    updated_by = str(data.get("updated_by") or "").strip()
    if updated_by:
        out["updated_by"] = updated_by
    authority = _clean_runtime_authority(data.get("runtime_settings_authority") or "")
    if authority:
        out["runtime_settings_authority"] = authority
    authority_at = str(data.get("runtime_settings_authority_at") or "").strip()
    if authority_at:
        out["runtime_settings_authority_at"] = authority_at
    authority_by = str(data.get("runtime_settings_authority_by") or "").strip()
    if authority_by:
        out["runtime_settings_authority_by"] = authority_by
    if "allow_subagents" in data:
        out["allow_subagents"] = boolean_setting(data["allow_subagents"], default=False)
    if "allow_request_permission" in data:
        out["allow_request_permission"] = boolean_setting(data["allow_request_permission"], default=True)
    out.update(quota_updates(data))
    out.update(queue_updates(data))
    if "account_selection" in data:
        from ..accounts.selection import mode
        out["account_selection"] = mode(data["account_selection"])
    if data.get("prompt_injection") is not None:
        from management_portal.execution.prompt import prompt_injection
        out["prompt_injection"] = prompt_injection.normalize(data["prompt_injection"])
    if "capability_config" in data:
        from .capability_settings import normalize_capability_config
        out["capability_config"] = normalize_capability_config(data["capability_config"])
    from .configuration import normalize_configuration_settings
    out.update(normalize_configuration_settings(data, backend))
    raw_harness = data.get("agent_harness")
    out["agent_harness"] = normalize_agent_harness_settings(raw_harness)
    return out


def merge_settings(base: object, updates: object, *, actor: str = "", updated_at: str = "", backend: str = "") -> dict[str, Any]:
    merged = normalize_settings(base, backend=backend)
    raw_updates = updates if isinstance(updates, dict) else {}
    combined = {**merged, **raw_updates}
    raw_harness_key = "agent_harness" if "agent_harness" in raw_updates else ""
    if raw_harness_key:
        current_harness = normalize_agent_harness_settings(
            merged.get("agent_harness")
        )
        harness_updates = raw_updates.get(raw_harness_key)
        harness_updates = harness_updates if isinstance(harness_updates, dict) else {}
        current_features = current_harness.get("features")
        current_features = current_features if isinstance(current_features, dict) else {}
        update_features = harness_updates.get("features")
        update_features = update_features if isinstance(update_features, dict) else {}
        merged_features = dict(current_features)
        for feature_id, feature_updates in update_features.items():
            if not isinstance(feature_updates, dict):
                continue
            current_feature = merged_features.get(feature_id)
            current_feature = current_feature if isinstance(current_feature, dict) else {}
            merged_features[feature_id] = {
                **current_feature,
                **feature_updates,
            }
        combined["agent_harness"] = {
            **current_harness,
            **harness_updates,
            "features": merged_features,
        }
    clean_updates = normalize_settings(combined, backend=backend)
    for key in (
        "model",
        "reasoning_effort",
        "service_tier",
        "collaboration_mode",
        "permission_preset",
        "runtime_settings_authority",
        "runtime_settings_authority_at",
        "runtime_settings_authority_by",
        "prompt_injection",
        "capability_config",
        "allow_subagents",
        "allow_request_permission",
        "agent_harness",
        "prompt_context",
        "backend_options",
        "account_selection",
        *QUOTA_SETTINGS,
        *QUEUE_SETTINGS,
    ):
        if key in clean_updates:
            merged[key] = clean_updates[key]
    if actor:
        merged["updated_by"] = str(actor)
    if updated_at:
        merged["updated_at"] = str(updated_at)
    return merged


def mark_portal_manual_authority(settings: object, *, actor: str = "", updated_at: str = "", backend: str = "") -> dict[str, Any]:
    data = normalize_settings(settings, backend=backend)
    data["runtime_settings_authority"] = "portal_manual"
    if actor:
        data["runtime_settings_authority_by"] = str(actor)
    if updated_at:
        data["runtime_settings_authority_at"] = str(updated_at)
    return data


def effective_settings(settings: object, *, backend: str = "") -> dict[str, Any]:
    """Portable Resident settings for inheritance, before Provider option assembly."""
    return normalize_settings(settings, backend=backend)


def with_permission_preset(data: dict[str, Any]) -> dict[str, Any]:
    preset_id = str(data.get("permission_preset") or "").strip()
    return _apply_permission_preset(data, preset_id) if preset_id else data


def _clean_model(value: object) -> str:
    text = stripped_text(value)
    if not text or len(text) > 120:
        return ""
    return text if all(ch.isalnum() or ch in "._:/@+-" for ch in text) else ""


def _clean_effort(value: object) -> str:
    text = stripped_text(value).lower()
    return text if text in EFFORTS else ""


def _clean_service_tier(value: object) -> str:
    text = stripped_text(value).lower()
    if text in {"", "none", "null"}:
        return ""
    if len(text) > 80:
        return ""
    return text if all(ch.isalnum() or ch in "._:/@+-" for ch in text) else ""


def _clean_collaboration_mode(value: object) -> str:
    text = stripped_text(value).casefold().replace("_", "-")
    aliases = {
        "": "default",
        "off": "default",
        "normal": "default",
        "on": "plan",
    }
    text = aliases.get(text, text)
    return text if text in {"default", "plan"} else "default"


def _clean_runtime_authority(value: object) -> str:
    text = stripped_text(value).lower().replace("-", "_")
    return text if text in {"portal_manual"} else ""


def _permission_preset(value: object) -> dict[str, str] | None:
    text = stripped_text(value).lower().replace("_", "-")
    aliases = {
        "workspace": "ask",
        ":workspace": "ask",
        "ask-permissions": "ask",
        "ask-for-permissions": "ask",
        "askforpermissions": "ask",
        "auto": "auto-review",
        "auto-review": "auto-review",
        "auto-reviewer": "auto-review",
        "autoreview": "auto-review",
        "full": "full-access",
        "full-access": "full-access",
        "danger": "full-access",
        "danger-full-access": "full-access",
        ":danger-full-access": "full-access",
        ":danger-no-sandbox": "full-access",
    }
    target = aliases.get(text, text)
    for preset in PERMISSION_PRESETS:
        if preset["id"] == target:
            return preset
    return None


def _native_permission_preset(value: object) -> str:
    text = stripped_text(value).lower().replace("_", "-")
    return text if text in NATIVE_PERMISSION_PRESETS else ""


def _apply_permission_preset(settings: dict[str, Any], preset_id: object) -> dict[str, Any]:
    preset = _permission_preset(preset_id)
    out = dict(settings)
    native = _native_permission_preset(preset_id)
    if native:
        out.update({
            "permissions": "", "approvals_reviewer": "", "approval_policy": "",
            "sandbox": "", "sandbox_explicit": False,
            "profile": f"permissions:{native}", "permission_preset": native,
        })
        return out
    if not preset:
        return out
    out.update({
        "permissions": preset["permission_profile"],
        "approvals_reviewer": preset["approvals_reviewer"],
        "approval_policy": preset["approval_policy"],
        "sandbox": preset["sandbox"],
        "sandbox_explicit": True,
        "profile": f"permissions:{preset['id']}",
        "permission_preset": preset["id"],
    })
    return out


def _permission_preset_id(settings: dict[str, Any]) -> str:
    explicit_preset = _permission_preset(settings.get("permission_preset") or "")
    if explicit_preset:
        return explicit_preset["id"]
    native = _native_permission_preset(settings.get("permission_preset") or "")
    if native:
        return native
    profile = str(settings.get("permissions") or "").strip()
    reviewer = str(settings.get("approvals_reviewer") or "").strip().lower()
    approval_policy = str(settings.get("approval_policy") or "").strip().lower()
    sandbox = str(settings.get("sandbox") or "").strip()
    explicit = str(settings.get("profile") or "")
    if explicit.startswith("permissions:"):
        preset = _permission_preset(explicit.split(":", 1)[1])
        if preset:
            return preset["id"]
        native = _native_permission_preset(explicit.split(":", 1)[1])
        if native:
            return native
    if profile == ":read-only" or sandbox == "read-only":
        return "read-only"
    if profile in {":danger-full-access", ":danger-no-sandbox"}:
        return "full-access"
    if sandbox == "danger-full-access":
        return "full-access"
    if profile == ":workspace" and reviewer == "auto_review" and approval_policy in {"", "on-request"}:
        return "auto-review"
    if profile == ":workspace" and reviewer in {"", "user"} and approval_policy in {"", "on-request"}:
        return "ask"
    return ""
