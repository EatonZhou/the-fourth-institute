"""Configured local repository locations on the read-only backup overview.

:module: resource.service
:design: decision_b06ae321a668
"""
import json

import pytest
from management_portal.features.backup import backend as owner
from tests.features.backup.test_resource_backup_backend import FakeWorkflow, make_backend, write_yaml, write_json


def test_configured_locations_survive_the_authenticated_overview(tmp_path, monkeypatch):
    from management_portal.hatg.contracts import InstructionCall, InstructionContext
    from management_portal.web import web_isa

    backend = make_backend(tmp_path, FakeWorkflow(available=False))
    monkeypatch.setattr(owner, "resource_backup_backend", backend)
    primary = str(tmp_path / "primary & <archive>")
    secondary = str(tmp_path / "secondary")
    private = str(tmp_path / "password")
    write_yaml(backend.config_path, {
        "restic": {"repository": primary, "password_file": private},
        "targets": [{"path": primary}, {"root": secondary}, {"path": "s3:https://private.invalid/bucket"}],
        "coverage": [{"source_id": "assets", "status": "excluded"}],
    })
    write_json(backend.status_path, {"target": {"path": private}})
    kernel = web_isa.build_kernel()
    call = InstructionCall("GetResourceBackupOverview", {})
    overview = kernel.execute(call, InstructionContext(caller="viewer", entry="web")).raise_for_error()["overview"]
    assert overview["target_locations"] == [primary, secondary]
    assert private not in json.dumps(overview) and "private.invalid" not in json.dumps(overview)
    warnings = {item["code"]: item["message"] for item in overview["warnings"]}
    for code in ("no_offsite_replica", "large_assets_excluded"):
        assert primary in warnings[code] and secondary in warnings[code]
    refused = kernel.execute(call, InstructionContext(caller="resident_aaaaaaaaaaaa", entry="cli"))
    assert refused.error["code"] == "instruction.forbidden"


@pytest.mark.parametrize("target", [None, {"kind": "local"}, {"path": "sftp:user@host:/backup"}])
def test_missing_local_location_does_not_use_a_status_or_secret_path(tmp_path, target):
    backend = make_backend(tmp_path, FakeWorkflow(available=False))
    if target:
        write_yaml(backend.config_path, {"target": target})
    stale = str(tmp_path / "retired")
    write_json(backend.status_path, {"target": {"path": stale}})
    overview = backend.get_overview("viewer")
    assert overview["target_locations"] == []
    assert stale not in json.dumps(overview)


def test_instance_without_backup_program_offers_empty_history(tmp_path, monkeypatch):
    from types import SimpleNamespace

    instance = SimpleNamespace(root=tmp_path, document={"dependencies": {}})
    monkeypatch.setattr(owner, "load", lambda: instance)
    backend = owner.ResourceBackupBackend(workflow=FakeWorkflow(available=False))
    overview = backend.get_overview("viewer")
    assert overview["target_locations"] == [] and not overview["target"]["label"]
    assert not overview["recent_runs"]


def test_multiple_local_targets_without_a_primary_repository(tmp_path):
    backend = make_backend(tmp_path, FakeWorkflow(available=False))
    first, second = (str(tmp_path / name) for name in ("first", "second"))
    write_yaml(backend.config_path, {"backup": {"targets": [first, {"mount_path": second}, first]}})
    assert backend.get_overview("viewer")["target_locations"] == [first, second]
    hidden = backend.get_overview("")
    assert not hidden["permissions"]["can_view"] and not hidden["target_locations"]
    assert first not in json.dumps(hidden) and second not in json.dumps(hidden)
