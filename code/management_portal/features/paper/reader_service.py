"""Default Paper Reader service and explicit storage installation."""
from .reader_documents import ReaderService, install, reader_for_store


def production_service():
    from .store import PAPER_STORE
    return reader_for_store(PAPER_STORE)
