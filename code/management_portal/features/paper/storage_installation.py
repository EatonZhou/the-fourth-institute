"""Install Paper storage before Resource starts."""


def install():
    from . import state_store
    from . import reader_annotations
    from . import reader_documents
    from . import translation_cache

    state_store.install()
    reader_annotations.install()
    reader_documents.install()
    translation_cache.install()
