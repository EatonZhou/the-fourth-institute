"""New projection outputs use TFI without updating existing Workbenches.

:module: workbench.panels
:importance: P1
:design: decision_7a5ae487e2e9

:feature: workbench
"""
from copy import deepcopy
import json

import pytest

from management_portal.workbench.development_projection import application_definition
from management_portal.workbench.store import ProjectionError, validate_manifest
from tests.support.instance_test_support import select_instance
from tests.support.tfi_projection_format_compatibility_test_support import _read_only


COMMIT = "421e133b5ab4ba64a39f1da530fd149405b3bf53"


@pytest.mark.parametrize("example", [False, True])
def test_new_page_output_and_legacy_validation_preserve_payload(example, monkeypatch, tmp_path):
    """新投影输出使用规范格式，标签变化不拒绝相同结构且载荷与生成器模板不变"""
    select_instance(monkeypatch, tmp_path / 'instance', site={'deployment': {'development_projection': {
        'repo_id': 'repo_123456789abc', 'lineage_id': 'lineage_123456789abc',
        'facade_resident_id': 'resident_123456789abc',
        'packaging_lineage_id': 'lineage_abcdef123456',
        'packaging_facade_resident_id': 'resident_abcdef123456',
    }}})
    with _read_only():
        value = application_definition(COMMIT, example=example)
        assert value["manifest"]["schema"] == "tfi.projection.v2"
        assert value["application"]["commit"] == COMMIT
        assert value["application"]["directory"] == "code/management_portal/workbench/development_app"
        assert set(value["application"]["entries"]) == (
            {"example"} if example else {"architecture", "progress", "evolution", "packaging"}
        )
        assert ("chat" in value["manifest"]) is not example
        original = deepcopy(value)
        assert validate_manifest(value) == original == value
        legacy = deepcopy(value)
        legacy["manifest"]["schema"] = "archive.projection.v2"
        before = deepcopy(legacy)
        assert validate_manifest(legacy) == before == legacy
        malformed = deepcopy(legacy)
        malformed["html"] = []
        with pytest.raises(ProjectionError) as error:
            validate_manifest(malformed)
        assert error.value.code == "projection.source"
        value["bindings"].setdefault("main", {}).setdefault("events", {})["test"] = "local"
        assert application_definition(COMMIT, example=example) == original
