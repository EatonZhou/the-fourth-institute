"""Browser compatibility units: groups of files that reach Release together.

A browser runtime split across an HTML shell and several scripts works only
when all of its files come from one revision. A publication that selects any
member of a unit therefore publishes the whole unit; files of the unit that
did not change add nothing to the commit.
"""
from __future__ import annotations

import re
from pathlib import Path, PurePosixPath
from typing import Iterable

from management_portal.web import script_groups

# A Lineage page is one browser runtime, even though its implementation is
# split across an HTML shell and lazily loaded modules. Publishing only one
# member can leave the Release DOM and JavaScript contracts at different
# revisions, so selecting any member captures the whole compatibility unit.
LINEAGE_WORKBENCH_RELEASE_UNIT = (
    'management_portal/web/templates/lineage.html',
    'management_portal/web/templates/hatg-panel.html',
    'management_portal/static/lineage_workbench.css',
    'management_portal/static/lineage_workbench.js',
    'management_portal/static/lineage_workbench_watchboard.js',
    'management_portal/static/lineage_workbench_state.js',
    'management_portal/static/lineage_workbench_controller.js',
    'management_portal/static/lineage_workbench_which_resident.js',
    'management_portal/static/lineage_workbench_chatrooms.js',
    'management_portal/static/lineage_workbench_resident_dialogs.js',
    'management_portal/static/lineage_workbench_preview_documents.js',
    'management_portal/static/lineage_workbench_preview_refresh.js',
    'management_portal/static/lineage_workbench_preview_rendering.js',
    'management_portal/static/lineage_workbench_preview_editing.js',
    'management_portal/static/lineage_workbench_preview_files.js',
    'management_portal/static/lineage_workbench_preview_links.js',
    'management_portal/static/lineage_workbench_preview_chat_links.js',
    'management_portal/static/lineage_workbench_preview.js',
    'management_portal/static/lineage_workbench_card_menus.js',
    'management_portal/static/lineage_workbench_sidebar_targets.js',
    'management_portal/static/lineage_workbench_sidebar_filters.js',
    'management_portal/static/lineage_workbench_sidebar_snapshot.js',
    'management_portal/static/lineage_workbench_sidebar_agent_list.js',
    'management_portal/static/lineage_workbench_sidebar_favorites.js',
    'management_portal/static/lineage_workbench_sidebar_reveal.js',
    'management_portal/static/lineage_workbench_sidebar.js',
    'management_portal/static/lineage_workbench_recent.js',
    'management_portal/static/lineage_workbench_location.js',
    'management_portal/static/lineage_workbench_chat_targets.js',
    'management_portal/static/lineage_workbench_selection.js',
    'management_portal/static/lineage_workbench_chat_detail.js',
    'management_portal/static/lineage_workbench_layout.js',
    'management_portal/static/lineage_workbench_editors.js',
    'management_portal/static/lineage_workbench_dialog_controls.js',
    'management_portal/static/portal_lineage_catalogs.js',
    'management_portal/static/portal_hatg_loader.js',
    # The shared navigation lazy-loads Resident Menu parts on every page.
    # Keep its module list with the menu factories, including indirect publishes
    # through the Lineage unit, so a new part cannot ship without its loader.
    'management_portal/static/portal_nav.js',
    'management_portal/static/portal_resident_menu_tabs.js',
    'management_portal/static/portal_resident_menu_resident.js',
    'management_portal/static/portal_resident_menu_transfer.js',
    'management_portal/static/portal_resident_menu_family.js',
    'management_portal/static/portal_resident_menu_group.js',
    'management_portal/static/portal_resident_menu_identity.js',
    'management_portal/static/portal_resident_menu_journal.js',
    'management_portal/static/portal_resident_menu_duties.js',
    'management_portal/static/portal_resident_menu_memory.js',
    'management_portal/static/portal_resident_menu_runtime.js',
    'management_portal/static/portal_resident_menu_events.js',
    'management_portal/static/portal_resident_menu.js',
    'management_portal/static/portal_resident_menu.css',
    'management_portal/static/portal_scope_menu.js',
    'management_portal/static/hatg_panel.css',
    'management_portal/static/hatg_panel_edges.css',
    'management_portal/static/hatg_panel_nodes.css',
    'management_portal/static/hatg_panel_navigation.css',
    'management_portal/static/hatg_panel_library.css',
    'management_portal/static/hatg_panel_inspector.css',
    'management_portal/static/hatg_panel_relations.css',
    'management_portal/static/hatg_panel_dialogs.css',
    'management_portal/static/hatg_panel_responsive.css',
    'management_portal/static/hatg_panel_effect_scripts.css',
    'management_portal/static/hatg_graph_model.js',
    'management_portal/static/hatg_lineage_state.js',
    'management_portal/static/hatg_program_edits.js',
    'management_portal/static/hatg_family_blocks.js',
    'management_portal/static/hatg_node_status.js',
    'management_portal/static/hatg_canvas_selection.js',
    'management_portal/static/hatg_function_block_menu.js',
    'management_portal/static/hatg_program_inspector_references.js',
    'management_portal/static/hatg_program_inspector_primitive_fields.js',
    'management_portal/static/hatg_program_inspector_delivery.js',
    'management_portal/static/hatg_program_inspector_observation.js',
    'management_portal/static/hatg_program_inspector_manual_events.js',
    'management_portal/static/hatg_program_inspector_saving.js',
    'management_portal/static/hatg_program_inspector_render.js',
    'management_portal/static/hatg_program_inspector.js',
    'management_portal/static/hatg_relations.js',
    'management_portal/static/hatg_layout.js',
    'management_portal/static/hatg_toolbar.js',
    'management_portal/static/hatg_graph_projection.js',
    'management_portal/static/hatg_graph_view.js',
    'management_portal/static/hatg_resident_runtime.js',
    'management_portal/static/hatg_workspace_results.js',
    'management_portal/static/hatg_resident_dialogs.js',
    'management_portal/static/hatg_lineage_dialogs.js',
    'management_portal/static/hatg_seeds.js',
    'management_portal/static/hatg_leader.js',
    'management_portal/static/hatg_graph_search.js',
    'management_portal/static/hatg_panel_lineage_loading.js',
    'management_portal/static/hatg_panel_template_shelf.js',
    'management_portal/static/hatg_panel_bindings.js',
    'management_portal/static/hatg_panel_mount.js',
    'management_portal/static/hatg_panel.js',
    'management_portal/static/hatg_panel_features.js',
    'management_portal/static/hatg_panel_state.js',
    'management_portal/static/lineage_program.js',
    'management_portal/static/lineage_primitive_definitions.json',
    'management_portal/static/lineage_primitive_inspector.js',
    'management_portal/static/lineage_invocation_inspector.js',
    'management_portal/static/lineage_element_fields.js',
    'management_portal/static/lineage_graph_layout.js',
    'management_portal/static/lineage_graph_viewport.js',
    'management_portal/static/lineage_graph_nodes.js',
    'management_portal/static/lineage_graph_element_index.js',
    'management_portal/static/lineage_graph_ports.js',
    'management_portal/static/lineage_graph_hover.js',
    'management_portal/static/lineage_graph_edge_routes.js',
    'management_portal/static/lineage_graph_edges.js',
    'management_portal/static/lineage_graph_minimap.js',
    'management_portal/static/lineage_graph_function_blocks.js',
    'management_portal/static/lineage_graph_camera.js',
    'management_portal/static/lineage_graph_selection.js',
    'management_portal/static/lineage_graph_wiring.js',
    'management_portal/static/lineage_graph_quick_fork.js',
    'management_portal/static/lineage_graph_drag.js',
    'management_portal/static/lineage_graph_cards.js',
    'management_portal/static/lineage_graph_canvas_events.js',
    'management_portal/static/lineage_graph_render.js',
    'management_portal/static/lineage_graph.js',
    'management_portal/static/lineage_templates_dialogs.js',
    'management_portal/static/lineage_templates_shelf.js',
    'management_portal/static/lineage_templates_resident_settings.js',
    'management_portal/static/lineage_templates_application.js',
    'management_portal/static/lineage_templates_editing.js',
    'management_portal/static/lineage_templates_editor_draft.js',
    'management_portal/static/lineage_templates_editor_pages.js',
    'management_portal/static/lineage_templates_editor_elements.js',
    'management_portal/static/lineage_templates_editor_inspector.js',
    'management_portal/static/lineage_templates_editor_actions.js',
    'management_portal/static/lineage_templates.js',
    'management_portal/static/lineage_function_blocks.css',
)

