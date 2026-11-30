"""Compose the Windows supervisor with Portal's runtime launch policy."""

from __future__ import annotations

import argparse
from pathlib import Path

from management_common.tfi_windows_user_services import supervise
from management_portal.execution.shared.service_runtime import component_command, prepare_runtime, working_directory


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--definition", type=Path, required=True)
    parser.add_argument("--start-token", required=True)
    args = parser.parse_args()
    supervise(args.definition, prepare_runtime=prepare_runtime,
              component_command=component_command, working_directory=working_directory, start_token=args.start_token)


if __name__ == "__main__":
    main()
