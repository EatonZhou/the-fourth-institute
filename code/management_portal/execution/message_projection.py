"""Portal's message envelope and Chat read policy.

Segments own content. Message metadata only describes its authorship, delivery
and attachments; it must never carry a second copy of the text or a display
decision. Consumers are free to apply a different read policy.
"""
from __future__ import annotations

from collections.abc import Mapping
from html import escape
import json
from pathlib import PurePosixPath
import re
from typing import Any
from xml.etree import ElementTree


OPEN = "<user-message>\n"
CLOSE = "\n</user-message>"
QUOTE_TAG = "quoted-message"
IMAGE_ONLY_INPUT = "[图片]"


def quote_block(quote: Mapping[str, Any], *, author_title: str = "") -> str:
    """The model-input envelope for an accepted message quote."""
    attributes = [f'author="{escape(str(quote.get("author_id") or ""))}"']
    if author_title:
        attributes.append(f'author_title="{escape(author_title)}"')
    if quote.get("message_id"):
        attributes.append(f'message_id="{escape(str(quote["message_id"]))}"')
    excerpt = str(quote.get("text") or "").replace(f"</{QUOTE_TAG}>", f"<\\/{QUOTE_TAG}>")
    return f"<{QUOTE_TAG} {' '.join(attributes)}>\n{excerpt}\n</{QUOTE_TAG}>"


def _unwrap_quote(text: str, quote: Mapping[str, Any]) -> str:
    header, separator, _ = text.partition(">\n")
    if not separator or not header.startswith(f"<{QUOTE_TAG} "):
        return text
    try:
        element = ElementTree.fromstring(header + f"></{QUOTE_TAG}>")
    except ElementTree.ParseError:
        return text
    prefix = quote_block(quote, author_title=element.get("author_title", "")) + "\n\n"
    return text[len(prefix):] if text.startswith(prefix) else text


def _unwrap_file_references(text: str, templates: list[Mapping[str, Any]], original_length: int | None) -> str:
    """Read historical captures made before inline file substitution.

    File paths are added for the model's tools, while Chat already has the
    ordered file parts. Match every annotation to an accepted attachment;
    changed text, literal markers and unrelated paths must remain visible.
    """
    if original_length is None or len(text) <= original_length:
        return text
    body, suffix = text[:original_length], text[original_length:]
    if not suffix.startswith("\n\n[file: "):
        return text
    files = [part for part in templates if part.get("type") == "file"]
    for reference in suffix[2:].split("\n\n"):
        if not reference.startswith("[file: ") or not reference.endswith("]") or reference in body:
            return text
        source = reference[len("[file: "):-1]
        path = PurePosixPath(source)
        matched = next((part for part in files if (
            source and source == (part.get("source") or part.get("path") or part.get("url"))
        ) or (
            part.get("upload_id") and path.parent.name == part["upload_id"]
            and (not part.get("name") or path.name == part["name"])
        )), None)
        if matched is None:
            return text
        files.remove(matched)
    return body


def file_reference_source(part: Mapping[str, Any]) -> str:
    return str(part.get("upload_id") or part.get("source") or part.get("path") or part.get("url") or "").strip()


def inline_message_text(parts, file_sources: Mapping[str, str] | None = None) -> str:
    """Serialize authored nodes once; text (including literal markers) is opaque."""
    sources = file_sources or {}
    chunks = []
    for part in parts:
        if part.get("type") == "text":
            chunks.append(str(part.get("text") or ""))
        elif part.get("type") == "file":
            reference = file_reference_source(part)
            chunks.append(f"[file: {sources.get(reference, reference)}]")
        elif part.get("type") == "turn_review":
            chunks.append("审查指定轮次的修改快照")
    return "".join(chunks)


def _recorded_parts(text: str, facts: Mapping[str, Any]) -> list[dict[str, Any]] | None:
    """Use positions and resolved identities recorded at admission, never basenames."""
    parts, offset = [], 0
    sources = facts.get("file_references") or {}
    for part in facts["parts"]:
        kind = part.get("type")
        if kind == "text":
            end = offset + part["length"]
            parts.append({"type": "text", "text": text[offset:end]})
            offset = end
        elif kind == "file":
            reference = file_reference_source(part)
            resolved = sources.get(reference, reference)
            for source in dict.fromkeys((reference, resolved)):
                marker = f"[file: {source}]"
                if text.startswith(marker, offset):
                    projected = dict(part)
                    if source != reference:
                        projected["source"] = source
                    parts.append(projected)
                    offset += len(marker)
                    break
            else:
                return None
        else:
            parts.append(dict(part))
            if kind == "turn_review":
                marker = "审查指定轮次的修改快照"
                if not text.startswith(marker, offset):
                    return None
                offset += len(marker)
    # Intake supplies a nonempty model prompt for a bare image. Only an
    # envelope with zero recorded text can consume it as a placeholder.
    if offset == 0 and text == IMAGE_ONLY_INPUT and any(part["type"] == "image" for part in parts):
        return parts
    return parts if offset == len(text) else None


