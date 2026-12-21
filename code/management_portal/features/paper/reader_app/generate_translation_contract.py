"""Build the client enum from the same offline recipe catalog as admission."""
import json
from pathlib import Path
from runpy import run_path


def generate():
    here = Path(__file__).resolve().parent
    current = run_path(str(here.parent / 'translation_recipes.py'))['CURRENT']
    providers = [mode for mode in current if mode != 'auto']
    (here / 'translation_contract.js').write_text(
        '// Generated from translation_recipes.py; do not edit.\n'
        + 'export const TRANSLATION_PROVIDERS = Object.freeze(' + json.dumps(providers) + ');\n')


if __name__ == '__main__':
    generate()
