"""Command-line entry point."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from management_portal.execution.claude_app_server_package import build_package

if __name__ == "__main__":
    build_package(Path(sys.argv[1]), Path(sys.argv[2]))