def _inline_parts(text: str, templates: list[Mapping[str, Any]]) -> list[dict[str, Any]] | None:
    """Read the same ordered document captured by intake, without a second body."""
    parts, offset = [], 0
    for part in templates:
        if part.get("type") == "text":
            if "length" not in part:
                return None
            end = offset + part["length"]
            parts.append({"type": "text", "text": text[offset:end]})
            offset = end
        elif part.get("type") == "file":
            marker = re.match(r"\[file: ([^\]\r\n]+)\]", text[offset:])
            if not marker:
                return None
            source = marker.group(1)
            path = PurePosixPath(source)
            if not (source == (part.get("source") or part.get("path") or part.get("url")) or (
                part.get("upload_id") and (source == part["upload_id"] or (
                    path.parent.name == part["upload_id"] and (not part.get("name") or path.name in {part["name"], "payload"})
                ))
            )):
                return None
            projected = dict(part)
            if source != file_reference_source(part):
                projected["source"] = source
            parts.append(projected)
            offset += len(marker.group(0))
        else:
            parts.append(dict(part))
    return parts if offset == len(text) else None


def provider_agent_message_phase(item: Mapping[str, Any]) -> str:
    if item.get("delivery") == "async" or item.get("questions"):
        return "async"
    return str(item.get("phase") or "").strip()


def model_message_id(execution_id: str, item_id: str) -> str:
    from management_common.message_identity import derived_message_identity
    if not item_id.strip():
        raise ValueError("Model messages require a Provider item identity")
    return derived_message_identity("resident-execution-message", execution_id, "provider:" + item_id)


def wrap_message(content: str) -> str:
    return OPEN + content + CLOSE


def unwrap_message(content: object) -> str:
    """Remove one complete envelope, preserving its body's exact bytes.

    Provider prompts may have Portal context outside the envelope. Ambiguous,
    damaged or absent envelopes return the complete current text unchanged.
    """
    text = str(content or "")
    if text.startswith(OPEN) and text.endswith(CLOSE):
        return text[len(OPEN):-len(CLOSE)]
    if text.count(OPEN) == 1 and text.count(CLOSE) == 1:
        start = text.index(OPEN) + len(OPEN)
        end = text.index(CLOSE)
        if start <= end:
            return text[start:end]
    return text


def message_facts(message: Mapping[str, Any], *, file_references=None) -> dict[str, Any]:
    facts = {key: value for key, value in message.items()
             if key not in {"content_parts", "segment_id", "usage", "provider_response"}}
    # Attachments retain their order relative to text without storing that text.
    facts["parts"] = [
        {"type": "text", "length": len(str(part.get("text") or ""))} if part.get("type") == "text" else dict(part)
        for part in message.get("content_parts", ()) if isinstance(part, Mapping)
    ]
    if message.get("role") == "user":
        facts["parts_encoding"] = "inline-v1"
        if file_references:
            facts["file_references"] = dict(file_references)
    return facts


def content_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, Mapping):
        parts = content.get("content")
        if isinstance(parts, list):
            return "\n".join(str(part.get("text", "")) for part in parts
                             if isinstance(part, Mapping) and part.get("type") in {"input_text", "text"})
    return str(content or "")


# Unicode White_Space, C0 information separators and BOM, for card display only.
_CARD_CONTENT = re.compile(r"[^\s\ufeff]").search
_CARD_START = re.compile(r"[\ue000-\uf8ff]|(?i:<packet>)")
# Newlines inside an envelope belong to its JSON. The standard terminator
# also lets paths contain private-use glyphs outside the protocol alphabet.
_CARD_TOKEN = re.compile(
    r"(`+)[^\n]*?\1|\n|[\ue000-\uf8ff](genui|visualize)"
    r"(?:\ue202(?P<payload>[^\ue200-\ue202]*)\ue201"
    # An interrupted object can span several JSON lines. Don't take the
    # paragraph after the closing brace or a line of ordinary prose with it.
    r'|\ue202(?P<cut>(?:[^}\n\ue200-\ue202]*\n(?=[ \t\r]*["{}:,\n]))*[^\n\ue200-\ue202]*)'
    r"|[\ue000-\uf8ff](?P<legacy>[^\ue000-\uf8ff]*)[\ue000-\uf8ff])"
    r"|(?P<packet>(?i:<packet>))"
)
_FENCE = re.compile(r" {0,3}(`{3,}|~{3,})(.*)$")


