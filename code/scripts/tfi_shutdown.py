"""Command-line entry point."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import json
import argparse
from management_common.tfi_shutdown import stop_instance

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--application-only", action="store_true")
    args = parser.parse_args()
    print(json.dumps(stop_instance(args.root, application_only=args.application_only), ensure_ascii=False))


if __name__ == "__main__":
    main()
