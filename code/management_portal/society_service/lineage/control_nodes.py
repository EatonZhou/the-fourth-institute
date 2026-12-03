"""Authoring metadata of ordinary Resident and Effect decision nodes."""
import re

DEFAULT_BRANCHES = {"filter": ("pass",), "selector": ("left", "right"),
                    "reducer": ("result",), "loop": ("continue", "done")}
KINDS = frozenset(DEFAULT_BRANCHES)
PORT_KEY = re.compile(r"[a-z][a-z0-9_-]{0,63}")


def control_fields(node, kind):
    marker = node.get("control_kind")
    settings = node.get("control_settings", {})
    if marker is None and not settings:
        return {}
    if kind not in {"resident", "effect"} or marker not in KINDS:
        raise ValueError("流控标记仅适用于 Resident 或 Effect")
    if not isinstance(settings, dict) or settings.keys() - {
        "description", "confirm_by", "input_count", "output_count", "branches", "group", "maximum", "semantic_prompt", "program_script",
    }:
        raise ValueError("流控设置无效")
    for key, limit in (("description", 20000), ("confirm_by", 120), ("semantic_prompt", 32000), ("program_script", 65536), ("group", 80)):
        value = settings.get(key, "")
        if not isinstance(value, str) or len(value) > limit:
            raise ValueError(f"流控设置 {key} 无效")
    branches = settings.get("branches", [])
    if (not isinstance(branches, list) or len(branches) > 16
            or any(not isinstance(key, str) or not PORT_KEY.fullmatch(key) for key in branches)
            or len(set(branches)) != len(branches)):
        raise ValueError("分支名需要唯一的小写 Packet key")
    for key in ("input_count", "output_count"):
        if key in settings and (type(settings[key]) is not int or not 1 <= settings[key] <= 16):
            raise ValueError(f"{key} 必须是 1 到 16 的整数")
    if "branches" in settings and "output_count" in settings and not branches:
        raise ValueError("输出分支不能为空")
    branches = branches or list(DEFAULT_BRANCHES[marker])
    if "output_count" in settings and settings["output_count"] != len(branches):
        raise ValueError("输出数量必须等于分支名数量")
    maximum = settings.get("maximum", 5)
    if type(maximum) is not int or not 1 <= maximum <= 1000:
        raise ValueError("次数上限必须在 1 到 1000 之间")
    return {"control_kind": marker, "control_settings": {
        **settings, "branches": branches, "output_count": len(branches),
        "input_count": settings.get("input_count", 2 if marker in {"filter", "reducer"} else 1),
    }}
