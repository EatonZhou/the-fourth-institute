const { isStaticPath, staticPath: fixtureStaticPath } = require("../../support/frontend_fixture_paths.cjs");
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const http = require('node:http');
const {execFileSync} = require('node:child_process');
const {test} = require("../../../management_portal/features/test_framework/tau_runtime/node_modules/playwright/test");

const root = path.resolve(__dirname, '../../../');

function documentBytes(file) {
  return execFileSync(process.env.TFI_TEST_PYTHON || 'python3', ['-c', [
    'import sys',
    'from management_portal.web.frontend_assets import catalog',
    'from management_portal.web.script_groups import expand_document',
    'from management_portal.web.http_static_files import _version_static_asset_urls',
    'from management_portal.web.page_bootstrap import inject_site_name',
    'sys.stdout.buffer.write(inject_site_name(_version_static_asset_urls(expand_document(catalog().template(sys.argv[1]).read_text()).encode())))',
  ].join('\n'), file], {cwd: root});
}

const routeScript = 'window.PortalResourceRoutes={schema:"tfi.resource-portal-routes.v1",routes:[],text_resource_types:[],identity_parameters:[]};';
let server;
let origin;

test.beforeAll(async () => {
  const pages = ['workbenches', 'projects', 'settings', 'resource_catalog', 'template_workshop', 'test_demo_components',
    'article_workspace', 'repo_workspace', 'paper', 'login', 'login_verify', 'forgot_password', 'reset_password', 'user_guide'];
  const render = new Map(pages.map(name => ['/' + name, documentBytes(name + '.html')]));
  server = http.createServer((request, response) => {
    const url = new URL(request.url, 'http://localhost');
    if (render.has(url.pathname)) {
      response.setHeader('content-type', 'text/html');
      return response.end(render.get(url.pathname));
    }
    if (url.pathname === '/static/portal_resource_routes.js') {
      response.setHeader('content-type', 'text/javascript');
      return response.end(routeScript);
    }
    if (url.pathname.startsWith('/api/')) {
      response.setHeader('content-type', 'application/json');
      return response.end(JSON.stringify({
        message: 'Password reset request received', username: 'core-modules-fixture', principal: {kind: 'user', id: 'core-modules-fixture'},
        access: {allows: {}}, items: [], projects: [], workbenches: [], result: {},
      }));
    }
    const filename = fixtureStaticPath('.' + url.pathname);
    if (!isStaticPath(filename) || !fs.existsSync(filename) || !fs.statSync(filename).isFile()) {
      response.statusCode = 404;
      return response.end();
    }
    response.setHeader('content-type', filename.endsWith('.css') ? 'text/css' : 'text/javascript');
    return response.end(fs.readFileSync(filename));
  });
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
  origin = `http://127.0.0.1:${server.address().port}`;
});

test.afterAll(async () => {
  if (server) await new Promise(resolve => server.close(resolve));
});

for (const [name, hasChat, hasSurface] of [
  ['workbenches', true, false], ['projects', true, false], ['resource_catalog', false, true],
  ['template_workshop', true, false], ['article_workspace', true, true], ['repo_workspace', true, true],
  ['paper', true, true],
]) {
  const route = '/' + name;
  test(`eager native Chat and Workbench in ${route}`, async ({page}) => {
    const errors = [];
    const requests = [];
    page.on('pageerror', error => errors.push(error.stack));
    page.on('request', request => requests.push(new URL(request.url())));
    await page.goto(origin + route);
    await page.waitForFunction(expectations => window.PortalWorkbench
      && (!expectations.hasChat || window.PortalChatWorkspace?.panelPackage)
      && (!expectations.hasSurface || window.PortalWorkspaceSurface), {hasChat, hasSurface});
    const state = await page.evaluate(() => {
      const identity = [window.PortalWorkbench, window.PortalChatWorkspace];
      return {
        installed: window.PortalWorkbench.registeredPanelPackages().some(pkg => pkg.type === window.PortalChatWorkspace?.panelPackage.type),
        legacyParts: Boolean(window.PortalWorkbenchStorage || window.PortalChatWorkspaceComposer),
        hasSurface: Boolean(window.PortalWorkspaceSurface?.panelPackages && window.PortalDocumentSession),
        roots: identity.every(Boolean),
      };
    });
    assert.deepEqual(state, {installed: hasChat, legacyParts: false, hasSurface, roots: hasChat});
    assert(requests.some(url => url.pathname === '/static/portal_workbench.mjs' && url.searchParams.has('portal_v')));
    assert.equal(requests.some(url => url.pathname === '/static/chat_workspace_composer.mjs'), hasChat);
    assert(!requests.some(url => url.pathname === '/static/chat_workspace_composer.js'));
    assert.deepEqual(errors, []);
  });
}

