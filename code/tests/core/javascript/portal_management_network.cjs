'use strict';

const assert = require('node:assert/strict');
const { test } = require('node:test');
const vm = require('node:vm');
const { JSDOM } = require('jsdom');
const { PORTAL_MANAGEMENT_ENTRY, portalManagementScript } = require('./portal_management_scripts.cjs');
const { fixtureScript } = require('../../support/native_fixture_modules.cjs');
const { staticPath } = require('../../support/frontend_fixture_paths.cjs');

// The panel's native entry with its part modules, as one classic bundle.
const sources = [[PORTAL_MANAGEMENT_ENTRY, portalManagementScript()]];
const state = (overrides = {}) => ({
  access: { mode: 'local', port: 18084, urls: ['http://127.0.0.1:18084'], legacy_restriction: false },
  proxy: { http: 'http://proxy.example:8080', https: '', all: '', no_proxy: 'localhost,127.0.0.1,::1' },
  proxy_source: 'environment',
  revision: 'revision-1',
  ...overrides,
});
const response = (body, status = 200) => ({ ok: status < 400, status, json: async () => body });
const tick = () => new Promise(resolve => setImmediate(resolve));
async function settle() { for (let index = 0; index < 6; index++) await tick(); }

async function harness(t, { category = 'portal_admin', view = 'users', pendingAccess = false,
  allows = {} } = {}) {
  const dom = new JSDOM('<main id="host"></main>', { url: 'https://portal.example/', runScripts: 'outside-only' });
  const w = dom.window;
  const tag = (strings, ...values) => strings.reduce((text, part, index) => text + part + (values[index] ?? ''), '');
  w.PortalI18n = { t: text => text, html: tag, text: tag };
  w.PortalUIPrimitives = {escapeHtml: text => String(text)};
  w.PortalIdentity = { passwordRequirements: 'Password requirements' };
  w.PortalUI = { createDialogController: () => ({ open() {}, close() {}, destroy() {} }) };
  let finishAccess;
  const access = new Promise(resolve => { finishAccess = () => resolve({users: [], audit: []}); });
  const requests = [], replies = [];
  w.PortalInstructionClient = {execute: async (instruction, args, options) => {
    if (instruction === "GetPortalAccessControl") return {administration: await access};
    const write = instruction === "UpdatePortalNetworkProxy";
    assert.equal(instruction, write ? "UpdatePortalNetworkProxy" : "GetPortalNetworkSettings");
    assert.ok(options.signal);
    const request = {method: write ? "POST" : "GET", body: write ? structuredClone(args) : null};
    requests.push(request);
    const next = replies.shift();
    const result = await (next ? (typeof next === "function" ? next(request) : next) : response(state()));
    const data = await result.json();
    if (!result.ok) throw Object.assign(new Error(data.error), {status: result.status});
    return {administration: data};
  }};
  const context = dom.getInternalVMContext();
  const enrollment = new vm.SyntheticModule(['mountEnrollment'], function () {
    this.setExport('mountEnrollment', () => ({ isBusy: () => false, hasUnsavedChanges: () => false, destroy() {} }));
  }, { context });
  await enrollment.link(() => { throw Error('Unexpected enrollment dependency'); });
  await enrollment.evaluate();
  for (const [filename, source] of sources) new vm.Script(source, { filename, importModuleDynamically: async specifier => {
    if (specifier === '/static/portal_permission_schemes.mjs') {
      const schemes = w.eval(fixtureScript(staticPath('portal_permission_schemes.mjs')) + '\nfixtureModule.default');
      const module = new vm.SyntheticModule(['default'], function () {
        this.setExport('default', schemes);
      }, {context});
      await module.link(() => {});
      await module.evaluate();
      return module;
    }
    assert.equal(specifier, '/static/portal_user_enrollment.js');
    return enrollment;
  } }).runInContext(context);
  const root = w.document.getElementById('host');
  let panel;
  t.after(() => { panel?.destroy(); w.close(); });
  const mounting = w.PortalManagementPanel.mount(root, {
    onLayoutReady() { if (category === "member") assert.equal(root.querySelector('[data-management-tab="network"]').hidden, true); },
    me: { username: 'admin', access: { user_category: category, permission_system_enabled: true, allows: { GetExecutionSettings: true, CreateUser: pendingAccess, ...allows } } },
    ...(view ? { view } : {}),
  }).then(value => { panel = value; return value; });
  if (pendingAccess) { await settle(); return { w, root, mounting, finishAccess }; }
  panel = await mounting;
  const shown = key => root.querySelector(`[data-network-field="${key}"]`)?.value ?? root.querySelector(`[data-network-value="${key}"]`).textContent;
  const open = async () => { const opened = await panel.openSection({ view: 'network' }); await settle(); return opened; };
  return { w, root, panel, requests, replies, shown, open };
}

