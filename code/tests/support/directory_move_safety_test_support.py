"""Shared test fixtures for directory move safety."""

import os
from pathlib import Path


def cross_device(monkeypatch, source):
    original = Path.stat
    def stat(path, *args, **kwargs):
        result = original(path, *args, **kwargs)
        if path == source:
            values = list(result)
            values[2] += 1
            return os.stat_result(values)
        return result
    monkeypatch.setattr(Path, 'stat', stat)
