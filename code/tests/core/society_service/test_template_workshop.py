"""The workshop UI exercises the real template, assistant and workspace-file instructions.

:module: platform.core
"""
import json
import mimetypes
import os
from pathlib import Path
import subprocess
import threading
import pytest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from tests.support.isa_test_support import ok
from tests.support.lineage_lifecycle_test_support import lineage as lineage  # noqa: F401
from tests.support.lineage_lifecycle_test_support import future_creation_store as future_creation_store  # noqa: F401


ROOT = Path(__file__).resolve().parents[3]


def test_workshop_draft_semantics():
    # Each script registers its own node:test cases. Run them directly so a
    # parallel pytest shard doesn't launch another pool of Node workers.
    for script in ("template_workshop.cjs", "duty_workshop_history.cjs"):
        result = subprocess.run(
            ["node", str(ROOT / "tests/core/javascript" / script)],
            cwd=ROOT, capture_output=True, text=True, timeout=60,
        )
        assert result.returncode == 0, f"{script}\n{result.stdout}{result.stderr}"


@pytest.mark.parametrize('script', ['template_workshop.browser.cjs', 'template_workshop_reload.browser.cjs',
                                   'template_placement.browser.cjs', 'family_roles.browser.cjs', 'workshop_views.browser.cjs',
                                   'workshop_template_menu.browser.cjs','workshop_family_current.browser.cjs','template_bindings.browser.cjs',
                                   'workshop_assistant_fixed.browser.cjs','workshop_interactions.browser.cjs','workshop_v29.browser.cjs','workshop_v29_reload.browser.cjs',
                                   'workshop_v30.browser.cjs','workshop_toolbar.browser.cjs'], ids=['editing', 'reload', 'placement', 'roles', 'views','template-menu','family-current','bindings','assistant-fixed','interactions','v29','v29-reload','v30','toolbar'])