# Compatibility units follow the browser dependency graph in the selected tree.

SCRIPT_GROUPS = 'management_portal/script_groups.json'
CLASSIC_GENERATOR = 'scripts/build_portal_classic_scripts.py'
GROUP_RESOLVER = 'management_portal/web/script_groups.py'
CHAT_WORKSPACE_GROUP = 'chat-workspace'
PART_SCRIPT_GROUPS = ('portal-workbench', 'portal-workspace-surface', 'lineage-workbench')


def chat_workspace_unit(root: Path) -> tuple[str, ...]:
    return script_group_unit(root, CHAT_WORKSPACE_GROUP)


def script_group_unit(root: Path, group: str) -> tuple[str, ...]:
    static = root / 'management_portal/static'
    if not (static / script_groups.entrypoint(group)).is_file():
        return ()
    bridges, modules = script_groups.assets(group, static)
    return (
        *(f'management_portal{url}' for url in bridges),
        *(f'management_portal/static/{name}' for name in modules),
    )


# The Paper, Article, Repo and Projects pages each load their root script after
# the module scripts it creates its parts from, and the Knowledge board its root
# script after the part scripts that share its globals; the home and component
# demo pages keep their style sheets, and the demo page its script, in static
# files. The page lists them, so the page and every script and style sheet it
# loads by the page's prefix are one unit.
PAGES = (
    ('management_portal/features/paper/templates/paper.html', 'paper'),
    ('management_portal/features/article/templates/article_workspace.html', 'article_workspace'),
    ('management_portal/features/repo/templates/repo_workspace.html', 'repo_workspace'),
    ('management_portal/features/projects/templates/projects.html', 'project'),
    ('management_portal/features/backup/templates/resource_backup.html', 'resource_backup'),
    ('management_portal/web/templates/index.html', 'home'),
    ('management_portal/features/test_framework/templates/test_demo_components.html', 'test_demo_components'),
    ('knowledge_board_lan/knowledge_board.html', 'knowledge_board'),
)

