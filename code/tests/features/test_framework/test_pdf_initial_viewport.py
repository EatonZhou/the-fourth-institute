"""Shared PDF renderer default and viewport priority in an isolated browser.

:module: platform.core
"""
from pathlib import Path
import subprocess
from management_portal.features.test_framework.slots import acquire


def test_pdf_initial_viewport():
    lease = acquire("browser", 1, stop=lambda: False)
    try:
        script = Path(__file__).resolve().parents[2] / "core/javascript/pdf_initial_viewport.browser.cjs"
        result = subprocess.run(["node", str(script)], capture_output=True, text=True, timeout=30)
        assert result.returncode == 0, result.stdout + result.stderr
    finally:
        lease.release()
