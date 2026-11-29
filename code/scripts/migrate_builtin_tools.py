"""Preview or apply the offline Tool module migration in the selected instance."""
import argparse
import json

from management_portal.resources.tool_migration import migrate


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--preflight", action="store_true")
    mode.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    print(json.dumps(migrate(apply=args.apply), ensure_ascii=False))


if __name__ == "__main__":
    main()
