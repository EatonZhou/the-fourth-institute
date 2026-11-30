"""Aggregate Portal feature schema installation for Resource process startup.

Feature modules own their declarations. This application composition is invoked
before Resource accepts work; Web and ordinary stores never install storage.
"""


def install_identity_storage():
    from . import identity_store, access_audit_store

    identity_store.install()
    access_audit_store.install()


def install_feature_storage():
    from . import (
        avatar_database, mailbox_todos, presentation_store, conversation_receipt_store,
        chatroom_store, wall_store, notice_store, model_api_store, article_build_store,
        article_comments, paper_state_store, pulse_publication_store, research_map_store,
        semantic_search_store, paper_reader_annotations, paper_reader_attachments,
        paper_reader_service, paper_translation_cache, paper_translation_service,
    )
    from .distribution import store as distribution_store
    from .telepus import contacts_store

    install_identity_storage()
    for owner in (
        avatar_database, mailbox_todos, presentation_store, conversation_receipt_store,
        chatroom_store, wall_store, notice_store, model_api_store, article_build_store,
        article_comments, paper_state_store, paper_reader_annotations, paper_reader_attachments,
        paper_reader_service, paper_translation_cache, paper_translation_service,
        pulse_publication_store, research_map_store, semantic_search_store, distribution_store,
        contacts_store,
    ):
        owner.install()
