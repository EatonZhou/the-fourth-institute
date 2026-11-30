"""浏览器兼容单元：一起到达 Release 的文件组。

:module: operations.deployment
:design: decision_08bb2d9141f9
:importance: P1
"""
from pathlib import Path
import re

from scripts import portal_release_units as units

ROOT = Path(__file__).resolve().parents[2]
MODULE = 'management_portal/static/portal_chat_workspace.mjs'
ENTRY = 'management_portal/static/portal_chat_workspace.js'
SEARCH = 'management_portal/static/chat_workspace_search.js'


def expand(*paths, root=ROOT):
    return set(units.expand_release_unit_paths(paths, root))


def test_chat_entry_modules_and_their_group_list_publish_together():
    """Chat 与脚本组完整发布；共享 Preview 引用使 Lineage/Home 兼容单元一起闭合。"""
    modules = {path.relative_to(ROOT).as_posix()
               for path in (ROOT / 'management_portal/static').glob('chat_workspace_*.js')}
    assert SEARCH in modules
    expected = expand(ENTRY)
    assert {MODULE, ENTRY, *modules} <= expected
    assert {'management_portal/web/templates/lineage.html', 'management_portal/static/portal_preview_runtime.js',
            'management_portal/features/home_report/static/home_report.js'} <= expected
    assert 'management_portal/features/repo/static/repo_workspace.js' not in expected
    for selected in (SEARCH, ENTRY, MODULE):
        assert expand(selected) == expected


def test_chat_unit_follows_the_group_list_of_the_published_tree(tmp_path):
    """Chat 单元按被发布的源码树中的脚本组清单取模块；清单中已删除的模块不阻止发布"""
    static = tmp_path / 'management_portal/static'
    static.mkdir(parents=True)
    (tmp_path / MODULE).write_text('import part from "./chat_workspace_new.mjs";\n// @classic\nexport default part;\n')
    (static / 'chat_workspace_new.mjs').write_text('// @classic Foo\nexport default {};\n')
    for name in ('chat_workspace_new.js', 'portal_chat_workspace.js', 'chat_workspace_unlisted.js'):
        directory = feature / 'static' if name in ('repo_workspace.css', 'repo_workspace.js') else static
        (directory / name).write_text('')
    assert expand(ENTRY, root=tmp_path) == {
        ENTRY, MODULE, 'management_portal/static/chat_workspace_new.js',
        'management_portal/static/chat_workspace_new.mjs'}


def test_workbench_root_and_parts_publish_together():
    """选中工作台根脚本或任一部件时，模块及经典脚本的对应版本整组发布。"""
    scripts = set(units.script_group_unit(ROOT, 'portal-workbench'))
    assert 'management_portal/static/portal_workbench.js' in scripts
    assert 'management_portal/static/portal_workbench.mjs' in scripts
    assert 'management_portal/static/portal_workbench_storage.mjs' in scripts
    release = expand('management_portal/static/portal_workbench.mjs')
    assert scripts <= release
    for selected in scripts:
        assert expand(selected) == release


def test_workspace_surface_root_and_parts_publish_together():
    """选中工作区界面根脚本或任一部件时，模块及经典脚本的对应版本整组发布。"""
    scripts = set(units.script_group_unit(ROOT, 'portal-workspace-surface'))
    files = {path.relative_to(ROOT).as_posix()
             for path in (ROOT / 'management_portal/static').glob('portal_workspace_surface*')
             if path.suffix in {'.js', '.mjs'}}
    assert scripts == files | {'management_portal/static/portal_document_statistics.js',
                               'management_portal/static/portal_document_statistics.mjs'}
    for selected in scripts:
        assert expand(selected) == scripts


def test_management_panel_and_scheme_page_publish_with_their_parts():
    """选中 Portal 管理页、其根脚本或任一部件脚本时，页面加载的管理脚本与页面整组发布；权限方案的根脚本和部件脚本也整组发布；按需导入的管理模块不随行"""
    page = 'management_portal/web/templates/portal_management.html'
    html = (ROOT / page).read_text(encoding='utf-8')
    management = {page, *(f'management_portal{source}' for source in
                          re.findall(r'(?:src|href)="(/static/portal_management[a-z_]*\.(?:js|css))"', html))}
    closure = set(units.native_frontend_unit(ROOT, 'portal_management_page.mjs'))
    assert {'management_portal/static/portal_management.mjs',
            'management_portal/static/portal_management_layout.mjs'} <= closure
    management.update(closure)
    for selected in management:
        assert expand(selected) == management
    schemes = set(units.native_frontend_unit(ROOT, 'portal_permission_schemes.mjs'))
    assert {'management_portal/static/portal_permission_schemes.mjs',
            'management_portal/static/portal_permission_schemes.js'} < schemes
    for selected in schemes:
        assert expand(selected) == schemes
    assert 'management_portal/static/portal_management_backend.js' not in expand('management_portal/static/portal_management.js')


