from __future__ import annotations

from management_common.feature_contributions import contribution
from management_common.portal.paths import path as portal_path

from pathlib import Path
from typing import Any

from .. import portal_chat_workspace_projection
from . import discussion_residents


PORTAL_ROOT = Path(__file__).resolve().parents[3]
PROJECTS_ROOT = (portal_path('projects'))


def _workspace_identity(
    actor: str,
    surface: str,
    workspace_key: str,
) -> dict[str, str]:
    return {
        "resident_scope": (
            f"surface-chat:{actor}:{surface}:{workspace_key}"
        ),
        "lineage_scope": f"surface-chat:{actor}:{surface}",
    }


def _context_for(
    surface: str,
    workspace_key: str,
    message: str,
    context: dict[str, Any] | None = None,
    *,
    include_prompt_context: bool = True,
    actor: str = "",
) -> dict[str, Any]:
    context = context if isinstance(context, dict) else {}
    if surface == "paper":
        context_for_paper = contribution("web.paper_workspace_context")
        if context_for_paper is None:
            raise ValueError(f"Unsupported discussion surface: {surface!r}")
        return context_for_paper(workspace_key, message, context,
                                 include_prompt_context=include_prompt_context, actor=actor)
    return {
        "title": str(context.get("title") or "Chat Workspace"),
        "subtitle": str(context.get("subtitle") or surface or "Chat"),
        "placeholder": str(context.get("placeholder") or "输入消息，Ctrl/⌘ + Enter 发送"),
        "empty_text": str(
            context.get("empty_text") or "围绕这个工作区开始对话。"
        ),
        "prompt_context": str(context.get("prompt_context") or ""),
    }


def _runtime_context(
    *,
    actor: str,
    surface: str,
    workspace_key: str,
    context: dict[str, Any],
) -> str:
    prompt_context = str(context.get("prompt_context") or "").strip()
    return (
        "You are serving a TFI Portal Chat Workspace.\n"
        f"- actor: {actor}\n"
        f"- surface: {surface}\n"
        f"- workspace_key: {workspace_key}\n\n"
        "The current workspace context below is authoritative for this turn.\n\n"
        f"{prompt_context or '(no additional workspace context)'}"
    )

def _cwd(context: dict[str, Any]) -> str:
    raw = str(context.get("working_directory") or "").strip()
    if not raw:
        return str(PORTAL_ROOT)
    path = Path(raw).expanduser().resolve(strict=False)
    projects_root = PROJECTS_ROOT.resolve(strict=False)
    if path.is_dir() and (path == projects_root or projects_root in path.parents):
        return str(path)
    return str(PORTAL_ROOT)


def _ensure(actor: str, surface: str, workspace_key: str, context: dict[str, Any], *, create: bool = True) -> dict:
    if surface == 'paper' and workspace_key.startswith('research:'):
        get_slot = contribution("web.paper_research_slot")
        if get_slot is None:
            raise ValueError(f"Unsupported discussion surface: {surface!r}")
        slot = get_slot(actor=actor, slot_id=workspace_key.removeprefix('research:'))
        if slot['state'] != 'bound':
            raise ValueError('Explicitly create the research Resident before sending')
        return {'resident_id': slot['resident_id'], 'lineage_id': slot['lineage_id']}
    identity = _workspace_identity(actor, surface, workspace_key)
    options = dict(actor=actor, **identity, title=str(context.get("title") or "Chat Workspace"),
                   backend="codex", cwd=_cwd(context),
                   metadata={"surface": surface, "workspace_key": workspace_key,
                             "project_id": str(context.get("project_id") or ""),
                             "paper_id": str(context.get("paper_id") or "")})
    return discussion_residents.resolve(surface=surface, create=create, **options)


