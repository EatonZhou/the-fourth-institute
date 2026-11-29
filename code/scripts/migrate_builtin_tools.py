"""Preview (read-only) or apply the offline Tool/MCP migration in the selected instance.

Stop Tool/configuration writers before --apply and finish before Resource restart.
Retired protocol_version/env_allowlist are removed; timeout_seconds becomes the
optional tool_timeout_seconds. Startup defaults belong to native projection only."""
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
