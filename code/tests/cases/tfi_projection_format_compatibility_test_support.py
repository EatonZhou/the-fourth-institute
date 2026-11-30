"""Shared test fixtures for tfi projection format compatibility."""

from contextlib import contextmanager
import os
import sys


@contextmanager
def _read_only():
    """Reject write/network/process audit events only during the actual calls."""
    active = True
    violations = []
    forbidden = {"os.remove", "os.rename", "os.mkdir", "os.rmdir", "os.link",
                 "os.symlink", "os.truncate", "os.chmod", "os.utime",
                 "socket.connect", "socket.bind", "subprocess.Popen"}

    def audit(event, args):
        if not active:
            return
        writing = event == "open" and (
            any(char in (args[1] or "") for char in "wax+")
            or bool(args[2] & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND))
        )
        if writing or event in forbidden:
            violations.append(event)
            raise AssertionError(f"read path attempted side effect: {event}")

    sys.addaudithook(audit)
    try:
        yield
    finally:
        active = False
    assert not violations
