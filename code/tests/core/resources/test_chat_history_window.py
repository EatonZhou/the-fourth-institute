"""Expanded Chat history survives authoritative snapshot recovery.

:module: workbench.chat
:importance: P1
"""
import json
import os
from pathlib import Path
import subprocess
import sys

from management_portal.resources.portal import portal_route_script


def test_history_window_refresh():
    result = subprocess.run(
        ['node', str(Path(__file__).resolve().parents[1] / "javascript/chat_history_window.browser.cjs")],
        input=json.dumps({'routeScript': portal_route_script().decode()}),
        capture_output=True, text=True, timeout=90,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_history_refresh_conflict():
    result = subprocess.run(
        ['node', str(Path(__file__).resolve().parents[1] / "javascript/history_refresh_conflict.cjs")],
        capture_output=True, text=True, timeout=30,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_history_window_initial_identity():
    result = subprocess.run(
        ['node', str(Path(__file__).resolve().parents[1] / "javascript/chat_history_window.browser.cjs")],
        input=json.dumps({'routeScript': portal_route_script().decode()}),
        env={**os.environ, 'HISTORY_WINDOW_IDENTITY_ONLY': '1'},
        capture_output=True, text=True, timeout=30,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_chat_switch_resume():
    result = subprocess.run(
        ['node', str(Path(__file__).resolve().parents[1] / "javascript/chat_history_window.browser.cjs")],
        input=json.dumps({'routeScript': portal_route_script().decode()}),
        env={**os.environ, 'CHAT_RESUME_ONLY': '1'},
        capture_output=True, text=True, timeout=30,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_chat_shortcut_resume():
    result = subprocess.run(
        ['node', '--experimental-vm-modules', '--test', str(Path(__file__).resolve().parents[1] / "javascript/lineage_shortcut_resume.cjs")],
        env={**os.environ, 'TFI_TEST_PYTHON': sys.executable},
        capture_output=True, text=True, timeout=40,
    )
    assert result.returncode == 0, result.stdout + result.stderr
