"""Move the Project registry's historical tag list to its configuration singleton."""
import argparse
import json

from management_portal.resources import project_registry as registry
from management_portal.resources.errors import ResourceOperationError


def migrate(*, apply=False):
    store = registry.get_registry_store()

    def stage(documents, writer=None):
        raw = documents.get(registry.DOCUMENT_ID)
        config = documents.get(registry.KNOWLEDGE_TAGS_ID)
        legacy = raw is not None and "tag_vocab" in raw
        current = registry._tag_document(raw["tag_vocab"] if legacy else [])
        if config is not None:
            if config != registry._tag_document(config.get("tags")) or legacy and config != current:
                raise ResourceOperationError("instruction.conflict", "知识标签单例与旧登记冲突", 409,
                                             details={"resource_id": registry.KNOWLEDGE_TAGS_ID})
        if writer is not None:
            if config is None:
                writer.put(registry.COLLECTION, registry.KNOWLEDGE_TAGS_ID, current)
            if legacy:
                writer.put(registry.COLLECTION, registry.DOCUMENT_ID, {k:v for k,v in raw.items() if k != "tag_vocab"})
            target = writer.get(registry.COLLECTION, registry.KNOWLEDGE_TAGS_ID)
            if target != (config or current) or "tag_vocab" in (writer.get(registry.COLLECTION, registry.DOCUMENT_ID) or {}):
                raise RuntimeError("Tag vocabulary migration postcondition failed")
        return {"legacy_list": legacy, "singleton_missing": config is None, "apply": apply}

    if apply:
        with store.writer(registry.COLLECTION) as writer:
            return stage(writer.get_many(registry.COLLECTION, [registry.DOCUMENT_ID, registry.KNOWLEDGE_TAGS_ID]), writer)
    _, documents = store.readonly_snapshot(registry.COLLECTION)
    return stage(documents)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true")
    print(json.dumps(migrate(apply=parser.parse_args().apply)))
