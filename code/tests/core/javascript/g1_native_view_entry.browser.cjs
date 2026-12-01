const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {execFileSync} = require('node:child_process');
const {chromium} = require("../../../management_portal/features/test_framework/tau_runtime/node_modules/playwright");
const portal = path.resolve(__dirname, '../../../management_portal');
const origin = 'http://portal-native.fixture';
const python = source => execFileSync(process.env.TFI_TEST_PYTHON || 'python3', ['-c', source],
  {cwd:path.dirname(portal),encoding:'utf8'});
const description = JSON.parse(python([
  'import json',
  'from pathlib import Path',
  'from urllib.parse import urlparse',
  'from management_portal.web import http_portal_pages as pages, http_responses',
  'from management_portal.web import frontend_manifest, http_static_files, page_bootstrap',
  'http_responses._serve_json = lambda req, status, data: data',
  'def read(path): return pages.development_native_views(None, urlparse(path), "fixture")',
  'doc = Path("management_portal/web/templates/workbenches.html").read_bytes()',
  'doc = doc.replace(b\'<main class="portalPageFrame" id="projectionMain">\', b\'<main class="portalPageFrame" id="fixtureSurface">\')',
  'doc = page_bootstrap.inject_site_name(frontend_manifest.inject(http_static_files._version_static_asset_urls(doc)))',
  'print(json.dumps({"document": doc.decode(), **{view: read("/development/native-views?view=" + view) for view in ("wall", "test")}, "index": read("/development/native-views")}))',
].join('\n')));
const routes = python('from management_portal.resources.portal import portal_route_script; print(portal_route_script().decode())');

(async () => {
  const browser = await chromium.launch();
  try {
    for (const view of ["wall", "test"]) {
      const page = await browser.newPage();
      const gone = [], snapshots = new Map(), errors = [];
      const reads = new Set();
      page.setDefaultTimeout(5000);
      page.on('pageerror', error => errors.push(error.message));
      await page.route('**/*', route => {
        const url = new URL(route.request().url());
        if (url.origin !== origin) return route.abort();
        const name = url.pathname;
        if (name === '/') return route.fulfill({contentType:'text/html',body:description.document});
        if (name === '/static/portal_resource_routes.js') return route.fulfill({contentType:'text/javascript',body:routes});
        if (name.startsWith('/static/')) {
          const asset = name.slice(8);
          const file = ['static', 'features/wall/static', 'features/test_framework/page', 'features/test_framework/static'].map(parent => path.resolve(portal,parent,asset))
            .find(candidate => candidate.startsWith(portal + '/') && fs.existsSync(candidate) && fs.statSync(candidate).isFile());
          if (!file) { gone.push(name); return route.fulfill({status:404,body:'missing'}); }
          if (/native_entry|native_workspace_foundation|^wall\.js$|^test_page\.js$/.test(asset)) {
            const key = route.request().resourceType() + ':' + asset;
            assert.ok(!reads.has(key), 'duplicate request in the same phase: ' + key);
            reads.add(key);
            snapshots.set(asset,url.searchParams.get('portal_v'));
          }
          if (asset.endsWith('.css')) return route.fulfill({contentType:'text/css',body:fs.readFileSync(file)});
          return route.fulfill({contentType:'text/javascript',body:fs.readFileSync(file)});
        }
        if (name === '/development/native-views') return route.fulfill({json:description[url.searchParams.get('view') || 'index']});
        if (name === '/api/me') return route.fulfill({json:{username:'fixture',access:{allows:{}}}});
        if (name === '/api/tools/execute' && route.request().postDataJSON().operation === 'GetTestCatalog') {
          return route.fulfill({json: {status:'committed', result:{catalog:{
            summary:{total:0,by_importance:{}}, filters:{modules:[]},modules:[],recent_runs:[],catalog_errors:[],
            capabilities:{runners:[]},tau_residents:[],access:{can_operate:false},
          }}}});
        }
        if (name === '/api/tools/execute' && route.request().postDataJSON().operation === 'ListWallProjects') {
          assert.equal(route.request().postDataJSON().tool, 'builtin:wall');
          return route.fulfill({json:{status:'committed',result:{projects:[]}}});
        }
        return route.fulfill({json:{items:[],result:{},schema:'tfi.hatg-instruction-result.v2',status:'committed'}});
      });
      await page.goto(origin + '/');
      await page.evaluate(async view => {
        const root = document.createElement('main');
        root.id = 'nativeFixture';
        document.body.append(root);
        window.fixtureWorkspace = PortalDevelopmentWorkspace.mount(root, {openDevelopment:async () => ({setVisible(){},destroy(){}})});
        await fixtureWorkspace.selectView(view);
      }, view);
      await page.locator(view === "wall" ? "#nativeFixture #wallBoard" : "#nativeFixture .testOverview").waitFor();
      assert.deepEqual(await page.locator("#nativeFixture [data-development-load-error]").allTextContents(), []);
      assert.equal(await page.evaluate(() => typeof PortalDevelopmentWorkspace.registerView), 'undefined');
      assert.equal(await page.evaluate(() => Boolean(window.PortalTestPage || window.PortalWall)), false);
      for (const name of [view + '_native_entry.mjs', 'portal_native_workspace_foundation.mjs', view === 'wall' ? 'wall.js' : 'test_page.js']) {
        assert.match(snapshots.get(name) || '', /^sha256-/);
      }
      assert.deepEqual(errors, []);
      assert.equal(snapshots.size, 3);
      assert.deepEqual(gone, []);
      console.log(JSON.stringify({mounted:view,modules:[...snapshots]}));
      await page.close();
    }
  } finally { await browser.close(); }
})().catch(error => {console.error(error);process.exitCode=1;});
