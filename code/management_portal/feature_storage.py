"""Aggregate Portal feature schema installation for Resource process startup.

Feature modules own their declarations. This application composition is invoked
before Resource accepts work; Web and ordinary stores never install storage.
"""


def install_identity_storage():
    from .permission_system.access import identity_store, access_audit_store

    identity_store.install()
    access_audit_store.install()


def install_feature_storage():
    from management_common.feature_contributions import contributions

    from .distribution import store as distribution_store
    from .execution.providers import model_api_store
    from .identity import avatar_database, presentation_store
    from .resources import mailbox_todos, semantic_search_store
    from management_common.state import reads as receipt_store

    installed = dict(contributions("resource.storage"))
    install_identity_storage()
    for installer in (
        avatar_database.install, mailbox_todos.install, presentation_store.install, receipt_store.install,
        installed.get("chatroom"), installed.get("wall"), installed.get("notice_board"), model_api_store.install,
        installed.get("article"), installed.get("paper"), installed.get("pulse"), installed.get("projects"),
        semantic_search_store.install, distribution_store.install, installed.get("telepus"), installed.get("test_framework"),
    ):
        if installer is not None:
            installer()
