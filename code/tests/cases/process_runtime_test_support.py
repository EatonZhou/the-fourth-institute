"""Shared test fixtures for process runtime."""

import sys
import time


def wait_file(path):
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        if path.exists() and path.read_text():
            return int(path.read_text())
        time.sleep(.01)
    raise AssertionError("child did not start")


def tree_command(path, *, exit_parent=False):
    child = "import os,signal,time; from pathlib import Path; signal.signal(signal.SIGTERM,signal.SIG_IGN); Path(" + repr(str(path)) + ").write_text(str(os.getpid())); time.sleep(60)"
    parent = ("import subprocess,sys,time; from pathlib import Path; subprocess.Popen([sys.executable,'-c'," + repr(child) + "]); "
              "p=Path(" + repr(str(path)) + ");\nwhile not p.exists(): time.sleep(.01)\n" +
              ("print('done', flush=True)" if exit_parent else "time.sleep(60)"))
    return [sys.executable, "-c", parent]


class FakeJob:
    handle = 40
    def __init__(self, counts):
        self.counts = iter(counts)
        self.last = 0
        self.terminated = False
        self.closed = False
    def active(self):
        self.last = next(self.counts, self.last)
        return self.last
    def terminate(self):
        self.terminated = True
    def close(self):
        self.closed = True
