from types import SimpleNamespace

from management_portal.features.test_framework import local_runs
from management_portal.features.test_framework.models import Implementation
from management_portal.features.test_framework.planner import RunPlanner
from management_portal.features.test_framework.registry import RunnerRegistry


def test_preview_excludes_host_pytest_without_affecting_the_isolated_container(monkeypatch):
    item = Implementation("local", "pytest", "tests/example.py::test_example", "tests/example.py", ())
    case = SimpleNamespace(id="test_fixture", title="Example", implementations=[item], description="",
                           importance="P1", module="operations.test-workbench", aspects=[], is_design_point=False)
    planner = RunPlanner(SimpleNamespace(query=lambda _: [case]), RunnerRegistry())
    monkeypatch.setattr(local_runs, "find_spec", lambda _: None)
    monkeypatch.setattr(local_runs, "sys", SimpleNamespace(platform="linux"))
    blocked = planner.preview({"implementation": {"runners": ["pytest"]}})
    assert not blocked["executable"]
    assert "bootstrap_portal install test" in blocked["excluded"][0]["detail"]
    monkeypatch.setattr(local_runs, "sys", SimpleNamespace(platform="darwin"))
    assert not local_runs.pytest_runtime_issue(())
    assert local_runs.pytest_runtime_issue(("live.controlled",))
