"""Frozen search plans keep their canonical digest; deleted plan tags are rejected without rewriting.

:module: platform.core
"""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import hashlib
import json
import threading

import pytest

from management_portal.runtime import service_invocation_contract as contract
from management_portal.society_service.runtime import shared_search_diagnostics as diagnostics
from management_portal.society_service import service_invocation_domain as domain
from management_portal.society_service.service_invocation_store import ServiceInvocationConflict
from tests.support.shared_search_invocation_test_support import job, runtime


OLD = "archive.service-invocation-plan.v1"
RETIRED = "tfi.service-invocation-plan.v1"


def wire_digest(identity, manifest, schema):
    payload = {"schema": schema, **identity, "batches": manifest}
    return hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True,
                                    separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def saved_rows():
    with domain._store().database.snapshot() as connection:
        return [dict(row) for row in connection.execute(
            "SELECT xmin::text AS row_version, * FROM service_invocations ORDER BY actor,surface,search_id,generation")]


def test_canonical_reprepare_keeps_digest_and_message_identity(runtime):
    identity = job()
    manifest = contract.batch_manifest(identity, ["one", "two"])
    original = runtime.owner.prepare_batches(job=identity, surface="knowledge", batches=manifest)
    assert original["plan_fingerprint"] == wire_digest(identity, manifest, "tfi.service-invocation-plan")
    before = saved_rows()
    assert runtime.owner.prepare_batches(job=identity, surface="knowledge", batches=manifest) == original
    assert saved_rows() == before
    with pytest.raises(ServiceInvocationConflict):
        runtime.owner.prepare_batches(job=identity, surface="knowledge",
                                      batches=contract.batch_manifest(identity, ["changed", "two"]))


@pytest.mark.parametrize("retired", [OLD, RETIRED])
def test_deleted_plan_digest_is_rejected(runtime, monkeypatch, retired):
    identity = job()
    manifest = contract.batch_manifest(identity, ["one", "two"])
    monkeypatch.setattr(domain, "plan_fingerprint", lambda job, batches: wire_digest(job, batches, retired))
    original = runtime.owner.prepare_batches(job=identity, surface="knowledge", batches=manifest)
    before = saved_rows()
    monkeypatch.setattr(domain, "plan_fingerprint", contract.plan_fingerprint)
    with pytest.raises(ServiceInvocationConflict):
        runtime.owner.prepare_batches(job=identity, surface="knowledge", batches=manifest)
    with pytest.raises(ValueError, match="fingerprint"):
        diagnostics._validate_plan(original, identity)
    assert saved_rows() == before


def test_diagnostics_rejects_changed_identity_manifest_or_digest(runtime):
    """检索计划诊断只认原任务身份、批次清单与规范摘要，任何一项被改动都拒绝且不写库"""
    identity = job()
    manifest = contract.batch_manifest(identity, ["one", "two"])
    plan = runtime.owner.prepare_batches(job=identity, surface="knowledge", batches=manifest)
    assert diagnostics._validate_plan(plan, identity) == plan["batches"]
    before = saved_rows()
    for key, value in [("created_by", "bob"), ("surface", "paper"), ("search_id", "another"), ("run_generation", 2)]:
        with pytest.raises(ValueError):
            diagnostics._validate_plan(plan, {**identity, key: value})
    changed = deepcopy(plan)
    changed["batches"][0]["input_fingerprint"] = "1" * 64
    with pytest.raises(ValueError, match="fingerprint"):
        diagnostics._validate_plan(changed, identity)
    for fingerprint in (None, "0" * 64, wire_digest(identity, manifest, "archive.service-invocation-plan.v2")):
        changed = deepcopy(plan)
        changed["plan_fingerprint"] = fingerprint
        with pytest.raises(ValueError, match="fingerprint"):
            diagnostics._validate_plan(changed, identity)
    changed = deepcopy(plan)
    changed["batches"][0]["plan_fingerprint"] = "0" * 64
    with pytest.raises(ValueError, match="batch identity"):
        diagnostics._validate_plan(changed, identity)
    assert saved_rows() == before