# Reader assets are loaded after the Paper page opens (dynamic import or a
# separately served reader surface), so HTML tags alone cannot close the unit.
PAGE_RUNTIME_FILES = {
    'management_portal/web/templates/index.html': (
        'management_portal/static/home_daily_news.js',
        'management_portal/static/home_status_markup.js',
    ),
    'management_portal/features/paper/templates/paper.html': (
        'management_portal/features/paper/static/paper_fullscreen_reader.js',
        'management_portal/static/paper_pdfjs_viewer.css',
        'management_portal/features/paper/static/paper_reader_http_transport.js',
    ),
}


def page_unit(root: Path, page: str, prefix: str) -> tuple[str, ...]:
    """The page and the static scripts and style sheets it loads whose names start with ``prefix``."""
    document = root / page
    if not document.is_file():
        return ()
    html = document.read_text(encoding='utf-8')
    owner = document.parent.parent
    files = [document]
    if marker := re.search(r'data-portal-feature-page="([^"]+)"', html):
        from management_common.distribution.feature_manifest import installed_features

        feature = next(f for f in installed_features(owner.parent) if f.key == owner.name)
        entries = feature.frontend.page_modules[marker[1]]
        files.append(owner / 'feature.py')
        files.extend(root / name for name in native_frontend_unit(root, *entries, leaf_root=owner / 'static')
                     if (root / name).is_relative_to(owner))
    names = re.findall(rf'(?:src|href)="/static/({re.escape(prefix)}[a-z_]*\.(?:js|css))"', html)
    for name in names:
        file = owner / 'static' / name
        files.append(file if file.is_file() else root / 'management_portal/static' / name)
    files.extend(root / path for path in PAGE_RUNTIME_FILES.get(page, ()))
    return tuple(dict.fromkeys(file.relative_to(root).as_posix() for file in files if file.is_file()))



# The Portal Management panel (portal_management.js) and the permission scheme
# page (portal_permission_schemes.js) create their parts from module scripts
# loaded before them, so each root script and its parts are one unit: the
# management scripts portal_management.html loads, with the page, and every
# portal_permission_schemes script. The management panel's other modules,
# which it imports when a section opens, stay outside.
MANAGEMENT_PAGE = ('management_portal/web/templates/portal_management.html', 'portal_management')
PERMISSION_SCHEMES_PREFIX = 'portal_permission_schemes'

