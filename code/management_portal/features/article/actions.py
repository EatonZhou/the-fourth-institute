"""Article comment and build operations shared by HTTP and instruction adapters.

Authentication/read authorization belong to the entry's Resource check. These
operations retain the existing collaboration and author checks at the owner.
"""
import time
from management_portal import permission_system
from . import comments, workspace, build, build_results, dependencies


def list_comments(article_id, actor):
    from management_portal.permission_system import record_access
    writable = permission_system.allows(actor, "UpdateResource", {"resource_id": article_id})
    enabled = permission_system.enforcement_enabled()
    threads = comments.list_threads(article_id)
    for thread in threads:
        for item in thread["messages"]:
            item["can_edit"] = bool(writable and not item.get("deleted")
                                    and record_access.matches_record(actor, (item.get("author"),), enabled=enabled))
    return {"threads": threads, "actor": actor, "can_write": writable}


def require_comment_write(article_id, actor):
    if not permission_system.allows(actor, "UpdateResource", {"resource_id": article_id}):
        raise PermissionError("没有评论此 Article 的权限")


def mutate_comment(article_id, actor, payload):
    require_comment_write(article_id, actor)
    return {"thread": comments.mutate(article_id, actor, payload)}


def build_status(article_id):
    result = build_results.load_article_build_report(article_id)
    if result.get("pdf_available"):
        result["pdf_url"] = f"/api/articles/{article_id}/pdf"
    return result


def build_action(article_id, actor, action, payload):
    workspace.require_write(article_id, actor)
    if action == "stop":
        return build.stop_article_compile(article_id)
    if action == "install-dependencies":
        if payload:
            raise ValueError("dependency installation accepts no package names or commands")
        return dependencies.install_article_dependencies(article_id)
    if action != "compile":
        raise ValueError("unknown Article build action")
    from_scratch = payload.get("from_scratch", False)
    if not isinstance(from_scratch, bool):
        raise ValueError("from_scratch must be a boolean")
    result = build.compile_article_pdf(article_id, from_scratch=from_scratch, active_file=payload.get("active_file"))
    result["pdf_url"] = f"/api/articles/{article_id}/pdf?v={result.get('pdf_version') or time.time_ns()}"
    return result


def build_failure(exc):
    message, _, details = str(exc).partition("\n")
    return message or "LaTeX compilation failed", details[-12000:]
