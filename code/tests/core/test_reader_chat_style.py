"""Reader borrows the ordinary Chat workspace; no Resident/model submission.

:module: platform.core
"""
import pytest
from tests.support.paper_reader_fullscreen_test_support import run_host


@pytest.mark.parametrize('browser', ['chromium', 'firefox'])
def test_reader_chat_style(tmp_path, monkeypatch, browser):
    run_host(tmp_path, monkeypatch, browser, 'reader_chat_style.cjs')


@pytest.mark.parametrize('browser', ['chromium', 'firefox'])
def test_reader_chat_toggle(tmp_path, monkeypatch, browser):
    monkeypatch.setenv('READER_TOGGLE_ONLY', '1')
    run_host(tmp_path, monkeypatch, browser, 'reader_chat_style.cjs')


@pytest.mark.parametrize('browser', ['chromium', 'firefox'])
def test_reader_chat_timeline_style(tmp_path, monkeypatch, browser):
    monkeypatch.setenv('READER_TIMELINE_ONLY', '1')
    run_host(tmp_path, monkeypatch, browser, 'reader_chat_style.cjs')


@pytest.mark.parametrize('browser', ['chromium', 'firefox'])
def test_reader_chat_splitter(tmp_path, monkeypatch, browser):
    monkeypatch.setenv('READER_SPLIT_ONLY', '1')
    run_host(tmp_path, monkeypatch, browser, 'reader_chat_style.cjs')
