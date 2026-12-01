"""Build the genuine engineering bundle from a disposable checkout copy."""
import importlib.util
import json
from pathlib import Path
import shutil

from management_common.code_environment import GENERATED_CODE_DIRECTORIES
from management_common.instance_seed import SOURCE


def build_bundle(root, *, include_examples, target_platforms=None, omit_generated_copies=False):
    repository = Path(__file__).resolve().parents[3]
    source = root / 'source'
    shutil.copytree(repository / SOURCE, source / SOURCE)
    shutil.copytree(repository / 'code', source / 'code',
                    ignore=shutil.ignore_patterns(*GENERATED_CODE_DIRECTORIES, '*.pyc', '*.pyo'))
    if omit_generated_copies:
        code = source / 'code'
        for asset in json.loads((code / 'scripts/frontend_asset_copies.json').read_text()):
            (code / asset['output']).unlink(missing_ok=True)
    shutil.copyfile(repository / 'INSTALL.md', source / 'INSTALL.md')
    spec = importlib.util.spec_from_file_location('fixture_prepare_install', repository / 'prepare_install.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.prepare(source, target_platforms=target_platforms, include_examples=include_examples)
