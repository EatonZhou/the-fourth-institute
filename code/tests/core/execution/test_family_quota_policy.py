"""Family defaults share Resident quota intent without overwriting member settings.

:module: platform.core
"""
import pytest

from management_portal.execution.accounts import registrations as account_registrations
from management_portal.society_service.family import role_intake as quota
from tests.support.family_quota_test_support import quota_family, _record  # noqa: F401
from tests.support.cross_owner_storage_test_support import ACTOR, owners  # noqa: F401
from tests.support.team_workflow_test_support import team  # noqa: F401
from tests.support.family_test_support import set_role


def test_member_policies_are_local_after_migration(quota_family):
    first, second = _record(quota_family.steward), _record(quota_family.spare)
    first["execution_settings"] = {"auto_switch_on_quota": True, "emergency_switch_on_quota": True,
                                   "quota_model_order": [{"kind": "codex:subscription_login", "model": "m"}]}
    second["execution_settings"] = {"account_selection": "auto"}
    assert quota.auto_migration_enabled(first)
    assert quota.auto_migration_priority(first) == first["execution_settings"]["quota_model_order"]
    assert not quota.auto_migration_enabled(second)
    assert quota.auto_migration_priority(second) == []
