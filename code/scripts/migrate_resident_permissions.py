"""Preview Resident permission migration, or apply under a stopped-writer fence."""
import argparse
import json
from pathlib import Path
import sys

import psycopg

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from management_portal.society_service import resident_permission_storage_migration as owner


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", action="store_true")
    mode.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    try:
        report = owner.run(apply=args.apply)
    except ValueError as exc:
        if not exc.args or not isinstance(exc.args[0], dict):
            print("Invalid stored permission configuration", file=sys.stderr)
            return 1
        report = {"conflicts": exc.args[0]}
    except (psycopg.Error, RuntimeError, OSError):
        print("Permission maintenance database operation failed", file=sys.stderr)
        return 1
    print(json.dumps(report, sort_keys=True))
    return 2 if report["conflicts"] else 0


if __name__ == "__main__":
    sys.exit(main())
