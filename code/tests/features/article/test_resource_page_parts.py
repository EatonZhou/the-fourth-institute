"""Paper、Article 与 Repo 页面由根脚本和它创建的模块脚本组成。

:module: workbench.preview
:importance: P1
"""
from __future__ import annotations

from pathlib import Path
import re
from types import SimpleNamespace


from management_portal.features.article import http as http_articles

ROOT = Path(__file__).resolve().parents[3] / "management_portal"
STATIC = ROOT / "static"

# page, its own scripts' prefix, the root script's module lookup
WORKBENCH_HOST_PARTS = {
    "article_workspace_monaco.js": ("PortalArticleWorkspaceMonaco", "article_workspace_layout.js"),
    "article_workspace_pdf.js": ("PortalArticleWorkspacePdf", "article_workspace_layout.js"),
    "article_workspace_tools.js": ("PortalArticleWorkspaceTools", "article_workspace_layout.js"),
    "repo_workspace_development.js": ("PortalRepoDevelopment", "repo_workspace_shell.js"),
}








def test_article_page_scripts_are_served_as_its_public_assets():
    """Article 页面加载的自有样式和脚本都登记为公开静态资源"""
    marker = object()
    portal = SimpleNamespace(RequestBodyTooLarge=Exception, _PUBLIC_PAGES_HTTP=SimpleNamespace(static=marker))
    public = {route.path for route in http_articles.routes(portal) if route.handler is marker}
    html = (ROOT / "features/article/templates/article_workspace.html").read_text(encoding="utf-8")
    assets = set(re.findall(r'(?:src|href)="(/static/article_workspace[a-z_]*\.(?:css|js))"', html))
    assert len(assets) > 2
    assert public == assets
