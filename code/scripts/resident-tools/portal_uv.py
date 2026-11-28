"""Resident uv command entry used by the platform launchers."""
from pathlib import Path
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from management_common.workspace_tooling import run_uv

if __name__ == '__main__':
    try:
        raise SystemExit(run_uv(sys.argv[1:]))
    except subprocess.CalledProcessError as error:
        raise SystemExit(error.returncode)
    except (OSError, RuntimeError, ValueError) as error:
        sys.exit(str(error))
