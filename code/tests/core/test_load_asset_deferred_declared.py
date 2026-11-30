"""loadAsset waits for a page-declared deferred script before loading a second copy.

:module: portal.ui.primitives
"""
import subprocess
from pathlib import Path


def test_load_asset_deferred_declared():
    result = subprocess.run(
        ["node", str(Path(__file__).with_name("javascript") / "load_asset_deferred_declared.browser.cjs")],
        capture_output=True, text=True, timeout=90,
    )
    assert result.returncode == 0, result.stdout + result.stderr
