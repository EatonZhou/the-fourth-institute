"""Page tool calls keep endpoint, identity and retry semantics separate.

:module: platform.core
"""
from pathlib import Path
import shutil
import subprocess


def test_tool_transport_preserves_operation_and_retry_identity():
    script = Path(__file__).with_name('javascript') / 'tool_client.cjs'
    subprocess.run([shutil.which('node') or 'node', str(script)], check=True, timeout=20)
