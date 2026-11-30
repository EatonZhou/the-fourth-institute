"""Shared test fixtures for model api registry postgres."""

from __future__ import annotations
from types import SimpleNamespace


def _call(handler, caller="alice", **arguments):
    invocation = SimpleNamespace(caller=caller, argument=lambda name, default=None: arguments.get(name, default))
    return handler(invocation)
