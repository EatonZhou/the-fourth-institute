"""Shared test fixtures for telepus bridge."""

from __future__ import annotations
import pytest
from management_portal.features.telepus.router_core import RouterCore
from management_portal.features.telepus.router_store import RouterStore
from tests.support.telepus_bridge_support import ACTOR, FakePortal, bind_contact, telepus_schema


class Chat:
    """One Telegram private chat bound to ``alice``."""

    def __init__(self, schema: str) -> None:
        self.store = RouterStore(schema)
        self.portal = FakePortal()
        self.core = RouterCore(store=self.store, portal=self.portal)
        bind_contact(self.store, "7", ACTOR)
        self.telegram_id = 100

    def send(self, text, *, reply_to=0):
        self.telegram_id += 1
        return self.core.dispatch_message(chat_id="c1", telegram_user_id="7", text=text, portal_actor=ACTOR,
                                          telegram_message_id=self.telegram_id, reply_to_telegram_message_id=reply_to)

    def click(self, button, *, telegram_message_id=0):
        return self.core.dispatch_callback(chat_id="c1", telegram_user_id="7", data=button["callback_data"],
                                           portal_actor=ACTOR, telegram_message_id=telegram_message_id)

    def refresh(self, force=True):
        return self.core.refresh_chat(self.store.get_chat_state("c1"), force=force)


@pytest.fixture
def chat(telepus_schema):
    return Chat(telepus_schema)
