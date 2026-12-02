"""Default Paper Reader service and its storage and maintenance entry points."""
from .reader_documents import ReaderService, install, reader_for_store


def production_service():
    from .store import PAPER_STORE
    return reader_for_store(PAPER_STORE)


def recover_reader_deletions():
    return production_service().recover_pending_deletions()