# Home embeds the native map surfaces through adapters. The host and adapters
# must reach Release with the native lifecycle/focus interfaces they consume;
# their different filename prefixes are not captured by page_unit alone.
HOME_DISPLAY_RELEASE_UNIT = (
    'management_portal/web/templates/index.html',
    'management_portal/web/frontend_assets.py',
    'management_portal/web/http_portal_pages.py',
    'management_portal/web/http_static_files.py',
    'management_portal/static/portal_page_entry.js',
    'management_portal/static/portal_feature_modules.js',
    'management_portal/static/home_daily_news.js',
    'management_portal/static/home_status_markup.js',
    'management_portal/static/home_dialogue.js',
    'management_portal/static/home_dialogue_state.js',
    'management_portal/static/portal_file_preview.js',
    'management_portal/static/portal_file_preview.css',
    'management_portal/static/portal_display_protocol.js',
    'management_portal/static/portal_preview_runtime.js',
    'management_portal/static/portal_preview_renderers.js',
    'management_portal/static/home_dialogue.css',
    'management_portal/features/home_report/feature.py',
    'management_portal/features/home_report/static/home_report.js',
    'management_portal/static/home_report.css',
    'management_portal/static/home_explanation.js',
    'management_portal/static/home_explanation.css',
    'management_portal/features/home_report/static/home_explanation_authoring.md',
    'management_portal/static/home_map_view.js',
    'management_portal/static/project_map.js',
    'management_portal/static/project_map.css',
    'management_portal/static/project_map_drawer.js',
    'management_portal/static/project_map_layout.js',
    'management_portal/static/frontier.js',
)


def prefix_unit(root: Path, prefix: str) -> tuple[str, ...]:
    """The static scripts named ``prefix``.js or ``prefix``_*.js, as source paths under ``root``."""
    static = root / 'management_portal/static'
    return tuple(sorted(f'management_portal/static/{path.name}' for path in static.glob(f'{prefix}*.js')
                        if path.stem == prefix or path.stem.startswith(f'{prefix}_')))


def feature_frontend_units(root: Path) -> tuple[tuple[str, ...], ...]:
    """Publish each feature's declared/frontend files as one unit."""
    units = []
    for manifest in sorted((root / "management_portal/features").glob("*/feature.py")):
        feature = manifest.parent
        resources = (manifest, feature / "translations.json",
                     *sorted((feature / "static").rglob("*")),
                     *sorted((feature / "templates").rglob("*")))
        units.append(tuple(path.relative_to(root).as_posix() for path in resources if path.is_file()))
    return tuple(units)


def native_frontend_unit(root: Path, *entries: str, leaf_root: Path | None = None) -> tuple[str, ...]:
    """A lazy entry and its deployable dependencies, including classic callers."""
    paths = {}
    stable_entries = {
        'portal_signed_in_shell.mjs', 'portal_account_surface.mjs',
        'portal_foundation.mjs', 'portal_shell.mjs', 'portal_workbench.mjs',
        'portal_workspace_surface.mjs', 'portal_chat_workspace.mjs', 'lineage_workbench_controller.mjs',
        'portal_detail_surface.mjs', 'portal_resident_avatar.mjs', 'portal_user_avatar.mjs',
        'portal_code_editor.mjs', 'portal_resident_discovery_service.mjs',
    }
    imports = re.compile(r"""(?m)^(?:import|export)\s+(?:[^;'"\n]+?\s+from\s+)?["'](?:/static/|\./)([^"']+)["']""")
    sources = root / 'management_portal'
    roots = (sources / 'static', sources / 'test_framework/page',
             sources / 'features/test_framework/page',
             *(feature / 'static' for feature in (sources / 'features').glob('*')))

    def visit(name):
        path = next((folder / name for folder in roots if (folder / name).is_file()), None)
        if path is None or path in paths or (name in stable_entries and name not in entries):
            return
        source = path.read_text(encoding='utf-8')
        if path.suffix == '.js' and path.parent != leaf_root and name not in entries and not re.search(r'(?m)^(?:import|export) ', source):
            return
        paths[path] = None
        for dependency in imports.findall(source):
            visit(dependency)
        bridge = path.with_suffix('.js')
        if path.suffix == '.mjs' and '// @classic' in source and bridge.is_file():
            paths[bridge] = None

    for name in entries:
        visit(name)
    return tuple(path.relative_to(root).as_posix() for path in paths)


