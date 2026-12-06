"""Shared test fixtures for unified id script."""

from __future__ import annotations
import os


def _script_env(base=None) -> dict[str, str]:
    """Run the Skill script against the Portal code and interpreter under test."""
    # Subprocesses do not inherit the parent test's in-memory permission fixture.
    # Persist the same open-mode policy in this test's isolated database namespace.
    from management_portal import permission_system
    from tests.support.permission_test_support import portal_admin
    portal_admin("fixture-admin")
    permission_system.set_enforcement("fixture-admin", False)
    env = dict(os.environ if base is None else base)
    env["PORTAL_RESOURCE_ID_ACTOR"] = "test-actor"
    # These scans exercise the human path in the isolated test namespace.
    # An explicitly empty Resident identity is invalid, not an absent identity.
    env.pop("PORTAL_RESIDENT_ID", None)
    return env
