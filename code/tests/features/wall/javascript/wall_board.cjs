'use strict';
// Exercise the native view with its real project selector, template and layout.
// Only its host services and board data are supplied by the fixture.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { chromium } = require('../../../../management_portal/features/test_framework/tau_runtime/node_modules/playwright');
const root = path.resolve(__dirname, '../../../../management_portal/features/wall');
const file = name => fs.readFileSync(path.join(root, name), 'utf8');

(async () => {
  const browser = await chromium.launch({ headless: true });
  try {
    const page = await browser.newPage({ viewport: { width: 1500, height: 850 } });
    const errors = [];
    page.on('pageerror', error => errors.push(error.message));
    await page.route('**/*', route => {
      if (route.request().url() === 'http://fixture/wall.js')
        return route.fulfill({contentType: 'text/javascript', body: file('static/wall.js')});
      if (route.request().url() !== 'http://fixture/') return route.abort();
      return route.fulfill({contentType: 'text/html', body:
        '<!doctype html><meta charset="UTF-8"><style>' + file('static/wall.css') +
        '</style>' + file('templates/wall.html') + '<div class="wallPage" id="host"></div>'});
    });
    await page.goto('http://fixture/');
    await page.evaluate(async () => {
      const host = document.getElementById('host');
      host.append(document.getElementById('wallNativeView').content.cloneNode(true));
      const projects = ['portal', 'other', 'missing', 'empty'].map(id => ({id, title: id}));
      const card = {id: 'design', title: 'Existing point', kind: 'design', status: 'design', source_id: 'spec'};
      const job = {id: 'stopped', action: 'publish-all', status: 'cancelled', completed_at: 1790412042};
      const boards = {
        portal: {capabilities: {write: true}, blocks: [card], jobs: [job]},
        other: {blocks: [card, {...card, id: 'goal', title: 'Other goal', kind: 'direction'}]},
        missing: {blocks: [], errors: [{error: 'Offline directory'}]},
        empty: {blocks: [], format_hint: 'Index hint'},
      };
      const prefs = {zoom: 'overview'};
      window.PortalIdentity = { username: () => 'reader', load: async () => {} };
      window.PortalPageState = { create: () => ({read: () => prefs, write: next => Object.assign(prefs, next)}) };
      window.PortalUIPrimitives = {randomUUID: () => 'fixture-key'};
      window.PortalUI = {toast() {},
        createDialogController: () => ({isOpen: () => false, close() {}, open() {}}),
        formatDateTime: d => d.toISOString(),
      };
      window.MD = {render: text => text};
      window.PortalI18n = { t: x => x, markup: x => x, html: String.raw, text: String.raw };
      window.PortalResourceDetail = {createFrameHost: () => ({}), createLocalHost: () => ({destroy() {}})};
      window.PortalSemanticSearch = {create: () => ({load: async () => {}, destroy() {}, filterAndSort: x => x})};
      window.PortalToolClient = {execute: async (_, name, args) => {
        const {project} = args;
        if (name === 'UpdateWallAutomation') {
          window.automationPatch = args;
          return {automation: args, schedules: {}};
        }
        if (name === 'ListWallProjects') return {projects};
        if (name === 'GetWallBoard') return {board: {project: projects.find(p => p.id === project), ...boards[project]}};
        throw new Error(name);
      }};
      window.PortalRefreshCoordinator = {
        portalSubscription: () => ({}),
        create: ({fetch, apply}) => ({start() {}, stop() {}, refresh: async () => apply(await fetch({}))}),
      };
      const view = (await import('/wall.js')).mountNativeView(host, {elements: new Map()});
      await view.activate();
    });
    await page.evaluate(() => document.querySelector('#wallSettings').click());
    const form = page.locator('#wallForm');
    assert.equal(await form.locator('[name="auto_fix"]').isChecked(), false);
    await form.evaluate(f => { f.elements.enabled.checked = true; f.requestSubmit(); });
    const patch = await page.evaluate(() => window.automationPatch);
    assert.equal(patch.enabled, true);
    assert.equal(patch.auto_fix, false);
    assert.equal(patch.interval_minutes, 60);
    assert.equal('backend_route_id' in patch, false);
    const zoom = page.locator('#wallZoom');
    const empty = page.locator('#wallEmpty');
    assert.equal(await zoom.inputValue(), 'cards');
    assert.equal(await page.locator('#wallBoard .wallCardTitle').first().textContent({timeout: 2500}), 'Existing point');
    assert.equal(await empty.isVisible(), false);
    assert.match(await page.locator('#wallJobs').innerText(), /已停止/);
    assert.equal(await page.locator('#wallJobs time').getAttribute('datetime'), new Date(1790412042000).toISOString());
    await page.selectOption('#wallProject', 'other');
    assert.equal(await zoom.inputValue(), 'overview');
    assert.deepEqual(await page.locator('#wallBoard .wallCardTitle').allTextContents(), ['Other goal']);
    await page.selectOption('#wallProject', 'missing');
    assert.equal(await empty.getAttribute('data-state'), 'error');
    assert.doesNotMatch(await empty.innerText(), /暂无设计点/);
    assert.equal(await page.locator('#wallErrors').innerText(), 'Offline directory');
    await page.selectOption('#wallProject', 'empty');
    assert.equal(await empty.getAttribute('data-state'), 'empty');
    assert.match(await empty.innerText(), /暂无设计点/);
    assert.deepEqual(errors, []);
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
