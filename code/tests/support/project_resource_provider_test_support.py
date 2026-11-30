"""Shared test fixtures for project resource provider."""

from __future__ import annotations
from typing import Any


class FakeAccessStore:
    def __init__(self) -> None:
        self.users = {
            "alice": {
                "username": "alice",
                "configured": True,
                "status": "active",
            }
        }
        self.updates: list[dict[str, Any]] = []

    def user(self, username: str) -> dict[str, Any]:
        return dict(
            self.users.get(
                username,
                {
                    "username": username,
                    "configured": False,
                    "status": "active",
                },
            )
        )
