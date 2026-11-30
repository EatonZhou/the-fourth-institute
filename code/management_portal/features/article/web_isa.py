"""Article read handlers; Resource owns authorization and Article owns views."""
import re

from management_portal.resources import get_resource_service
from . import files, read_views


def _readable(inv):
    if not str(inv.caller or "").strip():
        raise PermissionError("需要登录")
    article_id = inv.argument("article_id")
    if not re.fullmatch(r"article_[0-9a-f]{12}", article_id):
        raise ValueError("invalid article id")
    # Same current-resource read as the HTTP route, in addition to the ISA gate.
    get_resource_service().get(article_id, actor=inv.caller)
    return article_id


def list_articles(inv):
    if not str(inv.caller or "").strip():
        raise PermissionError("需要登录")
    return read_views.list_articles(inv.caller, resource_service=get_resource_service())


def list_files(inv):
    return files.list_article_files(_readable(inv), cursor=inv.argument("cursor"), limit=inv.argument("limit", 2500))


def search_files(inv):
    return files.search_article_files(_readable(inv), inv.argument("query", ""))


HANDLERS = {"ListArticles": list_articles, "ListArticleFiles": list_files, "SearchArticleFiles": search_files}
