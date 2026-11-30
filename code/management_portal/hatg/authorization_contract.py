"""Shared HATG permission request resolution errors."""


class Unresolved(ValueError):
    """The call does not name a resource a requirement needs, or names the wrong kind."""
