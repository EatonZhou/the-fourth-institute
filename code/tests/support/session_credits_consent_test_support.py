"""Shared test fixtures for session credits consent."""

import time
from tests.support.codex_quota_reserve_test_support import sample


def paid_quota(**credit_changes):
    return {**sample(100), "credits": {"authenticated": True, "observed_at": time.time(),
            "has_credits": True, "balance": 12, "stale": False, **credit_changes}}
