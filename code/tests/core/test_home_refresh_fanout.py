"""Home manual refresh dispatches independent visible owners together.

:module: workbench.notifications
:importance: P2
"""
from pathlib import Path
import subprocess


def test_home_refresh_does_not_wait_for_accounts_before_other_visible_owners():
    result = subprocess.run(['node', str(Path(__file__).with_name('javascript') / 'home_refresh_fanout.cjs')],
                            capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr


def _check_home_panel(mode):
    import os
    import sys
    script = Path(__file__).with_name('javascript') / 'home_dialogue.browser.cjs'
    subprocess.run(['node', str(script), mode], cwd=Path(__file__).resolve().parents[2],
                   env={**os.environ, "TFI_TEST_PYTHON": sys.executable}, check=True, timeout=60)


def test_status_panels_pause_when_hidden_and_resume_once():
    _check_home_panel('--status-visibility')


def test_home_activity_recovers_from_cold_reads_and_stalled_request():
    _check_home_panel('--status-recovery')


def test_gpu_panel_uses_quota_events_without_periodic_sampling():
    _check_home_panel('--gpu-status')
