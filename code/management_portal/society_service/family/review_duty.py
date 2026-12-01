"""Ownership and installation of the independently removable review workflow."""

import secrets
from . import tasks as family_tasks
from ..graph import block_authoring as function_block_authoring
from .definition import (
    REVIEW_BLOCK_KEY,
    REVIEW_DUTY as KEY,
    REVIEW_ELEMENT_KEYS as ELEMENT_KEYS,
    find_review_duty as find,
    has_independent_review as independent,
)


def adopt(body, parent):
    """Move the separately installed stock review to its duty configuration."""
    block = find(body, parent)
    if not block or not any(e.get("key") in ELEMENT_KEYS for e in block["elements"]):
        return
    program = body["program"]
    by_id = {row["id"]: row for rows in (program["components"], program["wires"]) for row in rows}
    owned = {e["key"]: by_id.get(e["id"], {}) for e in block["elements"] if e.get("key") in ELEMENT_KEYS}
    params = block["duty"].setdefault("parameters", {})
    args = (
        owned.get("notify_periodic_review", {})
        .get("config", {})
        .get("invoke_profiles", {})
        .get("effect", {})
        .get("arguments", {})
    )
    entry = family_tasks.defaults("notify_periodic_review")[KEY]
    entry.update(family_tasks.saved_fields(args.get("family_tasks", {}).get("value", {}).get(KEY, {})))
    interval = (
        owned.get("periodic_review", {})
        .get("config", {})
        .get("interval_seconds", parent["family"]["review_interval_seconds"])
    )
    params.update(review_task=entry, interval_seconds=interval)
    parent["family"]["review_interval_seconds"] = interval
    old = [e for e in block["elements"] if e.get("key") in ELEMENT_KEYS]
    block["elements"] = [e for e in block["elements"] if e.get("key") not in ELEMENT_KEYS]
    parent["elements"].extend(old)


def install(body, steward, actor, template, *, reconcile):
    parent = next(
        (b for b in body["function_blocks"] if b.get("family", {}).get("steward") == steward), None
    )
    if not parent or parent["family"].get("personal_ama_id"):
        raise ValueError("请选择普通 Family 的 Steward")
    from . import roles as family_roles

    if "review" in family_roles.configured(body, parent):
        raise ValueError("此角色已安装周期回顾职责；请编辑该职责或撤下后再安装")
    if independent(parent["family"]) and find(body, parent):
        raise ValueError("此 Family 已安装周期组织回顾；请在职责工坊编辑或撤下后再安装")
    # Adopt the original graph once; reinstall creates only this recipe's elements.
    owned = [e for e in parent["elements"] if e.get("key") in ELEMENT_KEYS]
    parent["elements"] = [e for e in parent["elements"] if e.get("key") not in ELEMENT_KEYS]
    family = parent["family"]
    family["independent_duties"] = list(dict.fromkeys([*family.get("independent_duties", []), KEY]))
    bid = "fbi_" + secrets.token_hex(6)
    now = function_block_authoring._now()
    block = {
        "id": bid,
        "title": template["title"],
        "template_id": template["template_id"],
        "x": None,
        "y": None,
        "elements": owned,
        "duty": {
            "holder_id": steward,
            "description": template["description"] or template["title"],
            "category": "common",
            "position": len(function_block_authoring.duties(body, steward)),
        },
        "created_at": now,
        "updated_at": now,
        "created_by": actor,
        "updated_by": actor,
    }
    body["function_blocks"].append(block)
    parent["elements"].append({"id": bid, "kind": "function_block", "key": REVIEW_BLOCK_KEY})
    recipe = template["body"]
    block["duty"]["parameters"] = {
        "review_task": {
            **family_tasks.defaults("notify_periodic_review")[KEY],
            "guide": recipe["guide"],
            "prompt": recipe["prompt"],
        },
        "interval_seconds": recipe["interval_seconds"],
    }
    family["review_interval_seconds"] = recipe["interval_seconds"]
    parent["elements"].extend(owned)
    block["elements"] = []
    reconcile(body, parent, actor)
    return block


def capture(body, block, *, template_id, install_recipe, normalize):
    parent = next((b for b in body["function_blocks"] if b.get("family") and find(body, b) is block), None)
    if not parent:
        return None
    params = block["duty"]["parameters"]
    entry = params["review_task"]
    return {
        "kind": "family_duty",
        "category": "structure",
        "title": block["title"],
        "description": block["duty"]["description"],
        "targets": ["resident"],
        "parameters": [],
        "body": {
            "interval_seconds": params["interval_seconds"],
            "guide": entry["guide"],
            "prompt": entry["prompt"],
        },
    }