def release_units(root: Path) -> tuple[tuple[str, ...], ...]:
    frontier = (
        'management_portal/web/templates/frontier.html',
        'management_portal/static/frontier_entry.js',
        'management_portal/static/frontier.js',
        'management_portal/static/frontier_model.js',
        'management_portal/static/frontier_graph.js',
        'management_portal/static/frontier_template.js',
        'management_portal/static/frontier.css',
        'management_portal/static/hatg_graph_view.js',
        'management_portal/static/project_map.js',
    )
    entry_tools = (GROUP_RESOLVER, CLASSIC_GENERATOR, SCRIPT_GROUPS)
    public_entries = (
        (
            'management_portal/web/templates/login.html', 'management_portal/web/templates/login_verify.html',
            'management_portal/web/templates/forgot_password.html', 'management_portal/web/templates/reset_password.html',
            'management_portal/web/http_public_pages.py',
            'management_portal/static/portal_login.mjs', 'management_portal/static/portal_public_login.mjs',
            'management_portal/static/portal_foundation.mjs',
        ),
        ('management_portal/web/templates/join.html', *native_frontend_unit(root, 'portal_join.mjs')),
        ('management_portal/web/templates/user_guide.html', 'management_portal/static/portal_user_guide.mjs'),
    )
    native_panels = (
        native_frontend_unit(root, 'portal_account_surface.mjs'),
        native_frontend_unit(root, 'portal_signed_in_shell.mjs'),
        ('management_portal/web/templates/index.html', *native_frontend_unit(root, 'home_page_shell.mjs')),
        ('management_portal/web/templates/lineage.html', *native_frontend_unit(root, 'lineage_page_shell.mjs')),
        ('management_portal/web/templates/template_workshop.html', *native_frontend_unit(root, 'template_workshop_shell.mjs')),
        *(native_frontend_unit(root, script) for script in (
            'portal_detail_surface.mjs', 'portal_resident_avatar.mjs', 'portal_user_avatar.mjs',
            'portal_code_editor.mjs', 'portal_resident_discovery_service.mjs',
        )),
        ('management_portal/web/templates/workbenches.html',
         *native_frontend_unit(root, 'workbenches_entry.mjs')),
        ('management_portal/web/templates/portal_management.html', *native_frontend_unit(root, 'portal_management_page.mjs')),
        ('management_portal/web/templates/settings.html', *native_frontend_unit(root, 'settings_page.mjs')),
        ('management_portal/web/templates/principal_backpack.html', *native_frontend_unit(root, 'principal_backpack_page.mjs')),
        ('management_portal/web/templates/resource_catalog.html', *native_frontend_unit(root, 'resource_catalog_page.mjs')),
        native_frontend_unit(root, 'portal_permission_schemes.mjs'),
        native_frontend_unit(root, 'portal_resident_menu_host.mjs', 'portal_chat_navigation.mjs'),
        native_frontend_unit(root, 'portal_detail_navigation.mjs', 'principal_backpack.mjs', 'portal_scope_menu.mjs'),
        native_frontend_unit(root, 'portal_resource_navigation.mjs'),
        native_frontend_unit(root, 'portal_agent_inbox.mjs', 'portal_mailbox_alerts.mjs'),
        native_frontend_unit(root, 'hatg_panel.js', 'template_workshop_entry.js'),
        ('management_portal/features/wall/templates/wall.html', 'management_portal/features/test_framework/page/test_native_view.html',
         *native_frontend_unit(root, 'wall_native_entry.mjs', 'test_native_entry.mjs')),
    )
    return (*native_panels, LINEAGE_WORKBENCH_RELEASE_UNIT, frontier, HOME_DISPLAY_RELEASE_UNIT, entry_tools, *public_entries, chat_workspace_unit(root),
            *(script_group_unit(root, group) for group in PART_SCRIPT_GROUPS),
            *(page_unit(root, page, prefix) for page, prefix in PAGES),
            page_unit(root, *MANAGEMENT_PAGE), prefix_unit(root, PERMISSION_SCHEMES_PREFIX))


def expand_release_unit_paths(paths: Iterable[str], root: Path,
                              units: Iterable[tuple[str, ...]] | None = None) -> tuple[str, ...]:
    """Close the selected source paths over every unit one of them belongs to.

    Units can share files, so the closure repeats until no unit adds a file.
    Only members present under ``root`` are added; a member removed from the
    source does not block the others.
    """
    expanded = {PurePosixPath(path).as_posix().rstrip('/') for path in paths}
    units = tuple(release_units(root) if units is None else units)
    grown = True
    while grown:
        grown = False
        for unit in units:
            if any(member == selected or member.startswith(selected + '/')
                   for selected in expanded for member in unit):
                added = {member for member in unit if (root / member).is_file()} - expanded
                expanded |= added
                grown = grown or bool(added)
    return tuple(sorted(expanded))
