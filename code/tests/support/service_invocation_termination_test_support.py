"""Shared test fixtures for service invocation termination."""

from __future__ import annotations
from management_portal.runtime.service_invocation_contract import batch_manifest
from tests.support.shared_search_invocation_test_support import job


PROMPTS = ["completed input", "failed input", "in-flight input", "unsubmitted input"]


def prepare(runtime, selected=None):
    selected = selected or job()
    return runtime.owner.prepare_batches(job=selected, surface=selected["surface"],
                                         batches=batch_manifest(selected, PROMPTS))
