"""Install Paper storage before Resource starts."""


def install():
    from . import state_store
    from . import reader_annotations
    from . import reader_attachments
    from . import reader_service
    from . import translation_cache

    state_store.install()
    reader_annotations.install()
    reader_attachments.install()
    reader_service.install()
    translation_cache.install()
