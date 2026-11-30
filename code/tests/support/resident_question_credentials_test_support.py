"""Shared test fixtures for resident question credentials."""

from __future__ import annotations
import json


def fence(*questions):
    return "需要你的确认。\n```portal-question\n" + json.dumps(list(questions), ensure_ascii=False) + "\n```\n"
