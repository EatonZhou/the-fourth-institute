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



def list_comments(inv):
    from . import actions
    return actions.list_comments(_readable(inv), inv.caller)


def mutate_comment(inv):
    from . import actions, comments
    from management_portal.hatg.contracts import InstructionError
    article_id = _readable(inv)
    payload = {k: v for k, v in inv.arguments.items() if k != "article_id"}
    # The existing Article thread version is the CAS token, not its resource version.
    try:
        return actions.mutate_comment(article_id, inv.caller, payload)
    except comments.CommentConflict as exc:
        raise InstructionError("instruction.version_conflict", str(exc)) from exc


def build_read(inv):
    from . import actions, settings, dependencies
    article_id = _readable(inv)
    if inv.name == "GetArticleBuildSettings":
        return {"settings": settings.load_article_settings(article_id)}
    if inv.name == "GetArticleBuildPreflight":
        return {"preflight": dependencies.dependency_preflight(article_id)}
    return {"build": actions.build_status(article_id)}


def update_settings(inv):
    from . import workspace
    from management_portal.web import web_resources
    article_id = _readable(inv)
    editor = workspace.ArticleWorkspaceEditor(article_id, inv.caller, notify_index=web_resources._notify_resource_index)
    return {"settings": editor.apply("settings", {k: v for k, v in inv.arguments.items() if k != "article_id"})}


def build_action(inv):
    from . import actions
    from management_portal.hatg.contracts import InstructionError
    article_id = _readable(inv)
    action, field = {"CompileArticle": ("compile", "build"), "StopArticleBuild": ("stop", "build"),
                     "InstallArticleDependencies": ("install-dependencies", "installation")}[inv.name]
    payload = {k: v for k, v in inv.arguments.items() if k != "article_id"}
    try:
        return {field: actions.build_action(article_id, inv.caller, action, payload)}
    except RuntimeError as exc:
        message, log = actions.build_failure(exc)
        raise InstructionError("instruction.unprocessable", message, details={"log": log},
                               commit_state="unknown") from exc


HANDLERS.update({"ListArticleComments": list_comments, "ApplyArticleCommentAction": mutate_comment,
    "GetArticleBuildSettings": build_read, "GetArticleBuildPreflight": build_read, "GetArticleBuild": build_read,
    "UpdateArticleBuildSettings": update_settings, "CompileArticle": build_action,
    "StopArticleBuild": build_action, "InstallArticleDependencies": build_action})