test('finishing the initial user load preserves a tab selected while it was pending', async t => {
  const h = await harness(t, { pendingAccess: true });
  h.root.querySelector('[data-management-tab="network"]').click();
  await settle();
  assert.equal(h.root.querySelector('[data-management-view="network"]').hidden, false);
  h.finishAccess();
  await h.mounting;
  assert.equal(h.root.querySelector('[data-management-view="network"]').hidden, false);
  assert.equal(h.root.querySelector('[data-management-tab="network"]').getAttribute('aria-selected'), 'true');
});

test('network settings load lazily, with listener read-only and editable proxy mode', async t => {
  const h = await harness(t);
  assert.equal(h.requests.length, 0);
  await h.open();
  assert.deepEqual(h.requests, [{ method: 'GET', body: null }]);
  assert.equal(h.shown('access_mode'), '仅本机');
  assert.equal(h.shown('port'), '18084');
  assert.equal(h.shown('http'), 'http://proxy.example:8080');
  assert.equal(h.shown('https'), '');
  assert.match(h.root.querySelector('[data-network-source]').textContent, /服务环境/);
  assert.equal(h.root.querySelector('[data-network-current-url]').textContent, 'https://portal.example');
  assert.equal(h.root.querySelector('.managementNetworkUrl input').value, 'http://127.0.0.1:18084');
  assert.ok(h.root.querySelector('[data-network-form]'));
  assert.equal(h.root.querySelector('[data-network-mode]').disabled, false);
  assert.equal(h.root.querySelector('[data-network-field="http"]').disabled, true);
  assert.ok(h.root.querySelector('.managementNetworkUrl input').readOnly);
  assert.equal(h.panel.hasUnsavedChanges(), false);
  await h.panel.openSection({ view: 'users' }); await h.open();
  assert.equal(h.requests.length, 1);
});

test('manual proxy save locks controls, keeps failed drafts and supports inherited reset', async t => {
  const h = await harness(t);
  await h.open();
  const mode = h.root.querySelector('[data-network-mode]');
  mode.value = 'saved'; mode.dispatchEvent(new h.w.Event('change', {bubbles: true}));
  const input = h.root.querySelector('[data-network-field="http"]');
  assert.equal(input.disabled, false);
  input.value = 'http://new.example:8080'; input.dispatchEvent(new h.w.Event('input', {bubbles: true}));
  assert.equal(h.panel.hasUnsavedChanges(), true);
  const reload = h.root.querySelector('[data-network-reload]');
  h.w.confirm = () => false;
  reload.click(); await settle();
  assert.equal(h.requests.length, 1);
  assert.equal(input.value, 'http://new.example:8080');
  const save = h.root.querySelector('[data-network-save]');
  let complete;
  h.replies.push(() => new Promise(resolve => { complete = resolve; }));
  save.click(); await settle();
  assert.equal(h.panel.isBusy(), true);
  assert.ok(input.disabled && mode.disabled && reload.disabled && save.disabled);
  assert.equal(h.requests.at(-1).method, 'POST');
  assert.deepEqual(h.requests.at(-1).body, {proxy: {http: 'http://new.example:8080', https: '', all: '', no_proxy: 'localhost,127.0.0.1,::1'}, expected_revision: 'revision-1'});
  complete(response({error: '代理设置已被修改，请重新读取后再保存'}, 409)); await settle();
  assert.equal(input.value, 'http://new.example:8080');
  assert.equal(h.panel.hasUnsavedChanges(), true);
  assert.match(h.root.querySelector('[data-network-status]').textContent, /已被修改/);
  h.replies.push(response(state({proxy_source: 'saved', revision: 'revision-2', proxy: h.requests.at(-1).body.proxy})));
  save.click(); await settle();
  assert.equal(h.panel.hasUnsavedChanges(), false);
  assert.equal(save.disabled, true);
  mode.value = 'environment'; mode.dispatchEvent(new h.w.Event('change', {bubbles: true}));
  h.replies.push(response(state({revision: 'revision-3'})));
  save.click(); await settle();
  assert.deepEqual(h.requests.at(-1).body, {proxy: null, expected_revision: 'revision-2'});
  assert.equal(h.panel.hasUnsavedChanges(), false);
});

