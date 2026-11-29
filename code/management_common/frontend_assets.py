"""Materialize a code tree's browser files through its own build entrypoint."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys

from .loaded_modules import COMPONENT_ENV, DIRECTORY_ENV


def prepare(code: Path, *, with_paper: bool | None = None) -> None:
    code = Path(code).resolve()
    if with_paper is None:
        configuration = code / 'config/distribution.json'
        with_paper = ('paper' in json.loads(configuration.read_text())['features']
                      if configuration.is_file() else True)
    command = [sys.executable, str(code / 'scripts/build_frontend_assets.py')]
    if not with_paper:
        command.append('--without-paper')
    # A build subprocess is not a long-lived Web/Worker process. It must not
    # contaminate the parent's import records or leave bytecode in an export.
    environment = {k: v for k, v in os.environ.items() if k not in {COMPONENT_ENV, DIRECTORY_ENV}}
    environment['PYTHONDONTWRITEBYTECODE'] = '1'
    subprocess.run(command, cwd=code, env=environment, check=True)