_CARD_FALLBACKS = {
    "automation": "此处无法显示自动化卡片。", "card": "此处无法显示这张卡片。",
    "visualize": "预览", "packet": "内部协作消息",
}


def _reject_nonfinite(token: str):
    # Match JSON.parse in the legacy and streaming display paths.
    raise ValueError(token)


def _card_kind(payload: str) -> str:
    try:
        data = json.loads(payload, parse_constant=_reject_nonfinite)
    except (ValueError, RecursionError):
        return ""
    if not isinstance(data, dict):
        return ""
    automation = data.get("display_automation")
    if isinstance(automation, dict) and isinstance(automation.get("automation_id"), str) and automation["automation_id"]:
        return "automation"
    if len(data) != 1:
        return ""
    kind, fields = next(iter(data.items()))
    if not kind.startswith("display_") or not isinstance(fields, dict) or not fields:
        return ""
    if all(key.endswith("_id") and isinstance(value, str) and value for key, value in fields.items()):
        return "card"
    return ""


_PACKET_JSON = json.JSONDecoder(parse_constant=_reject_nonfinite)
_PACKET_BODY = re.compile(r"\s*(?=\{)")
_PACKET_END = re.compile(r"\s*(?i:</packet>|\Z)")


def _packet_end(text: str, start: int) -> int | None:
    """Recognize named Resident output for display only. JSON strings may contain tags."""
    body = _PACKET_BODY.match(text, start)
    if not body:
        return None
    try:
        packet, end = _PACKET_JSON.raw_decode(text, body.end())
    except (ValueError, RecursionError):
        return None
    if not isinstance(packet.get("key"), str) or not packet["key"].strip():
        return None
    message = packet.get("message")
    if not isinstance(message, dict) or not (
        isinstance(message.get("text"), str) or isinstance(message.get("data"), dict)
        or isinstance(message.get("content_parts"), list)
    ):
        return None
    # The routing protocol permits the last closing tag to be omitted at EOF.
    closing = _PACKET_END.match(text, end)
    return closing.end() if closing else None


def _project_agent_text(text: str) -> dict | None:
    """Keep Unicode code point ranges, never duplicate the reply in metadata."""
    spans = []
    previews = []
    fallback = fence = ""
    base = 0
    had_line = False
    while base <= len(text):
        end = text.find("\n", base)
        if end < 0:
            end = len(text)
        marker = _FENCE.match(text, base, end)
        cursor = base
        kept = []
        if fence or marker:
            if not fence:
                fence = marker[1]
            elif marker and marker[1].startswith(fence) and not _CARD_CONTENT(marker[2]):
                fence = ""
        else:
            position = base
            while match := _CARD_TOKEN.search(text, position):
                position = match.end()
                if match[0] == "\n":
                    end = match.start()
                    break
                if match[1]:
                    continue
                if match["packet"]:
                    packet_end = _packet_end(text, position)
                    if packet_end is not None:
                        kept.append((cursor, match.start()))
                        position = cursor = packet_end
                        fallback = "packet"
                    continue
                payload = "payload" if match["payload"] is not None else "legacy"
                if match[2] == "visualize":
                    # A cut-off path cannot provide a link. Keep later lines.
                    if match["cut"] is None:
                        previews.append(list(match.span(payload)))
                    fallback = "visualize"
                elif match["cut"] is None and (kind := _card_kind(match[payload])):
                    fallback = kind
                else:
                    continue
                kept.append((cursor, match.start()))
                cursor = match.end()
            else:
                end = len(text)
        kept.append((cursor, end))
        if cursor == base or any(_CARD_CONTENT(text, a, b) for a, b in kept):
            # Keep one original LF even across omitted cards.
            if had_line:
                spans.append((base - 1, base))
            spans.extend((a, b) for a, b in kept if b > a)
            had_line = True
        base = end + 1
    if not fallback:
        return None
    extra = {"visualizations": previews} if previews else {}
    if not any(_CARD_CONTENT(text, a, b) for a, b in spans):
        return {"fallback": fallback, **extra}
    compact = []
    for a, b in spans:
        if compact and compact[-1][1] == a:
            compact[-1][1] = b
        else:
            compact.append([a, b])
    return {"keep": compact, **extra}


