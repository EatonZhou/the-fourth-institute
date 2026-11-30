"""Shared test fixtures for portal response delivery."""

from __future__ import annotations


class _ResponseHarness:
    def __init__(self) -> None:
        from io import BytesIO

        self.headers = {"Accept-Encoding": "gzip"}
        self.wfile = BytesIO()
        self.status = 0
        self.response_headers: dict[str, str] = {}

    def send_response(self, status: int) -> None:
        self.status = status

    def send_header(self, name: str, value: str) -> None:
        self.response_headers[name] = value

    def end_headers(self) -> None:
        return
