"""Knowledge Preview resolves images relative to its declared content root.

:module: resource.service
"""
from pathlib import Path
import subprocess


def test_knowledge_preview_relative_images():
    script = Path(__file__).with_name('javascript') / 'knowledge_preview_images.browser.cjs'
    subprocess.run(['node', str(script)], check=True, timeout=60)
