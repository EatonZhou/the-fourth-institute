"""浏览器兼容单元：一起到达 Release 的文件组。

:module: operations.deployment
:design: decision_08bb2d9141f9
:importance: P1
"""
from functools import cache
import json
from pathlib import Path
from shutil import copyfile
import re

from scripts import portal_release_units as units

ROOT = Path(__file__).resolve().parents[2]
MODULE = 'management_portal/static/portal_chat_workspace.mjs'
ENTRY = 'management_portal/static/portal_chat_workspace.js'
SEARCH = 'management_portal/static/chat_workspace_search.js'


@cache
def _formal_units():
    return units.release_units(ROOT)


def expand(*paths, root=ROOT):
    return set(units.expand_release_unit_paths(paths, root, _formal_units() if root == ROOT else None))


def copy_sources(root, *names):
    for name in names:
        target = root / name
        target.parent.mkdir(parents=True, exist_ok=True)
        copyfile(ROOT / name, target)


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
        (static / name).write_text('')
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
    closure = expand(page)
    assert management | {'management_portal/static/portal_management.mjs',
                         'management_portal/static/portal_management_layout.mjs',
                         'management_portal/static/portal_management_page.mjs'} <= closure
    for selected in closure:
        assert expand(selected) == closure
    schemes = expand('management_portal/static/portal_permission_schemes.mjs')
    assert {'management_portal/static/portal_permission_schemes.js',
            'management_portal/static/portal_permission_schemes_lookups.mjs',
            'management_portal/static/portal_permission_schemes_lookups.js'} < schemes
    assert schemes.isdisjoint(closure)
    for selected in schemes:
        assert expand(selected) == schemes
    assert 'management_portal/static/portal_management_backend.js' not in expand('management_portal/static/portal_management.js')


def test_page_scripts_publish_with_their_page():
    """选中 Paper、Article、Repo、首页或组件演示页的任一脚本、样式或页面本身时，页面与它按名加载的全部脚本和样式整组发布"""
    pages = {
        'features/paper/templates/paper.html': 'paper',
        'features/article/templates/article_workspace.html': 'article_workspace',
        'features/repo/templates/repo_workspace.html': 'repo_workspace',
        'features/projects/templates/projects.html': 'project',
        'features/backup/templates/resource_backup.html': 'resource_backup',
        'web/templates/index.html': 'home',
        'features/test_framework/templates/test_demo_components.html': 'test_demo_components',
    }
    for document, prefix in pages.items():
        page = 'management_portal/' + document
        owner = (ROOT / page).parents[1]
        asset = owner / 'static' / (prefix + '.js')
        if not asset.is_file():
            asset = ROOT / 'management_portal/static' / (prefix + '.js')
        peers = expand(asset.relative_to(ROOT).as_posix())
        assert page in peers
        if 'data-portal-feature-page' in (ROOT / page).read_text():
            assert any(path.endswith('_page.mjs') for path in peers)
            assert (owner / 'feature.py').relative_to(ROOT).as_posix() in peers
    assert 'knowledge_board_lan/knowledge_board.html' in expand('management_portal/static/knowledge_board.js')
    assert ENTRY not in expand('management_portal/features/repo/static/repo_workspace.js')


def test_page_unit_follows_the_page_of_the_published_tree(tmp_path):
    """页面单元按被发布源码树中页面的脚本标签取文件；页面不再加载的旧模块不随行，已删除的模块不阻止发布"""
    static = tmp_path / 'management_portal/static'
    static.mkdir(parents=True)
    feature = tmp_path / 'management_portal/features/repo'
    copy_sources(tmp_path, 'management_portal/features/repo/feature.py')
    (feature / 'templates').mkdir(parents=True)
    (feature / 'static').mkdir()
    (tmp_path / 'management_portal/features/repo/templates/repo_workspace.html').write_text(
        '<link rel="stylesheet" href="/static/repo_workspace.css" />'
        '<script src="/static/portal_ui.js"></script>'
        '<!-- release-peer --><script src="/static/repo_workspace_new.js" defer></script>'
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
    core = 'management_portal/static/'
    report = 'management_portal/features/home_report/'
    paths = {core + name for name in ('home_dialogue.js', 'home_map_view.js', 'project_map.js', 'frontier.js')}
    paths.update({report + 'static/home_report.js', report + 'feature.py',
                  'management_portal/web/templates/index.html'})
    copy_sources(tmp_path, *paths, 'management_portal/web/release_units.json',
                 report + 'release_units.json', 'management_portal/features/projects/feature.py',
                 report + 'report.py', ENTRY)
    for selected in paths:
        assert expand(selected, root=tmp_path) == paths


def test_new_feature_follows_its_manifest_template_and_static_imports(tmp_path):
    """Discover a new feature in the selected tree, without prefix or whole-directory coupling."""
    base = Path('management_portal/features/atlas')
    owner = tmp_path / base
    static = owner / 'static'
    (static / 'maps').mkdir(parents=True)
    (owner / 'templates').mkdir()
    manifest = owner / 'feature.py'
    manifest.write_text("FEATURE = {'key': 'atlas', 'title': 'Atlas', 'frontend': "
                        "{'page_modules': {'board': ('maps/start.mjs',)}}}")
    (owner / 'templates/sky.html').write_text(
        '<script data-portal-feature-page="board"></script><link href="/static/colors.css?v=1">')
    (static / 'maps/start.mjs').write_text('import "./legend.mjs";\nimport "../plot.js";\n')
    for name in ('maps/legend.mjs', 'plot.js', 'colors.css', 'maps/start_unrelated.js'):
        (static / name).touch()
    peers = {str(base / p) for p in ('feature.py', 'templates/sky.html', 'static/maps/start.mjs',
                                     'static/maps/legend.mjs', 'static/plot.js', 'static/colors.css')}
    for member in peers:
        assert expand(member, root=tmp_path) == peers
    manifest.unlink()
    assert expand(str(base / 'templates/sky.html'), root=tmp_path) == {str(base / 'templates/sky.html')}


def test_release_declarations_are_read_from_the_installed_owner(tmp_path):
    """Only installed owners contribute explicit cross-owner compatibility edges."""
    web = tmp_path / 'management_portal/web'
    web.mkdir(parents=True)
    (web / 'base.py').touch()
    group = 'shared:display'
    (web / 'release_units.json').write_text(json.dumps({'groups': {group: {'files': ['management_portal/web/base.py']}}}))
    feature = tmp_path / 'management_portal/features/new_surface'
    feature.mkdir(parents=True)
    (feature / 'display.css').touch()
    peer = 'management_portal/features/new_surface/display.css'
    (feature / 'release_units.json').write_text(json.dumps({'groups': {group: {'files': [peer]}}}))
    script = 'management_portal/web/base.py'
    assert expand(script, root=tmp_path) == {script}
    (feature / 'feature.py').write_text("FEATURE = {'key': 'new_surface', 'title': 'Surface'}")
    assert expand(peer, root=tmp_path) == {script, peer}
