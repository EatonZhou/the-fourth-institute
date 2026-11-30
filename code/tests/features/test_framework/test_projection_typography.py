"""Shared typography inside opaque projection frames and built-in source.

:module: workbench.panels
:importance: P1
"""
import os
from pathlib import Path
import subprocess

import pytest
from management_portal.features.test_framework import slots


@pytest.mark.parametrize('mode', ['package', 'fragment'])
def test_projection_typography_browser(mode):
    script = Path(__file__).resolve().parents[2] / "core/javascript/projection_host_loading.cjs"
    lease = slots.acquire('browser', 1, stop=lambda: False)
    try:
        result = subprocess.run(['node', str(script), '--typography-only'],
                                env=dict(os.environ, PROJECTION_TYPOGRAPHY_MODE=mode),
                                capture_output=True, text=True, timeout=90)
        print(result.stdout, end='')
        assert result.returncode == 0, result.stdout + result.stderr
    finally:
        lease.release()
