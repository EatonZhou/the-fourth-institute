"""Shared test fixtures for experiment resource provider."""

from __future__ import annotations
from pathlib import Path
from unittest import mock
import pytest
from management_portal.resources import ResourceService
from management_portal.resources.providers import experiment


@pytest.fixture()
def experiment_service(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[ResourceService, Path]:
    project_root = tmp_path / "OSForAgent"
    project_root.mkdir()
    monkeypatch.setattr(
        experiment,
        "_project_roots",
        lambda: [("OSForAgent", project_root)],
    )
    index = mock.Mock()
    index.change_targets.return_value = ["project_knowledge"]
    index.queue_change.return_value = ["project_knowledge"]
    index.supports_type.return_value = True
    service = ResourceService(index_provider=index)
    experiment.install_mutation_provider(service)
    return service, project_root
