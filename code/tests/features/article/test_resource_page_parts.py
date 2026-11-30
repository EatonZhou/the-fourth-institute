"""Paper、Article 与 Repo 页面由根脚本和它创建的模块脚本组成。

:module: workbench.preview
:importance: P1
"""
from __future__ import annotations

import re

from management_portal.web import frontend_assets, http_static_files


def test_article_page_scripts_are_served_as_its_public_assets():
    """The original Article scripts and style are public. The page entry requires a session."""
    catalog = frontend_assets.catalog()
    routes = http_static_files.routes()
    entry = catalog.installed["article"].page_modules["article_workspace"][0]
    source = catalog.static("/static/" + entry).read_text()
    modules = re.findall(r'^import "\./(article_workspace[\w]*\.js)";', source, re.M)
    assert "article_workspace.js" in modules and "article_workspace_git.js" in modules
    public = {r.path for r in routes if r.phase == "public" and r.path.startswith("/static/article_workspace")}
    assert public == {"/static/article_workspace.css", *("/static/" + name for name in modules)}
    assert not any(route.matches("GET", "/static/" + entry, "public") for route in routes)