def _project(
    actor: str,
    surface: str,
    workspace_key: str,
    context: dict[str, Any],
    *, create: bool = False,
) -> dict[str, Any]:
    identity = _ensure(actor, surface, workspace_key, context, create=create)
    resident_id = str(identity.get("resident_id") or "")
    composer = {
        "placeholder": str(context.get("placeholder") or "输入消息，Ctrl/⌘ + Enter 发送"),
        "meta": "Ctrl/⌘ + Enter 发送",
        "can_send": True,
        "can_stop": False,
        "can_attach": True,
        "refs_enabled": False,
        "history_scope": f"resident:{resident_id}" if resident_id else _workspace_identity(actor, surface, workspace_key)["resident_scope"],
    }
    contract = portal_chat_workspace_projection.contract(
        workspace_key=workspace_key,
        surface=surface,
        title=str(context.get("title") or "Chat Workspace"),
        subtitle=str(context.get("subtitle") or "Resident 会话"),
        target=portal_chat_workspace_projection.chat_target(
            target_kind="resident" if resident_id else "workspace",
            target_id=resident_id or workspace_key,
            lineage_id=str(identity.get("lineage_id") or ""),
        ),
        messages=[],
        runtime_details=[],
        runtime_live=False,
        composer=composer,
        actions={
            "runtime_settings": {
                "instruction": "UpdateResidentSettings",
                "arguments": {"resident_id": resident_id},
            }
        } if resident_id else {},
        capabilities=[
            "attachments",
            "images",
            "history",
            "refresh",
            "stop",
            "queue",
            "runtime_settings",
            "slash_commands",
        ] if resident_id else ["attachments", "images", "history"],
        extensions={},
        empty_text=str(
            context.get("empty_text") or "围绕这个工作区开始对话。"
        ),
        user_name=actor,
        assistant_name="Agent",
    )
    initial_context = {"context_text": _runtime_context(
        actor=actor, surface=surface, workspace_key=workspace_key, context=context)}
    if surface == 'paper' and workspace_key.startswith('research:'):
        material_index = contribution("web.paper_research_material_index")
        if material_index is None:
            raise ValueError(f"Unsupported discussion surface: {surface!r}")
        index = material_index(actor=actor, slot_id=workspace_key.removeprefix('research:'))
        initial_context = {'structured_reference': {'type': 'paper.research', 'version': 1,
            'slot_id': workspace_key.removeprefix('research:'), 'expected_principal': actor,
            'documents': index['documents']}}
    return {
        "resident_id": resident_id,
        "binding_state": "bound" if resident_id else "unbound",
        "lineage_id": str(identity.get("lineage_id") or ""),
        "initial_context": initial_context,
        "session": {
            "workspace_key": workspace_key,
            "surface": surface,
            "resident_id": resident_id,
            "title": str(context.get("title") or "Chat Workspace"),
        },
        "chat_workspace": contract,
    }


def get_workspace(
    actor: str,
    surface: str,
    workspace_key: str,
    context: dict[str, Any] | None = None,
    *, create: bool = False,
) -> dict[str, Any]:
    clean_actor = str(actor or "").strip()
    if not clean_actor:
        raise PermissionError("Authenticated discussion owner required")
    clean_surface = str(surface or "").strip() or "default"
    clean_key = str(workspace_key or "").strip() or "main"
    supplied = context if isinstance(context, dict) else {}
    # Session reads need display metadata; send preparation owns prompt context.
    display = _context_for(
        clean_surface,
        clean_key,
        str(supplied.get("query") or ""),
        supplied,
        include_prompt_context=create, actor=clean_actor,
    )
    return _project(
        clean_actor,
        clean_surface,
        clean_key,
        {**supplied, **display}, create=create,
    )


def prepare_workspace(actor: str, payload: dict[str, Any]) -> dict[str, Any]:
    if not str(payload.get("message") or "").strip():
        raise ValueError("message required before preparing a discussion")
    reader_preview = payload.get('read_only') is True and str(payload.get('workspace_key') or '').startswith(('paper-reader:', 'paper:paper_', 'research:')) and payload.get('surface') == 'paper'
    return get_workspace(actor, str(payload.get("surface") or ""), str(payload.get("workspace_key") or ""),
                         payload.get("context") or {}, create=not reader_preview)
