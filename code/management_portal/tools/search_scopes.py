"""Search surfaces shared by the resource catalog and application targets."""
from management_portal.resource_pages import RESOURCE_PAGES

RESOURCE_SCOPES = tuple(page.section for page in RESOURCE_PAGES.values() if page.semantic_search)
SEARCH_SURFACES = (*RESOURCE_SCOPES, "paper", "wall")
