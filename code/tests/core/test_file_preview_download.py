"""File preview toolbar preserves the source's original-file download contract.

:module: workbench.preview
"""
from pathlib import Path
import subprocess


def test_file_preview_toolbar_downloads_current_original():
    """Cover the real host wiring, file changes and access loss.

    :design: decision_61e50306cc79
    """
    root = Path(__file__).resolve().parents[2]
    script = Path(__file__).with_name('javascript') / 'file_preview_download.browser.cjs'
    subprocess.run(['node', str(script)], cwd=root, check=True, timeout=90)


def test_workspace_edit_control_checks_the_full_write_signature():
    """:design: decision_61e50306cc79"""
    root = Path(__file__).resolve().parents[2]
    script = Path(__file__).with_name('javascript') / 'file_preview_download.browser.cjs'
    subprocess.run(['node', str(script), '--workspace-contract-only'], cwd=root, check=True, timeout=90)