test('remote access, legacy restriction and saved proxy are shown, and copy uses the shown address', async t => {
  const h = await harness(t);
  h.replies.push(response(state({ access: { mode: 'remote', port: 19084,
    urls: ['http://127.0.0.1:19084', 'http://192.168.1.4:19084'], legacy_restriction: true },
  proxy_source: 'saved', proxy: { http: '', https: '', all: 'http://all.example:3128', no_proxy: 'localhost' } })));
  await h.open();
  assert.equal(h.shown('access_mode'), '允许其他设备访问');
  assert.equal(h.shown('port'), '19084');
  assert.equal(h.shown('all'), 'http://all.example:3128');
  assert.match(h.root.querySelector('[data-network-source]').textContent, /已保存/);
  assert.equal(h.root.querySelector('[data-network-legacy-note]').hidden, false);
  assert.equal(h.root.querySelectorAll('.managementNetworkUrl').length, 2);
  let copied = '';
  Object.defineProperty(h.w.navigator, 'clipboard', { value: { writeText: async value => { copied = value; } } });
  h.root.querySelector('.managementNetworkUrl button').click(); await settle();
  assert.equal(copied, 'http://127.0.0.1:19084');
});

test('non-admin cannot load the network panel', async t => {
  const h = await harness(t, { category: 'member' });
  assert.equal(await h.open(), false);
  assert.equal(h.requests.length, 0);
});

test('management offers only current execution settings and retains scheme selection', async t => {
  const {root} = await harness(t);
  assert.deepEqual(Array.from(root.querySelectorAll('[data-execution-setting]'), input => input.dataset.executionSetting).sort(),
    ['harness_retention_days', 'model_request_timing_enabled']);
  assert.ok(root.querySelector('[data-permission-scheme]'));
  assert.equal(root.querySelector('[data-permission-switch-row]').hidden, false);
  assert.equal(root.querySelector('[data-permission-switch]').checked, true);
});

test('scheme confirmation shows the authorized preview even without access to rule titles', async t => {
  const {w, root} = await harness(t);
  const select = root.querySelector('[data-permission-scheme]');
  select.add(new w.Option('Scheme', 'fixture'));
  const confirmed = [];
  w.PortalUI.confirm = async options => { confirmed.push(options.metadata); return false; };
  for (const allowed of [true, false]) {
    const reads = [];
    w.PortalInstructionClient.execute = async (name, args) => {
      reads.push(name);
      assert.equal(args.scheme_id, 'fixture');
      if (name === 'GetPermissionSchemeActivationPreview') return {
        auth_diff: { complete: false, groups: { total: 1, items: [
          {p: {node: 'team'}, r: {node: 'workspace'}, before: [], after: ['viewer']},
        ] } },
      };
      if (!allowed) throw Object.assign(new Error('denied'), {status: 403});
      return { rules: {trees: {A: {nodes: [{id: 'viewer', title: 'Read access'}]}}} };
    };
    select.value = 'fixture';
    select.dispatchEvent(new w.Event('change'));
    await settle();
    assert.deepEqual(reads, ['GetPermissionSchemeActivationPreview', 'GetPermissionScheme']);
    const rows = confirmed.at(-1);
    assert.ok(rows.some(row => row.label === '未算完' && row.value));
    assert.ok(rows.some(row => row.value.includes(allowed ? 'Read access' : 'viewer')));
    assert.equal(select.disabled, false);
  }
  assert.equal(confirmed.length, 2);
});

