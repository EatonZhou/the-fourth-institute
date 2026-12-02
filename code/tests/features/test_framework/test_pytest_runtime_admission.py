from types import SimpleNamespace

from management_portal.features.test_framework import local_runs
from management_portal.features.test_framework.models import Implementation
from management_portal.features.test_framework.planner import RunPlanner
from management_portal.features.test_framework.registry import RunnerRegistry


def test_preview_excludes_host_pytest_without_affecting_the_isolated_container(monkeypatch, tmp_path):
    item = Implementation("local", "pytest", "tests/example.py::test_example", "tests/example.py", ())
    case = SimpleNamespace(id="test_fixture", title="Example", implementations=[item], description="",
                           importance="P1", module="operations.test-workbench", aspects=[], is_design_point=False)
    planner = RunPlanner(SimpleNamespace(query=lambda _: [case]), RunnerRegistry())
    monkeypatch.setattr(local_runs, "find_spec", lambda _: None)
    monkeypatch.setattr(local_runs, "test_environment", lambda: tmp_path / "unprepared")
    monkeypatch.setattr(local_runs, "sys", SimpleNamespace(platform="linux"))
    blocked = planner.preview({"implementation": {"runners": ["pytest"]}})
    assert not blocked["executable"]
    assert "bootstrap_portal install test" in blocked["excluded"][0]["detail"]
    monkeypatch.setattr(local_runs, "sys", SimpleNamespace(platform="darwin"))
    assert not local_runs.pytest_runtime_issue(())
    assert local_runs.pytest_runtime_issue(("live.controlled",))



def test_host_runner_uses_the_prepared_optional_profile(monkeypatch, tmp_path):
    import os
    import sys

    environment = tmp_path / "profile"
    python = environment / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    packages = environment / ("Lib/site-packages" if os.name == "nt"
                              else f"lib/python{sys.version_info.major}.{sys.version_info.minor}/site-packages")
    python.parent.mkdir(parents=True)
    python.touch()
    package = packages / "pytest/__init__.py"
    package.parent.mkdir(parents=True)

    monkeypatch.setattr(local_runs, "find_spec", lambda _: None)
    monkeypatch.setattr(local_runs, "test_environment", lambda: environment)
    assert local_runs.host_pytest_python() == ""
    package.touch()
    group = local_runs.PytestGroup({"lane": "live"}, [])
    command, _ = group.command([(0, {"implementation": {"entrypoint": "tests/example.py"}})], tmp_path)
    assert command[:3] == [str(python), "-m", "pytest"]
