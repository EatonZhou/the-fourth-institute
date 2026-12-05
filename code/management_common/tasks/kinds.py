"""Scheduling policies supplied by installed state owners."""
from __future__ import annotations
from functools import cache

from dataclasses import dataclass
from datetime import timedelta


@dataclass(frozen=True)
class TaskKind:
    owner_service: str
    lifetime: timedelta
    order_by: tuple[str, ...] = ()
    merge_by: tuple[str, ...] = ()
    active_merge_index: str = ""


SERVICES = {
    "Web": "web",
    "SocietyService": "society",
    "ResourceService": "resource",
    "ExecutionService": "execution",
}

def cleanup_kind(owner_service: str, *, directory: bool = False) -> str:
    prefix = "directory-cleanup" if directory else "deletion-cleanup"
    return f"{prefix}.{SERVICES[owner_service]}"


def collect_policies(entries):
    policies = {}
    for entry in entries:
        for name, policy in entry.tasks.items():
            if name in policies or policy.owner_service not in SERVICES:
                raise ValueError(f"Invalid or duplicate task policy {entry.owner}: {name}")
            policies[name] = policy
    return policies


@cache
def policies():
    from management_common.feature_contributions import state_declarations
    return collect_policies(state_declarations())


def declaration(kind: str) -> TaskKind:
    try:
        return policies()[kind]
    except KeyError:
        raise ValueError(f"Undeclared business task kind: {kind}") from None
