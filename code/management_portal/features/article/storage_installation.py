"""Install Article storage before Resource starts."""


def install():
    from . import build_store
    from . import comments

    build_store.install()
    comments.install()
