"""Shared test fixtures for knowledge versioning."""

import hashlib
from unittest.mock import Mock

import pytest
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


ACTOR = "resident_300dead2872a"


@pytest.fixture
def version_case(tmp_path, monkeypatch):
    from knowledge_board_lan import knowledge_backend as backend, knowledge_source, knowledge_versions
    from management_portal.resources.content_changes import ContentChangeStore
    from management_portal.resources.index import ResourceIndex
    from management_portal.resources.providers import knowledge
    from management_portal.resources.service import ResourceService

    primary = tmp_path / "item.md"
    original = _markdown(number=14)
    damaged = knowledge_versions.stamp_knowledge_version(original, creating=True)
    primary.write_text(damaged)
    record = {"address": KNOWLEDGE_ID, "kb_id": KNOWLEDGE_ID, "type": "thinking",
              "project_ids": ["AlignMe"], "path": str(primary), "selected_path": str(primary), "selected_file_id": "primary"}
    monkeypatch.setattr(backend, "resolve_item_address", lambda *a, **k: record)
    monkeypatch.setattr(backend, "resolve_item_record", lambda *a, **k: record)
    store = ContentChangeStore()
    def snapshot(text):
        return {"text": text, "sha256": hashlib.sha256(text.encode()).hexdigest(),
                "version": knowledge_source.knowledge_version_record(text)}
    body = "# Body after the damaged first write\n"
    changes = [{"schema": "tfi.resource-content-change.v1", "change_id": cid,
                "resource_id": KNOWLEDGE_ID, "address": KNOWLEDGE_ID, "path": str(primary),
                "execution_id": "execution-original", "actor": ACTOR,
                "before": snapshot(before), "after": snapshot(after)}
               for cid, before, after in (("1" * 32, original, body), ("2" * 32, body, damaged))]
    for change in changes:
        store.append("execution-original", ACTOR, change)
    service = ResourceService(index_provider=Mock(spec=ResourceIndex))
    knowledge.install_mutation_provider(service)
    monkeypatch.setattr(service, "_notify_mutation", lambda **kwargs: None)
    return primary, original, damaged, store, service, changes
