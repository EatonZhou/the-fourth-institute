"""Submission scope shared by the summary authority and the workflow caller."""
from contextvars import ContextVar

_current = ContextVar("paper_summary", default=None)


def current():
    return _current.get()
