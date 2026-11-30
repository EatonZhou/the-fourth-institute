"""Shared test fixtures for test framework."""

from __future__ import annotations
from pathlib import Path
from management_portal.features.test_framework.tau import TauConfig
from management_portal.features.test_framework.dev_target import VerifiedDevTarget
from tests.support.instance_test_support import write_instance


def _tau_config(storage: Path) -> TauConfig:
    instance = write_instance(storage.parent / "tau-instance", dev=True, dev_port=18086)
    return TauConfig(storage, deployment_registry=instance / "instance.json")


def _verified_dev_target() -> VerifiedDevTarget:
    return VerifiedDevTarget(
        deployment_id="dev",
        origin="http://127.0.0.1:18086",
        expected_build_id="dev-current",
        actual_build_id="dev-current",
        page_fingerprint="component-v2",
        actor="test-actor",
    )