test('settings lazily loads the same factories once for simultaneous callers', async ({page}) => {
  const requests = [];
  page.on('request', request => requests.push(new URL(request.url()).pathname));
  await page.goto(origin + '/settings');
  const result = await page.evaluate(async () => {
    await Promise.all([window.PortalNav.loadChatWorkspace(), window.PortalNav.loadChatWorkspace()]);
    const chat = window.PortalChatWorkspace;
    const imported = await import('/static/portal_chat_workspace.mjs');
    return {
      same: imported.default === chat,
      registered: window.PortalWorkbench.registeredPanelPackages().some(pkg => pkg.type === chat.panelPackage.type),
      globalPart: Boolean(window.PortalChatWorkspaceComposer),
    };
  });
  assert.deepEqual(result, {same: true, registered: true, globalPart: false});
  assert.equal(requests.filter(url => url === '/static/portal_chat_workspace.mjs').length, 1);
});

test('legacy demo does not create a second Chat or Workbench when a module consumer imports them', async ({page}) => {
  const errors = [];
  page.on('pageerror', error => errors.push(error.stack));
  await page.goto(origin + '/test_demo_components');
  assert(await page.evaluate(() => Boolean(window.PortalChatWorkspace?.panelPackage && window.PortalWorkbench)),
    errors.join(" / "));
  const result = await page.evaluate(async () => {
    const before = [window.PortalWorkbench, window.PortalChatWorkspace];
    const bench = await import('/static/portal_workbench.mjs');
    const chat = await import('/static/portal_chat_workspace.mjs');
    return {
      same: bench.default === before[0] && chat.default === before[1],
      count: before[0].registeredPanelPackages().filter(pkg => pkg.type === 'chat').length,
    };
  });
  assert.deepEqual(result, {same: true, count: 1});
});

test('public forms and Guide initialize through their native entry dependencies', async ({page}) => {
  const errors = [];
  page.on('pageerror', error => errors.push(error.message));
  await page.goto(origin + '/login?username=example-user');
  await expectEntry(page, 'portal_login.mjs');
  await page.waitForFunction(() => document.getElementById('usr').value === 'example-user');
  await page.goto(origin + '/login_verify');
  await expectEntry(page, 'portal_public_login.mjs');
  assert.equal(await page.locator('form[action="/login/verify"]').count(), 1);
  await page.goto(origin + '/forgot_password');
  await expectEntry(page, 'portal_foundation.mjs');
  await page.locator('[data-reset-email]').fill('fixture@example.test');
  await page.locator('[data-reset-request-form] button').click();
  await page.getByText('Password reset request received', {exact:true}).waitFor();
  await page.goto(origin + '/reset_password');
  await expectEntry(page, 'portal_foundation.mjs');
  await page.goto(origin + '/user_guide');
  await expectEntry(page, 'portal_user_guide.mjs');
  assert.deepEqual(errors, []);
});

async function expectEntry(page, entry) {
  assert.equal(await page.locator(`script[type="module"][src^="/static/${entry}?portal_v=sha256-"]`).count(), 1);
  await page.waitForFunction(() => Boolean(window.PortalI18n?.t && window.PortalAPI));
}

test('native Chat reference pickers isolate simultaneous workspaces and pending catalog loads', async ({page}) => {
  await page.goto(origin + '/projects');
  await page.waitForFunction(() => window.PortalChatWorkspace?.createWorkspace);
  const errors = [];
  page.on('pageerror', error => errors.push(error.message));
  let finishCatalog;
  const pending = new Promise(resolve => { finishCatalog = resolve; });
  let requests = 0;
  await page.route('**/api/agent-context-options', async route => {
    requests++;
    await pending;
    await route.fulfill({json: {skills: [{id: 'remote', name: 'Remote'}], agents: []}});
  });
  await page.evaluate(() => {
    function mount(id, options) {
      const root = document.createElement('section');
      document.body.prepend(root);
      return PortalChatWorkspace.createWorkspace({id, root, ...options,
        contract: {schema: 'portal.chat_workspace.v3', messages: [], composer: {can_send: true}},
      });
    }
    window.remotePicker = mount('remote-picker', {});
    window.localPicker = mount('local-picker', {contextOptions: () => ({
      skills: [{id: 'local', name: 'Local'}], agents: [],
    })});
  });
  const toggle = scope => page.locator('[data-refs-toggle="' + scope + '"]');
  assert.equal(requests, 0);
  const requested = page.waitForRequest('**/api/agent-context-options');
  await toggle('remote-picker').click();
  await requested;
  const completed = page.waitForResponse('**/api/agent-context-options');
  await page.evaluate(() => window.remotePicker.destroy());
  await toggle('local-picker').click();
  await page.locator('[data-ref-scope="local-picker"][value="local"]').check();
  finishCatalog();
  await completed;
  assert.deepEqual(await page.evaluate(() => [...window.localPicker.payload().refs.skills]), ['local']);
  assert.equal(await toggle('local-picker').innerText(), 'Refs 1');
  assert.equal(await page.locator('[data-ref-scope="local-picker"][value="remote"]').count(), 0);
  assert.equal(requests, 1);
  await page.evaluate(() => window.localPicker.destroy());
  assert.deepEqual(errors, []);
});
