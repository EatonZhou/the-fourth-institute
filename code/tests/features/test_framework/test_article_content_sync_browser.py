"""Article external updates in the real editor, with shared browser admission.

:module: workflow.article
"""
from pathlib import Path
import subprocess

from management_portal.features.test_framework.slots import acquire


def test_article_content_sync_browser():
    script = Path(__file__).resolve().parents[1] / "article/javascript/article_content_sync.browser.cjs"
    lease = acquire("browser", 1, stop=lambda: False)
    try:
        result = subprocess.run(["node", str(script)], capture_output=True, text=True, timeout=60)
        assert result.returncode == 0, result.stdout + result.stderr
    finally:
        lease.release()
