'use strict';

const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {createHarness} = require('./workbench_visibility_state.cjs');
const {fixtureScript} = require('../../support/native_fixture_modules.cjs');
const code = path.resolve(__dirname, '../../..');
const evaluate = (window, file) => window.eval(fixtureScript(path.join(code, file)));
function storageFixture(window) {
  window.PortalState = {storage: {
    readJson: (key, fallback) => JSON.parse(window.localStorage.getItem(key) || 'null') ?? fallback,
    writeJson: (key, value) => window.localStorage.setItem(key, JSON.stringify(value)),
  }};
}
async function until(check) {
  for (let i = 0; i < 100; i++) {
    if (check()) return;
    await new Promise(resolve => setTimeout(resolve, 5));
  }
  assert.fail('expected workspace transition');
}

test('native workspace shows progress through asset loading and activation, then recovers a failed asset', async () => {
  const harness = createHarness();
  const {window, root} = harness;
  storageFixture(window);
  window.PortalAPI = {get: async url => url.includes('?view=') ? {html:
    '<template id="testNativeView"><div hidden>Native content</div></template>' +
    '<script type="application/json" id="testNativeViewAssets">' +
    JSON.stringify({styles: []}) + '</script>', entry: '/static/fixture-native.mjs'
  } : {views: [{id: 'test', label: 'Test'}]}};
  evaluate(window, 'management_portal/static/development_workspace.mjs');
  let failModule, activate, requested = 0;
  const owner = window.PortalDevelopmentWorkspace.mount(root, {
    loadModule: async url => {
      assert.equal(url, '/static/fixture-native.mjs');
      requested += 1;
      if (requested === 1) return new Promise((_, reject) => { failModule = reject; });
      return {mountNativeView: host => {
        assert.match(host.textContent, /Native content/);
        return {activate: () => new Promise(resolve => { activate = resolve; })};
      }};
    },
    openDevelopment: async () => ({setVisible() {}, destroy() {}}),
  });
  try {
    const first = owner.selectView('test');
    const host = () => root.querySelector('[data-development-view="test"]');
    await until(() => failModule);
    const pendingView = [...host().children].find(node => node.textContent === 'Native content');
    assert.equal(pendingView.hidden, false, 'native markup is visible while its module is pending');
    assert.equal(pendingView.inert, true);
    assert.equal(host().getAttribute('aria-busy'), 'true');
    assert.match(host().querySelector('[role="status"]').textContent, /加载/);
    failModule(new Error('无法加载模块'));
    assert.equal(await first, false);
    assert.equal(host().hasAttribute('aria-busy'), false);
    assert.equal(host().querySelector('[data-development-loading]'), null);
    assert.match(host().querySelector('[role="alert"]').textContent, /无法加载/);
    host().querySelector('[role="alert"] button').click();
    await until(() => activate);
    assert.equal(host().getAttribute('aria-busy'), 'true', 'activation is still pending');
    assert.ok(host().querySelector('[data-development-loading]'));
    activate();
    await until(() => !host().hasAttribute('aria-busy'));
    assert.equal(host().querySelector('[role="alert"]'), null);
    assert.equal(host().querySelector('[data-development-loading]'), null);
    assert.match(host().textContent, /Native content/);
  } finally { owner.destroy(); await harness.cleanup(); }
});

test('Test initialization can retry after a broken template, shares concurrent opens and remounts once after destroy', async () => {
  const harness = createHarness();
  const {window, root} = harness;
  storageFixture(window);
  root.innerHTML = '<section id="wallTestView"></section>';
  window.PortalInstructionClient = {execute: async name => {
    assert.equal(name, 'GetNativeWorkbench');
    return {workbench: null};
  }};
  window.PortalToolClient = {execute: async (tool, name) => {
    assert.equal(tool, 'builtin:test_framework');
    if (name === 'GetTestAdmission') return {admission: {configuration: null}};
    assert.equal(name, 'GetTestCatalog');
    return {catalog: {
    summary: {total: 0, by_importance: {}}, filters: {modules: []}, modules: [], recent_runs: [], catalog_errors: [],
    capabilities: {runners: []}, tau_residents: [], access: {can_operate: true},
    }};
  }};
  for (const name of ['test_page_core', 'test_page_overview', 'test_page_catalog', 'test_page_case', 'test_page_run', 'test_page_plan', 'test_page_tau']) {
    evaluate(window, `management_portal/features/test_framework/page/${name}.js`);
  }
  const ownerSource = fs.readFileSync(path.join(code, 'management_portal/features/test_framework/page/test_page.js'), 'utf8');
  const mountView = window.eval('(' + ownerSource.replace(/^export /, '') + ')');
  const controller = mountView(root.querySelector('#wallTestView'));
  const pages = () => root.querySelectorAll('.testTabs').length;
  try {
    await assert.rejects(controller.activate(), /模板不完整/);
    root.querySelector('#wallTestView').innerHTML = '<div class="testPage" id="testPage"></div>';
    const retry = controller.activate();
    assert.equal(controller.activate(), retry, 'concurrent opens share one initialization');
    await retry;
    await until(() => root.querySelector('.testOverview'));
    assert.equal(pages(), 1);
    assert.doesNotMatch(root.textContent, /初始化失败/);
    await controller.activate();
    assert.equal(pages(), 1, 'a later visit routes the same page again');
    controller.destroy();
    assert.equal(pages(), 0);
    await controller.activate();
    assert.equal(pages(), 1);
    controller.destroy();
    const pending = controller.activate();
    controller.destroy();
    await pending;
    assert.equal(pages(), 0, 'a view destroyed while mounting stays unmounted');
  } finally { controller.destroy(); await harness.cleanup(); }
});
