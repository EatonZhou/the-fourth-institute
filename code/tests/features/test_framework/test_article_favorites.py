"""Article navigation uses the shared favorites owner and real browser controls.

:module: workflow.article
"""
from pathlib import Path
import subprocess

from management_portal.features.test_framework.slots import acquire


def test_article_favorites_browser():
    lease = acquire('browser', 1, stop=lambda: False)
    try:
        script = Path(__file__).resolve().parents[1] / "article/javascript/article_favorites.browser.cjs"
        result = subprocess.run(['node', str(script)], capture_output=True, text=True, timeout=60)
        assert result.returncode == 0, result.stdout + result.stderr
    finally:
        lease.release()