test('only admins see the global switch and cancelling keeps enforcement on', async t => {
  const member = await harness(t, {category: 'member'});
  assert.equal(member.root.querySelector('[data-permission-switch-row]').hidden, true);
  const {w, root} = await harness(t);
  const toggle = root.querySelector('[data-permission-switch]');
  const writes = [];
  w.PortalInstructionClient.execute = async (name, args) => {
    writes.push([name, args.enabled]);
    return {enabled: args.enabled};
  };
  w.PortalUIPrimitives.randomUUID = () => w.crypto.randomUUID();
  w.PortalUI.confirm = async () => false;
  toggle.click();
  await settle();
  assert.equal(toggle.checked, true);
  assert.equal(writes.length, 0);
  w.PortalUI.confirm = async () => true;
  toggle.click();
  await settle();
  toggle.click();
  await settle();
  assert.deepEqual(writes, [['SetPermissionSystemEnabled', false], ['SetPermissionSystemEnabled', true]]);
  assert.equal(toggle.checked, true);
});

test('execution settings are hidden and direct navigation refused when neither read nor update is allowed', async t => {
  const h = await harness(t, { category: 'member',
    allows: { GetExecutionSettings: false, UpdateExecutionSettings: false, ListResourceTypes: true } });
  const tab = h.root.querySelector('[data-management-tab="execution"]');
  assert.equal(tab.hidden, true);
  assert.equal(await h.panel.openSection({ view: 'execution' }), false);
  assert.equal(h.root.querySelector('[data-management-view="execution"]').hidden, true);
});

test('execution settings remain discoverable for granted read or update and admins', async t => {
  for (const config of [
    { category: 'member', allows: { GetExecutionSettings: true } },
    { category: 'member', allows: { GetExecutionSettings: false, UpdateExecutionSettings: true } },
    { category: 'portal_admin', allows: { GetExecutionSettings: false, ListResourceTypes: true } },
  ]) {
    const h = await harness(t, config);
    assert.equal(h.root.querySelector('[data-management-tab="execution"]').hidden, false);
  }
});

test('a failed read reports the error and a reload shows the settings', async t => {
  const h = await harness(t);
  h.replies.push(response({ error: 'temporarily unavailable' }, 503));
  await h.open();
  assert.match(h.root.querySelector('[data-network-status]').textContent, /temporarily unavailable/);
  assert.equal(h.shown('port'), '');
  h.root.querySelector('[data-network-reload]').click(); await settle();
  assert.equal(h.shown('port'), '18084');
  assert.equal(h.root.querySelector('[data-network-status]').textContent, '');
});

test('a pending read disables reload and keeps the close guard active', async t => {
  const h = await harness(t);
  let complete;
  h.replies.push(() => new Promise(resolve => { complete = resolve; }));
  await h.open();
  assert.equal(h.panel.isBusy(), true);
  assert.equal(h.root.querySelector('[data-network-reload]').disabled, true);
  h.root.querySelector('[data-network-reload]').click(); await settle();
  assert.equal(h.requests.length, 1);
  complete(response(state()));
  await settle();
  assert.equal(h.panel.isBusy(), false);
  assert.equal(h.root.querySelector('[data-network-reload]').disabled, false);
});
