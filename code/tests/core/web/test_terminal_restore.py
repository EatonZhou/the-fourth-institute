"""Persisted Terminal panels reconnect through the session creation owner.

:module: resident.workspace-memory
:importance: P1
"""
import os
from pathlib import Path
import subprocess
import sys

from management_portal.web import local_terminal_backend as terminal


def test_terminal_restored_session_lifecycle():
    script = Path(__file__).resolve().parents[1] / "javascript/terminal_restore.cjs"
    result = subprocess.run(['node', '--test', str(script)], capture_output=True, text=True, timeout=25)
    assert result.returncode == 0, result.stdout + result.stderr


def test_terminal_read_failure_budget():
    """鉴权拒绝停止读取；明确重试复用会话，临时故障与退出保持原语义。"""
    script = Path(__file__).resolve().parents[1] / "javascript/terminal_restore.cjs"
    result = subprocess.run(['node', '--test', '--test-name-pattern=read failure', str(script)],
                            capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr


def test_terminal_restored_panel_browser():
    script = Path(__file__).resolve().parents[1] / "javascript/terminal_restore.browser.cjs"
    result = subprocess.run(['node', str(script)], capture_output=True, text=True, timeout=35)
    assert result.returncode == 0, result.stdout + result.stderr


def test_lineage_terminal_can_be_added_closed_and_reopened_without_reloading():
    script = Path(__file__).resolve().parents[1] / 'javascript/lineage_native_entry.browser.cjs'
    result = subprocess.run(['node', str(script), '--terminal'], capture_output=True, text=True,
                            env={**os.environ, 'TFI_TEST_PYTHON': sys.executable}, timeout=60)
    assert result.returncode == 0, result.stdout + result.stderr


def test_webkit_restores_hidden_workshop_and_terminal_without_reloading():
    script = Path(__file__).resolve().parents[1] / 'javascript/lineage_native_entry.browser.cjs'
    result = subprocess.run(['node', str(script), '--hidden-panels'], capture_output=True, text=True,
                            env={**os.environ, 'TFI_TEST_PYTHON': sys.executable}, timeout=90)
    assert result.returncode == 0, result.stdout + result.stderr


def test_terminal_start_reuses_live_shell_and_replaces_missing_session(tmp_path):
    actor = 'terminal-reconnect-fixture'
    first = terminal.start_terminal(actor, cwd=tmp_path)
    ids = {first['session_id']}
    try:
        resumed = terminal.start_terminal(actor, session_id=first['session_id'], cwd=tmp_path)
        assert resumed['session_id'] == first['session_id']
        assert resumed['pid'] == first['pid']
        terminal.control_terminal(actor, first['session_id'], 'close')
        ids.remove(first['session_id'])
        replacement = terminal.start_terminal(actor, session_id=first['session_id'], cwd=tmp_path)
        ids.add(replacement['session_id'])
        assert replacement['alive']
        assert replacement['session_id'] != first['session_id']
        assert replacement['cwd'] == str(tmp_path)
    finally:
        for session_id in ids:
            terminal.control_terminal(actor, session_id, 'close')
