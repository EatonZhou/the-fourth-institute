"""Version stamping for the current Knowledge document."""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone

from knowledge_board_lan.knowledge_source import (
    _FRONT_MATTER_PATTERN,
    _version_principal,
    _version_timestamp,
    _yaml_front_matter,
)

def replace_knowledge_body(previous_text: str, body: str) -> str:
    """Keep the current metadata verbatim; only version stamping may change it."""
    match = _FRONT_MATTER_PATTERN.match(previous_text)
    if not match or not _yaml_front_matter(previous_text):
        raise ValueError("Knowledge body update requires valid YAML metadata")
    prefix = previous_text[:match.end()]
    if not prefix.endswith("\n"):
        prefix += "\r\n" if "\r\n" in prefix else "\n"
    return prefix + body

def _principal_from_actor(actor: str) -> dict[str, str]:
    clean_actor = str(actor or "").strip()
    if clean_actor.startswith(("resident_", "agent_", "Agent_")):
        return {"user": "", "agent": clean_actor}
    return {"user": clean_actor, "agent": ""}


def _yaml_scalar(value: object) -> str:
    return json.dumps(str(value or ""), ensure_ascii=False)


def _replace_frontmatter_block(
    md_text: str,
    key: str,
    replacement: list[str],
) -> str:
    text = str(md_text or "")
    match = re.match(
        r"^(\ufeff?---\r?\n)([\s\S]*?)(\r?\n---(?:\r?\n|$))([\s\S]*)$",
        text,
    )
    if not match:
        return text
    newline = "\r\n" if "\r\n" in match.group(1) else "\n"
    lines = match.group(2).splitlines()
    start = next(
        (
            index
            for index, line in enumerate(lines)
            if re.match(rf"^{re.escape(key)}\s*:", line)
        ),
        None,
    )
    if start is not None:
        end = start + 1
        while end < len(lines) and (
            not lines[end].strip()
            or lines[end].startswith((" ", "\t"))
        ):
            end += 1
        del lines[start:end]
        insert_at = start
    else:
        insert_at = next(
            (
                index + 1
                for index, line in enumerate(lines)
                if re.match(r"^created_at\s*:", line)
            ),
            len(lines),
        )
    lines[insert_at:insert_at] = replacement
    frontmatter = newline.join(lines)
    return (
        match.group(1)
        + frontmatter
        + match.group(3)
        + match.group(4)
    )


def stamp_knowledge_version(
    md_text: str,
    *,
    actor: str = "",
    user: str = "",
    agent: str = "",
    previous_text: str = "",
    creating: bool = False,
    now: str = "",
) -> str:
    """Create or advance the canonical version block in Knowledge Markdown."""

    text = str(md_text or "")
    previous = str(previous_text or "")
    previous_meta = _yaml_front_matter(previous)
    previous_version = (
        previous_meta.get("version")
        if isinstance(previous_meta.get("version"), dict)
        else {}
    )
    current_meta = _yaml_front_matter(text)
    if not current_meta:
        if previous_version:
            raise ValueError(
                "Versioned Knowledge updates require complete Markdown with YAML metadata"
            )
        return text
    current_version = (
        current_meta.get("version")
        if isinstance(current_meta.get("version"), dict)
        else {}
    )
    source_version = previous_version or current_version
    recorded = bool(previous_version)
    try:
        previous_number = max(
            1,
            int(source_version.get("number") or 1),
        )
    except (TypeError, ValueError):
        previous_number = 1
    number = 1 if creating or not recorded else previous_number + 1
    changed_at = str(now or "").strip() or datetime.now(
        timezone.utc
    ).isoformat(timespec="seconds").replace("+00:00", "Z")
    principal = {
        **_principal_from_actor(actor),
        **{
            key: value
            for key, value in {
                "user": str(user or "").strip(),
                "agent": str(agent or "").strip(),
            }.items()
            if value
        },
    }
    created_by = (
        _version_principal(source_version.get("created_by"))
        if source_version
        else (principal if creating else {"user": "", "agent": ""})
    )
    created_at = _version_timestamp(
        source_version.get("created_at")
        or previous_meta.get("created_at")
        or current_meta.get("created_at")
        or changed_at
    )
    block = [
        "version:",
        f"  number: {number}",
        f"  created_at: {_yaml_scalar(created_at)}",
        "  created_by:",
        f"    user: {_yaml_scalar(created_by['user'])}",
        f"    agent: {_yaml_scalar(created_by['agent'])}",
        f"  updated_at: {_yaml_scalar(changed_at)}",
        "  updated_by:",
        f"    user: {_yaml_scalar(principal['user'])}",
        f"    agent: {_yaml_scalar(principal['agent'])}",
    ]
    return _replace_frontmatter_block(text, "version", block)
