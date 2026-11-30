"""Exercise both Article editing surfaces with real save and compile buttons.

:module: workflow.article
"""
from pathlib import Path
import subprocess
from management_portal.features.test_framework.slots import acquire


def test_article_autosave_browser():
    lease = acquire("browser", 1, stop=lambda: False)
    try:
        script = Path(__file__).resolve().parents[1] / "article/javascript/article_autosave.browser.cjs"
        result = subprocess.run(["node", str(script)], capture_output=True, text=True, timeout=60)
        assert result.returncode == 0, result.stdout + result.stderr
    finally:
        lease.release()
