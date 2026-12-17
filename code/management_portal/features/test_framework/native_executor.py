"""Windows Test executors independent of the Web process's Windows Job.

The lifetime lock only prevents duplicate launchers. RunRecords remains the
authority for claims, recovery, cancellation and results, on every platform.
"""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import sys
import threading

from .storage import lock_key, store
from .executor_launch import (
    executor_command as executor_command, executor_environment as executor_environment,
    launch as launch, run_directory,
)

LOCAL_RUNTIME_SECONDS = 8 * 60 * 60


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Own one native Windows Test executor")
    parser.add_argument("--state-root", type=Path, required=True)
    parser.add_argument("run_id")
    args = parser.parse_args(argv)
    directory = run_directory(args.state_root, args.run_id)
    with store().database.try_task_lock(lock_key("executor", args.run_id)) as acquired:
        if not acquired:
            sys.stdout.buffer.write(b"busy\n"); sys.stdout.flush()
            return 0
        timer = None
        try:
            # Import before acknowledging so missing runtime dependencies fail
            # at launch, not as an indefinitely queued Test run.
            from management_portal.features.test_framework.executor import main as execute
            from management_portal.features.test_framework.records import RunRecords, is_tau_run

            record = RunRecords(args.state_root).get(args.run_id)
            if not is_tau_run(record):
                # Match Linux RuntimeMaxSec. A dead local executor is closed by
                # RunRecords recovery; its owned workers observe pipe EOF.
                timer = threading.Timer(LOCAL_RUNTIME_SECONDS, os._exit, args=(124,))
                timer.daemon = True
                timer.start()

            sys.stdout.buffer.write(b"ready\n"); sys.stdout.flush()
            with (directory / "executor.log").open("ab", buffering=0) as log:
                os.dup2(log.fileno(), sys.stdout.fileno())
                os.dup2(log.fileno(), sys.stderr.fileno())
                return execute(["--state-root", str(args.state_root), args.run_id])
        finally:
            if timer is not None:
                timer.cancel()


if __name__ == "__main__":
    raise SystemExit(main())
