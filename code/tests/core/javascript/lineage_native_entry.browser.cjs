const {isStaticPath, staticPath} = require("../../support/frontend_fixture_paths.cjs");
const assert = require('node:assert/strict');
const fs = require('node:fs');
const http = require('node:http');
const path = require('node:path');
const {execFileSync} = require('node:child_process');
const {chromium} = require("../../../management_portal/features/test_framework/tau_runtime/node_modules/playwright");
const portal = path.resolve(__dirname, '../../../management_portal');
const python = source => execFileSync(process.env.TFI_TEST_PYTHON || 'python3', ['-c', source],
  {cwd: path.dirname(portal), encoding: 'utf8'});
const html = python([
  'from management_portal.web.http_documents import _prepare_lineage_html',
  'from management_portal.web import frontend_manifest, http_static_files, page_bootstrap',
  'import sys',
  'sys.stdout.buffer.write(page_bootstrap.inject_page_bootstrap(frontend_manifest.inject(http_static_files._version_static_asset_urls(_prepare_lineage_html()))))',
].join('\n'));
const routes = python('from management_portal.resources.portal import portal_route_script; print(portal_route_script().decode())');
const server = http.createServer(async (request, response) => {
  const {pathname} = new URL(request.url, 'http://fixture');
  if (pathname === '/lineage') {
    response.setHeader('Content-Type', 'text/html');
    return response.end(html);
  }
  if (pathname === '/static/portal_resource_routes.js') {
    response.setHeader('Content-Type', 'text/javascript');
    return response.end(routes);
  }
  if (pathname.startsWith('/static/')) {
    const file = staticPath(pathname);
    if (isStaticPath(file) && fs.existsSync(file) && fs.statSync(file).isFile()) {
      const type = file.endsWith('.css') ? 'text/css' : file.endsWith('.svg') ? 'image/svg+xml' : 'text/javascript';
      response.setHeader('Content-Type', type);
      return response.end(fs.readFileSync(file));
    }
    response.statusCode = 404;
    return response.end();
  }
  const data = pathname === '/api/me' ? {username: 'fixture'}
    : pathname === '/api/users' ? []
    : pathname === '/api/agent-workbench/residents'
      ? {ready: true, residents: [], lineages: [], principal_hierarchy: {projects: [], user_residents: []}}
      : {schema: 'tfi.hatg-instruction-result.v2', status: 'committed', result: {}};
  response.setHeader('Content-Type', 'application/json');
  return response.end(JSON.stringify(data));
});
(async () => {
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
  const browser = await chromium.launch();
  try {
    const page = await browser.newPage();
    const errors = [], modules = [];
    page.on('pageerror', error => errors.push(error.message));
    page.on('request', request => {
      const url = new URL(request.url());
      if (url.pathname.startsWith('/static/lineage_workbench') && url.pathname.endsWith('.mjs')) {
        modules.push({name:url.pathname, version:url.searchParams.get('portal_v')});
      }
    });
    await page.goto(`http://127.0.0.1:${server.address().port}/lineage`);
    await page.waitForFunction(() => window.PortalWorkbench?.get('lineage')?.getPanel('chat'));
    assert.equal(await page.locator('script[src*="lineage_workbench_chatrooms.js"]').count(), 0);
    assert.ok(modules.some(item => item.name.endsWith('/lineage_workbench_chatrooms.mjs')));
    assert.ok(modules.every(item => item.version?.startsWith('sha256-')));
    assert.deepEqual(errors, []);
    console.log(JSON.stringify({ready: true, moduleRequests: modules}, null, 2));
  } finally {
    await browser.close();
    server.close();
  }
})().catch(error => {console.error(error); process.exitCode = 1;});
