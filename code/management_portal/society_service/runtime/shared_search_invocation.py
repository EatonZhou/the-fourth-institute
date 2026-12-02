from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from ...runtime.service_invocation_contract import batch_manifest, input_fingerprint as input_fingerprint
from ..resident.handoff import resume_and_wait
from ..service_access import get_society_service
from . import search_batch_execution
from .search_batch_execution import (
    SharedSearchInvocationConflict, SharedSearchInvocationFailed, SharedSearchObservationPending,
)


def get_shared_search_invocation(*, job: Mapping[str, Any], surface: str) -> dict[str, Any]:
    return get_society_service().service_invocation.get_invocation(job=dict(job), surface=surface)


def read_shared_search_plan(*, job: Mapping[str, Any], surface: str) -> dict[str, Any] | None:
    return get_society_service().service_invocation.read_plan(job=dict(job), surface=surface)


def cancel_shared_search_invocation(*, job: Mapping[str, Any], surface: str, deleted: bool = False) -> dict[str, Any]:
    return get_society_service().service_invocation.cancel_invocation(job=dict(job), surface=surface, deleted=deleted)


def fail_shared_search_invocation(
    *, job: Mapping[str, Any], surface: str, plan_fingerprint: str = "",
) -> dict[str, Any]:
    return get_society_service().service_invocation.fail_invocation(
        job=dict(job), surface=surface, plan_fingerprint=plan_fingerprint,
    )


def prepare_shared_search_batches(
    *, job: Mapping[str, Any], surface: str, prompts: list[str],
) -> dict[str, Any]:
    return get_society_service().service_invocation.prepare_batches(
        job=dict(job), surface=surface, batches=batch_manifest(job, prompts),
    )


def run_shared_search_batch(
    *,
    job: Mapping[str, Any],
    surface: str,
    prompt: str,
    batch_id: str,
    plan_fingerprint: str,
    timeout_seconds: float = 360.0,
    cancellation_requested: Callable[[], bool] | None = None,
    on_assigned: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    return search_batch_execution.run_shared_search_batch(
        get_society_service().service_invocation, resume_and_wait,
        job=job, surface=surface, prompt=prompt, timeout_seconds=timeout_seconds,
        batch_id=batch_id, plan_fingerprint=plan_fingerprint,
        cancellation_requested=cancellation_requested, on_assigned=on_assigned,
    )


def run_shared_search_turn(
    *, job: Mapping[str, Any], surface: str, prompt: str,
    timeout_seconds: float = 360.0,
    cancellation_requested: Callable[[], bool] | None = None,
    on_assigned: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    return search_batch_execution.run_shared_search_turn(
        get_society_service().service_invocation, resume_and_wait,
        job=job, surface=surface, prompt=prompt, timeout_seconds=timeout_seconds,
        cancellation_requested=cancellation_requested, on_assigned=on_assigned,
    )
