"""Command-line entry point for the Portal Windows supervisor."""

import os
from pathlib import Path
import sys


if __name__ == "__main__":
    root = Path(__file__).resolve().parents[1]
    previous = os.environ.get("PYTHONPATH")
    os.environ["PYTHONPATH"] = os.pathsep.join(filter(None, (str(root), previous)))
    os.execv(sys.executable, [sys.executable, "-m", 'management_portal.execution.shared.windows_service_entry', *sys.argv[1:]])
