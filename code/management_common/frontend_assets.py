"""Materialize a code tree's browser files through its own build entrypoint."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys

from .loaded_modules import COMPONENT_ENV, DIRECTORY_ENV


def prepare(code: Path, *, with_paper: bool | None = None) -> tuple[Path, ...]:
    """Build with the snapshot's owner and return its declared generated paths.

    Older Git snapshots do not declare outputs; their newly created assets are
    still collected by the publication owner.
    """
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
    result = subprocess.run(command, cwd=code, env=environment, check=True,
                            stdout=subprocess.PIPE, text=True)
    outputs = []
    for line in result.stdout.splitlines():
        if not line.startswith('TFI_FRONTEND_OUTPUTS='):
            print(line)
            continue
        declared = json.loads(line.removeprefix('TFI_FRONTEND_OUTPUTS='))
        if not isinstance(declared, list):
            raise ValueError('Frontend outputs must be a list')
        for value in declared:
            if not isinstance(value, str):
                raise ValueError('Frontend output must be a relative path')
            relative = Path(value)
            target = code / relative
            if (relative.is_absolute() or '..' in relative.parts
                    or not target.resolve().is_relative_to(code) or not target.is_file()):
                raise ValueError(f'Invalid frontend output: {value}')
            outputs.append(relative)
    return tuple(sorted(set(outputs)))
