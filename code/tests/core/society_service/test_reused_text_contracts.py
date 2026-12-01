"""Content extraction at the native entrypoints.

:module: platform.core
"""
import pytest

from knowledge_board_lan import knowledge_source
from management_portal.society_service.resident import domain_common, mailbox, protocol
from skill_board_lan import skill_backend


@pytest.mark.parametrize(("body", "heading"), [
    ("\n Prose first\n   #  中文标题  \n## section", "中文标题"),
    ("\n## section\n# Later title", ""),
    ("#   \n# Later title", ""),
    ("text without a heading", ""),
])
def test_knowledge_and_skill_title_use_the_same_first_heading_with_own_fallback(tmp_path, body, heading):
    knowledge = tmp_path / "20261130__decision__Canonical Title__decision_0123456789ab.md"
    knowledge.write_text("---\nkb_id: decision_0123456789ab\ntype: decision\n---\n" + body, encoding="utf-8")
    skill = tmp_path / "SKILL.md"
    skill.write_text("---\nkb_id: skill_0123456789ab\nname: Skill fallback\n---\n" + body, encoding="utf-8")

    item = knowledge_source._read_kb_file(
        str(knowledge), "Demo", {"decision"}, {}, entry_root=tmp_path, entry_files=[knowledge],
    )
    record = skill_backend._build_item(
        root=tmp_path, primary_path=skill, files=[skill], project="Demo", source="project",
        source_label="Demo",
    )
    assert item["title"] == (heading or "Canonical Title")
    assert record["title"] == (heading or "Skill fallback")


@pytest.mark.parametrize(("parts", "expected"), [
    ([{"type": "text", "text": " 甲  "}, {"type": "file", "text": "private attachment"},
      {"type": "text", "text": ""}, None, {"type": "text", "text": "乙 "}], "甲  \n\n乙"),
    ([{"type": "file", "text": "attachment name"}, {"type": "text", "text": "  \t"}], ""),
    (None, ""),
    ([{"type": "text", "text": "长" * 402}], "长" * 402),
])
def test_resident_text_keeps_mailbox_and_round_display_contracts(parts, expected):
    message = {"content_parts": parts, "message_id": "fixture", "author_id": "member",
               "created_at": "2026-11-30T00:00:00Z"}
    assert domain_common.protocol_message_text(message) == expected
    prompt = mailbox._member_prompt(1, {}, message)
    assert prompt.split("\n", 1)[1] == expected
    assert mailbox._member_prompt(1, {"message": "override"}, message).endswith("\noverride")
    assert protocol._opening(message) == (expected[:400] + "…" if len(expected) > 400 else expected)