def test_page_scripts_publish_with_their_page():
    """选中 Paper、Article、Repo、首页或组件演示页的任一脚本、样式或页面本身时，页面与它按名加载的全部脚本和样式整组发布"""
    all_units = units.release_units(ROOT)
    for page, prefix in units.PAGES:
        unit = set(units.page_unit(ROOT, page, prefix))
        owner = (ROOT / page).parents[1]
        asset = owner / 'static' / (prefix + '.js')
        if not asset.is_file():
            asset = ROOT / 'management_portal/static' / (prefix + '.js')
        assert {page, asset.relative_to(ROOT).as_posix()} <= unit
        if 'data-portal-feature-page' in (ROOT / page).read_text():
            assert any(path.endswith('_page.mjs') for path in unit)
            assert (owner / 'feature.py').relative_to(ROOT).as_posix() in unit
        for selected in unit:
            assert unit <= set(units.expand_release_unit_paths([selected], ROOT, all_units)), (page, selected)
    assert ENTRY not in expand('management_portal/features/repo/static/repo_workspace.js')


def test_page_unit_follows_the_page_of_the_published_tree(tmp_path):
    """页面单元按被发布源码树中页面的脚本标签取文件；页面不再加载的旧模块不随行，已删除的模块不阻止发布"""
    static = tmp_path / 'management_portal/static'
    static.mkdir(parents=True)
    feature = tmp_path / 'management_portal/features/repo'
    (feature / 'templates').mkdir(parents=True)
    (feature / 'static').mkdir()
    (tmp_path / 'management_portal/features/repo/templates/repo_workspace.html').write_text(
        '<link rel="stylesheet" href="/static/repo_workspace.css" />'
        '<script src="/static/portal_ui.js"></script>'
        '<script src="/static/repo_workspace_new.js" defer></script>'
        '<script src="/static/repo_workspace_removed.js" defer></script>'
        '<script src="/static/repo_workspace.js" defer></script>')
    for name in ('repo_workspace.css', 'portal_ui.js', 'repo_workspace_new.js', 'repo_workspace.js', 'repo_workspace_unlisted.js'):
        directory = feature / 'static' if name in ('repo_workspace.css', 'repo_workspace.js') else static
        (directory / name).write_text('')
    assert expand('management_portal/features/repo/static/repo_workspace.js', root=tmp_path) == {
        'management_portal/features/repo/templates/repo_workspace.html', 'management_portal/features/repo/static/repo_workspace.css',
        'management_portal/static/repo_workspace_new.js', 'management_portal/features/repo/static/repo_workspace.js'}


def test_lineage_and_server_publications_stay_apart_from_the_chat():
    """Lineage/Chat 共享浏览器运行时闭合，服务端发布仍不携带浏览器单元。"""
    lineage = expand('management_portal/static/lineage_workbench.js')
    assert 'management_portal/web/templates/lineage.html' in lineage
    assert {ENTRY, MODULE, SEARCH} <= lineage
    assert expand('management_portal/web/serve_management_portal.py') == {'management_portal/web/serve_management_portal.py'}
    assert expand('scripts/tfi_dev.py') == {'scripts/tfi_dev.py'}


def test_resident_menu_parts_publish_with_the_lazy_loader():
    """Menu 部件、入口和加载清单一起发布，包括由 Lineage 修改间接带入的部件。"""
    loader = 'management_portal/static/portal_nav.js'
    menu = {path.relative_to(ROOT).as_posix()
            for path in (ROOT / 'management_portal/static').glob('portal_resident_menu*')
            if path.suffix in {'.js', '.css'}}
    assert 'management_portal/static/portal_resident_menu_memory.js' in menu
    for selected in (*menu, loader, 'management_portal/static/lineage_templates_resident_settings.js'):
        assert menu | {loader} <= expand(selected), selected


def test_home_display_publishes_with_native_surface_contracts(tmp_path):
    """Home 适配器、宿主与原生地图生命周期接口一起发布，服务端和 Chat 保持独立。"""
    paths = set(units.HOME_DISPLAY_RELEASE_UNIT)
    for filename in paths | {'management_portal/features/home_report/report.py', ENTRY}:
        file = tmp_path / filename
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text('')
    for selected in ('management_portal/static/home_dialogue.js',
                     'management_portal/static/home_map_view.js',
                     'management_portal/static/project_map.js',
                     'management_portal/static/frontier.js',
                     'management_portal/features/home_report/static/home_report.js'):
        assert expand(selected, root=tmp_path) == paths
