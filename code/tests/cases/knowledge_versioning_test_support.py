"""Shared test fixtures for knowledge versioning."""

import yaml


KNOWLEDGE_ID = "thinking_0123456789ab"


def _markdown(*, number: int = 3) -> str:
    return f"""---
kb_id: {KNOWLEDGE_ID}
type: thinking
project: AlignMe
created_at: 2026-07-22
version:
  number: {number}
  created_at: "2026-07-22T08:00:00Z"
  created_by:
    user: "sample_admin"
    agent: "resident_0123456789ab"
  updated_at: "2026-07-23T09:30:00Z"
  updated_by:
    user: "sample_admin"
    agent: "resident_0123456789ab"
importance: 7
metaness: 3
ai_generated: false
links: {{}}
---

# Versioned Knowledge
"""


def _frontmatter(text: str) -> dict:
    return yaml.safe_load(text.split("---", 2)[1])
