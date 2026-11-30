"""
:module: workflow.paper

:feature: paper
"""
from tests.support.paper_reader_fullscreen_test_support import run_host
import subprocess
from pathlib import Path
import pytest


def test_translation_client_task_binding():
    script = (Path(__file__).parents[2] / 'tests/features/paper/javascript/paper_translation_client.mjs')
    subprocess.run(['node', str(script)], check=True, capture_output=True, timeout=5)


@pytest.mark.parametrize('browser', ['chromium', 'firefox'])
def test_formal_fullscreen(tmp_path, monkeypatch, browser):
    run_host(tmp_path, monkeypatch, browser, 'zotero_reader_fullscreen.cjs')


@pytest.mark.parametrize('browser', ['chromium', 'firefox'])
def test_same_reader_layout(tmp_path, monkeypatch, browser):
    run_host(tmp_path, monkeypatch, browser, 'zotero_reader_same_layout.cjs')


@pytest.mark.parametrize('browser', ['chromium', 'firefox'])
def test_page_recent(tmp_path, monkeypatch, browser):
    run_host(tmp_path, monkeypatch, browser, 'zotero_reader_recent.cjs')


@pytest.mark.parametrize('browser', ['chromium', 'firefox'])
def test_translation_ui(tmp_path, monkeypatch, browser):
    run_host(tmp_path, monkeypatch, browser, 'zotero_reader_translation.cjs')


@pytest.mark.parametrize('browser', ['chromium', 'firefox'])
def test_reader_ai_ui(tmp_path, monkeypatch, browser):
    run_host(tmp_path, monkeypatch, browser, 'zotero_reader_ai.cjs')


@pytest.mark.parametrize('browser', ['chromium', 'firefox'])
def test_translation_owner_ui(tmp_path, monkeypatch, browser):
    run_host(tmp_path, monkeypatch, browser, 'zotero_reader_translation_owner.cjs', translation=True)


@pytest.mark.parametrize('browser', ['chromium', 'firefox'])
def test_embedded_no_translation(tmp_path, monkeypatch, browser):
    run_host(tmp_path, monkeypatch, browser, 'zotero_reader_embedded.cjs')


@pytest.mark.parametrize('browser', ['chromium', 'firefox'])
def test_personal_reader_views(tmp_path, monkeypatch, browser):
    run_host(tmp_path, monkeypatch, browser, 'paper_personal_reader.cjs')


@pytest.mark.parametrize('browser', ['chromium', 'firefox'])
def test_reader_dirty_and_toolbar(tmp_path, monkeypatch, browser):
    run_host(tmp_path, monkeypatch, browser, 'paper_reader_dirty.cjs')


