"""Traverse a frozen execution and the inputs it owns."""
import copy
from typing import Any, Mapping


def input_items(job: Mapping[str, object]):
    """Inputs owned by the turn, Send now intents and waiting groups."""
    def members(item):
        yield item
        for member in item.get("mailbox_members") or []:
            yield from members(member)
    yield from members(job)
    for item in [*(job.get("queue") or []), *send_now_inputs(job)]:
        yield from members(item)


def send_now_inputs(job: Mapping[str, object]) -> list[dict[str, Any]]:
    return [copy.deepcopy(item) for item in job.get("send_now_inputs") or []
            if isinstance(item, dict)]
