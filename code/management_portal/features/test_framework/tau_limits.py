from __future__ import annotations
from management_common.runtime_configuration import configuration



DEFAULT_MAX_PARALLEL_MODULES = 8
MAX_PARALLEL_MODULES_CEILING = 32


def tau_max_parallel_modules() -> int:
    """Return the bounded host-side concurrency for one TAU Campaign."""
    raw = configuration().option('PORTAL_TEST_TAU_MAX_PARALLEL_MODULES')
    try:
        value = int(raw)
    except (TypeError, ValueError):
        value = DEFAULT_MAX_PARALLEL_MODULES
    return max(1, min(value, MAX_PARALLEL_MODULES_CEILING))
