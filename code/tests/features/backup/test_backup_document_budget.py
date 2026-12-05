"""Only a bounded daily status document is decoded.

:module: operations.runtime
"""
import pytest

from management_portal.features.backup import backend


@pytest.mark.parametrize(("data", "expected"), [
    (b'{"a":1}' + b' ' * 9, {"a": 1}),
    (b'{"a":1}' + b' ' * 10, {}),
    (b'[]', {}), (b'\xff', {}), (b'{', {}),
])
def test_status_document_budget(tmp_path, monkeypatch, data, expected):
    path = tmp_path / "status.json"
    path.write_bytes(data)
    monkeypatch.setattr(backend, "_MAX_DOCUMENT_BYTES", 16)
    assert backend._status(path) == expected
