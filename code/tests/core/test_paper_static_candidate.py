"""Current Reader and personal-tree composition, using the same source tree.

:module: workflow.paper
"""
import pytest
from tests.support.paper_reader_fullscreen_test_support import run_host


@pytest.mark.parametrize('browser', ['chromium', 'firefox'])
def test_current_reader_personal_composition(tmp_path, monkeypatch, browser):
    run_host(tmp_path, monkeypatch, browser, 'paper_static_candidate.cjs')
