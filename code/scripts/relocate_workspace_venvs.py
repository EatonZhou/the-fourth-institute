#!/usr/bin/env python3
"""Repair local Python environments after an offline Workspace directory move."""
import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from management_common.workspace_venv_relocation import reconcile_moved_workspaces


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source', type=Path, help='Previous absolute Workspace path')
    parser.add_argument('target', type=Path, help='Current absolute Workspace path')
    args = parser.parse_args()
    if not args.target.is_dir():
        parser.error('The new Workspace must exist')
    print(json.dumps({'rewritten': reconcile_moved_workspaces(args.source, args.target)}))


if __name__ == '__main__':
    main()
