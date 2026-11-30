"""Shared test fixtures for wall08 gap helper05."""

from __future__ import annotations
import importlib.util
import sys
from pathlib import Path
import pytest
from tests.support.claude_sdk_support import synthetic_sdk


@pytest.fixture
def claude_owner(monkeypatch):
    sdk = synthetic_sdk()
    sdk.project_key_for_directory = lambda path: "synthetic-workspace"
    monkeypatch.setitem(sys.modules, "claude_agent_sdk", sdk)
    source = (Path(__file__).resolve().parents[2] / 'management_portal/execution/providers/claude_code_daemon.py')
    spec = importlib.util.spec_from_file_location("wall08_helper05_claude_owner", source)
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, module)
    spec.loader.exec_module(module)
    return module