def test_workshop_browser_with_real_instructions(lineage, script, monkeypatch):
    from management_portal.society_service.templates import marketplace
    # Exercise the publisher and reader paths with ordinary template owners.
    monkeypatch.setattr(marketplace, "is_admin", lambda actor: False)
    from management_portal.society_service import principal_hierarchy_domain; from management_portal.society_service.lineage import reads as lineage_reads
    without_personal = lineage_reads.list_lineages('sample_admin')
    assert not any(row['lineage_membership'] == 'personal' for row in without_personal['lineages'])
    personal = principal_hierarchy_domain.ensure_personal_ama('sample_admin','sample_admin')
    principal_hierarchy_domain.ensure_personal_assistant('sample_admin',personal['resident_id'],'sample_admin')
    before = ok('GetLineage', {'lineage_id':personal['lineage_id']})['lineage']
    family_before = next(block['family'] for block in before['function_blocks'] if block.get('family',{}).get('personal_ama_id'))
    family_id = ''
    if script == 'workshop_family_current.browser.cjs':
        from management_portal.society_service.templates.registry import template_id
        family_id = template_id('family')

    html = (ROOT / 'management_portal/web/templates/template_workshop.html').read_text()
    fragment = (ROOT / 'management_portal/static/template_workshop_panel.html').read_text().replace('<div class="templateWorkshop">','<div class="templateWorkshop" id="templateWorkshop">',1)
    html = html.replace('<main id="workshopPage" class="workshopStandaloneHost"></main>',f'<main class="workshopStandaloneHost workshopPanelHost">{fragment}</main>')
    # This harness keeps production graph, editor, dialogs and Chat, while calls
    # use the isolated test stores instead of a signed-in production session.
    import re
    html = re.sub(r"<script\b[^>]*>.*?</script>", "", html, flags=re.S)
    from management_portal.web.page_bootstrap import inject_site_name
    html = inject_site_name(html.encode()).decode()
    modules = ["/static/template_workshop_shell.mjs", "/static/portal_hatg_loader.mjs",
               "/static/portal_template_workshop_loader.mjs", "/static/lineage_workbench_editors.mjs"]
    # Expose the production module instances to the browser scenarios after native linking.
    bootstrap = """<script type="module">
    window.workshopFixtureReady = (async () => {
      window.PortalHatgLoader = (await import("/static/portal_hatg_loader.mjs")).default;
      window.PortalWorkbench = (await import("/static/portal_workbench.mjs")).default;
      window.PortalTemplateWorkshopLoader = (await import("/static/portal_template_workshop_loader.mjs")).default;
      window.PortalCodeEditor = (await import("/static/portal_code_editor.mjs")).default;
      window.PortalLineageWorkbenchEditors = (await import("/static/lineage_workbench_editors.mjs")).default;
      await window.PortalHatgLoader.load();
      const entries = ['template_workshop_entry', 'lineage_template_graph', 'lineage_template_workshop_draft',
        'lineage_templates', 'lineage_templates_shelf', 'lineage_duty_workshop_model', 'template_workshop_surface',
        'hatg_panel', 'hatg_panel_bindings', 'hatg_panel_template_shelf', 'lineage_graph'];
      for (const entry of entries) Object.assign(window, await import('/static/' + entry + '.js'));
      window.PortalLineageProgram = (await import('/static/lineage_program.mjs')).default;
      window.PortalTemplateStore = (await import('/static/template_store.mjs')).default;
    })();
    </script>"""
    monaco = '<script defer src="/static/vendor/monaco/vs/nls/lang/zh-cn.js"></script><script defer src="/static/vendor/monaco/vs/loader.js"></script>'
    html = html.replace('</head>', monaco + ''.join(f'<script type="module" src="{src}"></script>' for src in modules) + bootstrap + '</head>')

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def do_GET(self):
            from management_portal.resources.portal import portal_route_script
            path = self.path.split('?', 1)[0]
            if path == '/':
                content, media = html.encode(), 'text/html'
            elif path == '/static/portal_template_workshop_loader.entry.json' and script in {
                    'template_workshop.browser.cjs', 'workshop_assistant_fixed.browser.cjs'}:
                # These two scenarios instrument editor mounts and retain the live controller.
                declaration = json.loads((ROOT / 'management_portal/static/portal_template_workshop_loader.entry.json').read_text())
                declaration['entry'] = '/fixture-workshop-entry.js'
                content, media = json.dumps(declaration).encode(), 'application/json'
            elif path == '/fixture-workshop-entry.js':
                factories = ('LineageTemplateWorkshop', 'LineageDutyWorkshop', 'LineageTemplateWorkshopChat')
                content = '\n'.join(f'export const {name} = {{mount: options => window.{name}.mount(options)}};' for name in factories).encode()
                media = 'text/javascript'
            elif path == '/static/portal_resource_routes.js':
                content, media = portal_route_script(), 'text/javascript'
            elif path == '/lineage/api/lineages':
                content, media = json.dumps(lineage_reads.list_lineages('sample_admin')).encode(), 'application/json'
            elif path == '/without-personal':
                content, media = json.dumps(without_personal).encode(), 'application/json'
            elif path == '/api/agent-conversations':
                from urllib.parse import parse_qs, urlsplit
                resident_id = parse_qs(urlsplit(self.path).query).get('resident', [''])[0]
                if resident_id:
                    ok('GetResident', {'resident_id':resident_id})
                content, media = json.dumps({'entries':[], 'target_state':'present' if resident_id else ''}).encode(), 'application/json'
            elif path == '/api/agent-workbench/residents/projection':
                from urllib.parse import parse_qs, urlsplit
                from management_portal.web.views import resident_chat_projection
                from management_portal.society_service.resident.domain import get_resident_session_projection
                rid = parse_qs(urlsplit(self.path).query)['id'][0]
                value = resident_chat_projection.project_session(get_resident_session_projection(rid,'sample_admin'),'sample_admin')
                content, media = json.dumps(value).encode(), 'application/json'
            elif path.startswith('/static/'):
                file = ROOT / 'management_portal' / path.lstrip('/')
                if not file.is_file():
                    self.send_error(404)
                    return
                content = file.read_bytes()
                media = mimetypes.guess_type(file.name)[0] or 'application/octet-stream'
            else:
                content, media = b'{}', 'application/json'
            self.send_response(200)
            self.send_header('Content-Type', media)
            self.end_headers()
            self.wfile.write(content)

        def do_POST(self):
            call = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            try:
                result = ok(call['instruction'], call.get('arguments'),
                            key=call.get('options', {}).get('idempotencyKey', ''),
                            version=call.get('options', {}).get('expectedVersion'))
                response = {'result': result}
            except Exception as error:
                response = {'error': {'message': str(error), 'code': getattr(error, 'code', 'instruction.failed')}}
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.end_headers()
            try:
                self.wfile.write(json.dumps(response).encode())
            except (BrokenPipeError, ConnectionResetError):
                pass  # A complete page reload cancels the old page's requests.

    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        result = subprocess.run(['node', str(ROOT / 'tests/core/javascript' / script)],
            cwd=ROOT, env={**os.environ, 'WORKSHOP_TEST_ORIGIN': f'http://127.0.0.1:{server.server_port}',
                           'WORKSHOP_TEST_LINEAGE': lineage, 'WORKSHOP_PERSONAL_LINEAGE':personal['lineage_id'],
                           'WORKSHOP_PERSONAL_ASSISTANT':personal['resident_id'], 'WORKSHOP_FAMILY_ID':family_id}, capture_output=True, text=True, timeout=120)
        assert result.returncode == 0, result.stdout + result.stderr
        # The actual personal-entry retry and Family reconcile leave the helper
        # outside that Family: no implicit canvas-wide membership discovery.
        from management_portal.society_service.lineage import graph_edits as lineage_graph_edits
        from management_portal.society_service.templates.familize import reconcile_in_body
        principal_hierarchy_domain.ensure_personal_assistant('sample_admin',personal['resident_id'],'sample_admin')
        def sync(body):
            for block in body['function_blocks']:
                if block.get('family',{}).get('personal_ama_id'):
                    reconcile_in_body(body,block,'sample_admin')
        after, _ = lineage_graph_edits.commit_lineage_edit(personal['lineage_id'],'sample_admin',sync,reason='Verify workshop isolation')
        family_after = next(block['family'] for block in after['function_blocks'] if block.get('family',{}).get('personal_ama_id'))
        assert family_after['members'] == family_before['members']
        helpers = [block for block in after['function_blocks'] if block.get('template_id') == 'template_080f09d6226a']
        for helper in helpers:
            helper_ids = {element['id'] for element in helper['elements'] if element['kind'] == 'resident'}
            assert helper_ids and not helper_ids.intersection([*family_after['members'],family_after['facade'],family_after['steward'],family_after['router']])
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
