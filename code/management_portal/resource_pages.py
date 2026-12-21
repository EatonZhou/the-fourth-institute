"""Shared browser page capabilities. No imports of services or installed feature code.

Resource declarations own category membership and ordering. A page declares how
that category is used, independently of whether it is installed or enabled.
"""
from dataclasses import dataclass
from typing import Literal


@dataclass(frozen=True)
class ResourcePage:
    section: str
    detail: Literal["native", "knowledge", "local", "reader"]
    project_filter: bool = False
    semantic_search: bool = False
    chat: bool = False
    embedded: bool = False
    contributed_route: bool = False

    @property
    def path(self) -> str:
        return f"/resource/{self.section}"

    @property
    def paths(self) -> tuple[str, str]:
        return self.path, self.path + "/"

    @property
    def catalog(self) -> bool:
        return self.detail != "native"


RESOURCE_PAGES = {page.section: page for page in (
    ResourcePage("knowledge", "native", project_filter=True, semantic_search=True, chat=True, embedded=True),
    ResourcePage("skill", "knowledge", project_filter=True, semantic_search=True, chat=True, embedded=True),
    ResourcePage("repo", "native", project_filter=True, semantic_search=True, chat=True, embedded=True),
    ResourcePage("article", "native", semantic_search=True, chat=True, embedded=True),
    ResourcePage("experiment", "knowledge", project_filter=True, semantic_search=True, chat=True, embedded=True),
    ResourcePage("device", "local", project_filter=True, chat=True, embedded=True),
    ResourcePage("tool", "local"),
    ResourcePage("report", "reader", project_filter=True, contributed_route=True),
)}
KNOWLEDGE_DETAILS = tuple(page.section for page in RESOURCE_PAGES.values() if page.detail == "knowledge")
CHAT_TYPES = tuple(page.section for page in RESOURCE_PAGES.values() if page.chat)
