"""Identities for completed model items before capture and activity fan out."""
from __future__ import annotations

from collections.abc import Mapping
import hashlib
import json
from typing import Any


def model_item_text(item: Mapping[str, Any]) -> str:
    content = item.get("text") or item.get("message") or item.get("content") or ""
    if isinstance(content, list):
        content = "\n\n".join(
            str(part.get("text") or part.get("input_text") or part.get("output_text") or "")
            for part in content if isinstance(part, Mapping)
        )
    return str(content).strip()


def with_model_item_id(item: Mapping[str, Any], turn_id: str) -> Mapping[str, Any]:
    item_id = str(item.get("id") or "").strip()
    if item_id:
        return item if item_id == item.get("id") else {**item, "id": item_id}
    # A repeated idless completion in the same turn has no other identity.
    text = model_item_text(item)
    coordinates = [turn_id, text]
    if item.get("questions"):
        coordinates.append(item["questions"])
    encoded = json.dumps(coordinates, ensure_ascii=False, sort_keys=True).encode()
    return {**item, "id": "portal-output-" + hashlib.sha256(encoded).hexdigest(),
            "portal_assigned_id": True}


def event_turn_id(event: Mapping[str, Any]) -> str:
    params = event.get("params") if isinstance(event.get("params"), Mapping) else {}
    turn = params.get("turn") if isinstance(params.get("turn"), Mapping) else {}
    payload = event.get("payload") if isinstance(event.get("payload"), Mapping) else {}
    return str(
        turn.get("id") or params.get("turnId") or event.get("turn_id")
        or event.get("turnId") or payload.get("turn_id") or payload.get("turnId") or ""
    ).strip()


def completed_model_event(event: Mapping[str, Any], turn_id: str) -> Mapping[str, Any]:
    method = event.get("method")
    params = event.get("params") if isinstance(event.get("params"), Mapping) else {}
    turn_id = event_turn_id(event) or turn_id
    if method == "subagent/event" and isinstance(params.get("event"), Mapping):
        child = completed_model_event(params["event"], turn_id)
        return {**event, "params": {**params, "event": child}}
    if method == "item/completed":
        item = params.get("item") or event.get("item")
        if not isinstance(item, Mapping) or item.get("type") != "agentMessage":
            return event
        if not item.get("text"):
            item = {**item, "text": model_item_text(item)}
    elif event.get("type") == "response_item":
        payload = event.get("payload")
        if not isinstance(payload, Mapping) or payload.get("type") != "message" or payload.get("role") != "assistant":
            return event
        item = {"type": "agentMessage", "id": payload.get("id"), "text": model_item_text(payload),
                "phase": payload.get("phase")}
        params = {**params, "turnId": turn_id}
    else:
        return event
    return {**event, "method": "item/completed", "params": {**params, "item": with_model_item_id(item, turn_id)}}
