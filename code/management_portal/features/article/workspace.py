"""Mutations available to an editor of an Article workspace."""
from management_portal import permission_system
from management_portal.features.article import files, settings


def require_write(article_id: str, actor: str) -> None:
    if not permission_system.allows_roles(actor, [("@contributor", article_id)]):
        raise PermissionError("需要当前 Article 的协作权限才能修改。")


class ArticleWorkspaceEditor:
    """Authorize this request before accepting its potentially large upload."""

    def __init__(self, article_id, actor, *, notify_index):
        require_write(article_id, actor)
        self.article_id = article_id
        self.notify_index = notify_index

    def apply(self, action, payload):
        if action == "file":
            result = files.write_article_file(
                self.article_id, str(payload.get("path") or "").strip(),
                str(payload.get("content") or ""), expected_revision=payload.get("expected_revision"),
            )
        elif action == "entries":
            result = files.create_article_entry(
                self.article_id, str(payload.get("path") or "").strip(), str(payload.get("kind") or "").strip(),
            )
        elif action == "upload":
            result = files.upload_article_file(
                self.article_id, filename=str(payload.get("filename") or ""),
                data=bytes(payload.get("data_bytes") or b""), directory=str(payload.get("directory") or "").strip(),
            )
        elif action == "settings":
            result = settings.update_article_settings(self.article_id, payload)
        else:
            raise ValueError("unknown Article workspace edit")
        self.notify_index(resource_id=self.article_id, resource_type="article", kind="updated")
        return result
