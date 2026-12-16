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


def test_gpu_panel_uses_quota_events_without_periodic_sampling():
    import os
    import sys
    script = Path(__file__).with_name('javascript') / 'home_dialogue.browser.cjs'
    subprocess.run(['node', str(script), '--gpu-status'], cwd=Path(__file__).resolve().parents[2],
                   env={**os.environ, "TFI_TEST_PYTHON": sys.executable}, check=True, timeout=60)
