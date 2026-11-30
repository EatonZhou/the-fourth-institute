"""Exact bytes at the Portal JSON identity boundary.

:module: execution.service
"""
import hashlib
from datetime import date

import pytest

from management_common.canonical_json import canonical_json, canonical_json_digest
from management_portal.execution.harness import history as harness_history
from management_portal.runtime.service_invocation_contract import digest as invocation_digest


@pytest.mark.parametrize(("options", "expected"), [
    ({}, '{"a":[0,"é"],"汉":"\\u0000"}'),
    ({"ensure_ascii": True}, '{"a":[0,"\\u00e9"],"\\u6c49":"\\u0000"}'),
    ({"compact": False}, '{"a": [0, "é"], "汉": "\\u0000"}'),
    ({"ensure_ascii": True, "compact": False}, '{"a": [0, "\\u00e9"], "\\u6c49": "\\u0000"}'),
])
def test_identity_bytes(options, expected):
    value = {"汉": "\0", "a": [0, "é"]}
    assert canonical_json(value, **options) == expected
    assert canonical_json_digest(value, **options) == hashlib.sha256(expected.encode()).hexdigest()


def test_nonfinite_and_history_display_contracts():
    assert canonical_json(float("nan")) == "NaN"
    with pytest.raises(ValueError):
        invocation_digest({"value": float("nan")})
    value = {"日": date(2026, 1, 2)}
    with pytest.raises(TypeError):
        canonical_json(value)
    assert harness_history.canonical_json(value, pretty=True) == '{\n  "日": "2026-01-02"\n}'
    assert harness_history.value_sha256(value) == hashlib.sha256('{"日":"2026-01-02"}'.encode()).hexdigest()
