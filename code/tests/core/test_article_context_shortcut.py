"""Article whole-file shortcut uses the same action as the toolbar.

:module: workflow.article
"""
from pathlib import Path
import subprocess


def test_article_context_shortcut_in_browser():
    script = Path(__file__).resolve().parents[1] / "features/article/javascript/article_context_shortcut.browser.cjs"
    result = subprocess.run(["node", str(script)], capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stdout + result.stderr