def chat_text_projection(parts, role):
    """None skips projection. An empty list explicitly preserves literal markers."""
    if role not in ("agent", "assistant"):
        return None
    replacements = []
    has_marker = False
    index = 0
    while index < len(parts):
        part = parts[index]
        if not isinstance(part, Mapping) or part.get("type") != "text":
            index += 1
            continue
        start = index
        while index < len(parts) and isinstance(parts[index], Mapping) and parts[index].get("type") == "text":
            index += 1
        raw = (str(part.get("text") or "") if index == start + 1
               else "".join(str(p.get("text") or "") for p in parts[start:index]))
        if not _CARD_START.search(raw):
            continue
        has_marker = True
        display = _project_agent_text(raw)
        if display:
            replacements.append({"start": start, "end": index, **display})
    return replacements if has_marker else None


def readable_chat_parts(parts, role):
    replacements = chat_text_projection(parts, role)
    if not replacements:
        return parts
    result = []
    cursor = 0
    for run in replacements:
        start = run["start"]
        result.extend(parts[cursor:start])
        if "fallback" in run:
            text = _CARD_FALLBACKS[run["fallback"]]
        else:
            raw = "".join(str(p.get("text") or "") for p in parts[start:run["end"]])
            text = "".join(raw[a:b] for a, b in run["keep"])
        result.append({**parts[start], "text": text})
        cursor = run["end"]
    result.extend(parts[cursor:])
    return result


def chat_text_matches(parts, needle: str, *, role: str) -> bool:
    """Case-fold only visible text, never quote metadata, file names or cards."""
    return needle in "\n".join(
        str(part.get("text") or "") for part in readable_chat_parts(parts, role)
        if isinstance(part, Mapping) and part.get("type") == "text"
    ).casefold()


def chat_search_key(message):
    return str(message["created_at"] or ""), str(message["message_id"] or "").strip()


def chat_neighbors(messages, index):
    return {
        "previous_message_id": messages[index - 1]["message_id"] if index else "",
        "next_message_id": messages[index + 1]["message_id"] if index + 1 < len(messages) else "",
    }


def chat_display_parts(message):
    """Decode question fences before either searching or displaying stored Chat."""
    parts = message["content_parts"]
    if message.get("role") == "agent":
        from management_common.async_questions import decode_question_content
        return decode_question_content(parts, str(message.get("author_id") or ""), message["message_id"])
    return parts


def project_message(segment_id: object, facts: Mapping[str, Any], content: Any) -> dict[str, Any]:
    message = {key: value for key, value in facts.items() if key not in {"parts", "parts_encoding", "file_references"}}
    text = content_text(content)
    if facts.get("role") == "user" or facts.get("harness_input"):
        text = unwrap_message(text)
    if facts.get("role") == "user" and facts.get("parts_encoding") == "inline-v1":
        inline = _recorded_parts(text, facts)
        quote = facts.get("quote")
        if inline is None and isinstance(quote, Mapping) and quote:
            inline = _recorded_parts(_unwrap_quote(text, quote), facts)
        # A transformation that no longer preserves the recorded boundaries is
        # shown as its current text. Never append stale file cards to that text.
        parts = inline if inline is not None else [{"type": "text", "text": text}]
        if inline is None:
            parts.extend(dict(part) for part in facts["parts"] if part.get("type") not in {"text", "file"})
        message.update(segment_id=str(segment_id), content_parts=parts)
        return message
    parts: list[dict[str, Any]] = []
    templates = facts.get("parts", ({"type": "text"},))
    if facts.get("role") == "user":
        inline_text = text
        quote = facts.get("quote")
        if isinstance(quote, Mapping) and quote:
            inline_text = _unwrap_quote(inline_text, quote)
        inline = _inline_parts(inline_text, templates)
        if inline is not None:
            message.update(segment_id=str(segment_id), content_parts=inline)
            return message
    texts = [part for part in templates if part.get("type") == "text"]
    original_length = (
        sum(part["length"] for part in texts) + len(texts) - 1
        if texts and all("length" in part for part in texts) else None
    )
    exact = original_length == len(text)
    quote = facts.get("quote")
    if facts.get("role") == "user" and isinstance(quote, Mapping) and quote and not exact:
        # Original message text is already the body. Composed input also carries
        # the accepted quote; remove only its complete matching envelope.
        text = _unwrap_quote(text, quote)
        exact = original_length == len(text)
    if facts.get("role") == "user" and not exact:
        text = _unwrap_file_references(text, templates, original_length)
        exact = original_length == len(text)
    inserted, offset = False, 0
    for part in templates:
        if part.get("type") == "text":
            if exact:
                length = part["length"]
                parts.append({"type": "text", "text": text[offset:offset + length]})
                offset += length + 1
            elif not inserted:
                parts.append({"type": "text", "text": text})
            inserted = True
        else:
            parts.append(dict(part))
    if text and not inserted:
        parts.insert(0, {"type": "text", "text": text})
    message.update(segment_id=str(segment_id), content_parts=parts)
    return message
