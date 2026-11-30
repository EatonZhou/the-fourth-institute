"""markdown.js keeps one renderer when a module re-imports the classic script.

:module: portal.ui.markdown
"""
import subprocess
from pathlib import Path


def test_markdown_module_reimport():
    result = subprocess.run(
        ["node", str(Path(__file__).with_name("javascript") / "markdown_module_reimport.browser.cjs")],
        capture_output=True, text=True, timeout=90,
    )
    assert result.returncode == 0, result.stdout + result.stderr
