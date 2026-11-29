"""Command-line entry point."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import argparse
import json
from management_common.instance_manifest import load, validate
from management_common.instance_service_definitions import render, missing_launchers

if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, required=True)
    parser.add_argument('--proposal', type=Path)
    parser.add_argument('--platform', choices=('linux', 'macos', 'windows'), required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    instance = validate(args.root, json.loads(args.proposal.read_text(encoding='utf-8'))) if args.proposal else load(args.root)
    if args.output.exists() or args.output.is_symlink():
        parser.error('Output must be a new review directory, not an installed service directory')
    definitions = render(instance, args.platform)
    args.output.mkdir(parents=True)
    for filename, content in definitions.items():
        (args.output / filename).write_text(content, encoding='utf-8')
    print(json.dumps({'rendered': len(definitions), 'missing_launchers': missing_launchers(instance),
                      'activated': False, 'output': str(args.output)}))
