'use strict';
const { staticPath: fixtureStaticPath } = require("../../support/frontend_fixture_paths.cjs");

// Real pointer/keyboard activation while the live Family table receives updates.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const runtime = path.resolve(__dirname, "../../../management_portal/features/test_framework/tau_runtime/node_modules/playwright");
const browsers = require(fs.existsSync(runtime) ? runtime : 'playwright');
const { PORTAL_COMPONENTS_STYLES } = require('./portal_components_styles.cjs');
const { nativeScript } = require('../../support/native_fixture_modules.cjs');
const root = path.resolve(__dirname, '../../../management_portal/static');
const resident = 'resident_111111111111';
const lineage = 'lineage_222222222222';

async function fixture(browser) {
  const page = await browser.newPage({viewport: {width: 1200, height: 900}});
  page.on('pageerror', error => console.error('pageerror:', error.message));
  const styles = [...PORTAL_COMPONENTS_STYLES, 'portal_design_system', 'portal_themes'];
  // Family status watches account quota through the page's refresh coordinator.
  const scripts = ['portal_state.js', 'portal_text.js', 'portal_translations.js', 'portal_i18n.js', 'portal_ui_primitives.js',
    'portal_ui.js', 'portal_overlay.js', 'resident_protocol.js', 'portal_refresh_coordinator.js',
    'portal_resident_runtime_controller.js', 'chat_workspace_family_status.mjs'];
  const documentHtml = `<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
    ${styles.map(name => `<link rel="stylesheet" href="/static/${name}.css">`).join('')}
    <script>window.__PORTAL_LANGUAGE__ = 'zh-CN';</script>
    ${scripts.map(name => `<script defer src="/static/${name}"></script>`).join('')}
    </head><body><button id="anchor">Family 成员</button><div id="inline"></div></body></html>`;
  await page.route('**/*', route => {
    const url = new URL(route.request().url());
    if (url.hostname !== 'family.fixture.invalid') return route.abort();
    if (url.pathname === '/static/chat_workspace_family_status.mjs') return route.fulfill({
      body: nativeScript(fixtureStaticPath(url.pathname.slice(8)), 'PortalChatWorkspaceFamilyStatus'), contentType: 'text/javascript',
    });
    if (url.pathname.startsWith('/static/')) return route.fulfill({
      body: fs.readFileSync(fixtureStaticPath(url.pathname.slice(8))),
      contentType: url.pathname.endsWith('.css') ? 'text/css' : 'text/javascript',
    });
    return route.fulfill({contentType: 'text/html', body: url.search ? '<!doctype html>' : documentHtml});
  });
  await page.goto('http://family.fixture.invalid/lineage');
  await page.evaluate(({resident, lineage}) => {
    window.listeners = new Map();
    window.policy = {muted_member_ids: [], solo_member_id: ''};
    window.PortalInstructionClient = {execute: async () => policy};
    window.PortalAPI = {get: async () => ({accounts: []})};
    window.family = {title: 'Family', lineage_id: lineage, nodes: [
      {resident_id: resident, title: 'ISCA · cmodel4 数值版', role: 'member'},
      {resident_id: 'resident_333333333333', title: '另一位工作中的成员', role: 'member'},
    ]};
    window.reads = [];
    window.PortalResidentService = {
      projection: async ({residentId}) => residentId === 'facade' ? {family_facade: family}
        : {resident: {backend: 'codex'}, chat_workspace: {actions: {runtime_settings: {}}}},
      runtimeSettings: async id => {
        reads.push(id);
        if (window.pending && id === resident) await pending;
        return {runtime_settings_access: 'available', runtime_settings_revision: 'r' + reads.length,
          runtime_settings_resident_id: id, settings: {model: window.model || 'model-one', reasoning_effort: 'high'}};
      },
      runtimeCatalog: async () => ({}),
    };
    window.change = scope => dispatchEvent(new CustomEvent('portal:change', {
      detail: {resident_changes: {[resident]: [scope]}},
    }));
    const snapshot = count => ({state: {work_state: 'running', queued_count: count, execution_gate: {state: 'open'}}, messages: []});
    window.PortalResidentProtocol = {...PortalResidentProtocol, acquireStates: (ids, listener) => {
      for (const id of ids) listeners.set(id, ({snapshot}) => listener({replace:false, changedResidentIds:[id], states:{[id]:snapshot.state}}));
      return {load: async () => listener({states:Object.fromEntries(ids.map(id=>[id,snapshot(0).state]))}),
        destroy() { ids.forEach(id => listeners.delete(id)); }};
    }, acquire: () => {
      return {load: async () => snapshot(0), destroy() {}};
    }};
    window.update = count => listeners.get('resident_333333333333')({snapshot: snapshot(count)});
    const escapeHtml = value => String(value ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;', '<':'&lt;', '>':'&gt;', '"':'&quot;', "'":'&#39;'}[c]));
    window.statusUI = PortalChatWorkspaceFamilyStatus.createFamilyStatus({escapeHtml, footerTime: String, sessionRestartActive: () => false});
  }, {resident, lineage});
  return page;
}

(async () => {
  for (const engine of ['chromium', 'webkit']) {
    const browser = await browsers[engine].launch({headless: true});
    try {
      for (const mode of ['pointer', 'keyboard', 'inline']) {
        const page = await fixture(browser);
        try {
          await page.evaluate(async mode => {
            window.view = mode === 'inline'
              ? statusUI.mountFamilyStatus('facade', document.getElementById('inline'))
              : await statusUI.openFamilyStatus('facade', {anchor: document.getElementById('anchor')});
          }, mode);
          const link = page.locator(`[data-family-status-row="${resident}"] .familyStatusName`);
          await page.waitForFunction(() => document.querySelector('.familyStatusName, .familyStatusPanel [role="alert"]'));
          assert.deepEqual(await page.locator('.familyStatusPanel [role="alert"]').allTextContents(), []);
          await link.waitFor({state: 'visible'});
          await page.waitForFunction(() => listeners.size === 2 && document.querySelector('.familyStatusPanel')?.getAttribute('aria-busy') === 'false');
          if (mode !== 'keyboard') {
            const summary = page.locator(`[data-family-status-row="${resident}"] .familyStatusRuntime`);
            await summary.getByText('model-one', {exact: false}).waitFor();
            const before = await page.evaluate(() => reads.length);
            await page.evaluate(() => {
              window.pending = new Promise(resolve => { window.resume = resolve; });
              for (let i = 0; i < 20; i++) { update(i); change('runtime'); }
            });
            assert.equal(await page.evaluate(() => reads.length), before);
            assert.match(await summary.innerText(), /model-one/);
            await page.evaluate(() => change('runtime_settings'));
            await page.waitForFunction(() => document.querySelector('.familyStatusPanel').getAttribute('aria-busy') === 'true');
            assert.match(await summary.innerText(), /model-one/, 'background refresh retains the last model');
            await page.evaluate(() => { window.model = 'model-two'; change('runtime'); resume(); });
            await summary.getByText('model-two', {exact: false}).waitFor();
            assert.deepEqual(await page.evaluate(n => reads.slice(n), before), [resident]);
          }
          // Expanded details must keep their owning row when an adjacent
          // member's details are inserted or removed.
          if (mode === 'pointer') {
            await page.locator(`[data-family-status-detail="${resident}"]`).click();
            await page.locator('[data-family-status-detail="resident_333333333333"]').click();
            await page.locator(`[data-family-status-detail="${resident}"]`).click();
            assert.equal(await page.locator('.familyStatusDetails').count(), 1);
            assert.equal(await page.locator('.familyStatusDetails a').evaluate(node => new URL(node.href).searchParams.get('resident')), 'resident_333333333333');
          }
          if (mode === 'keyboard') {
            await link.focus();
            await page.evaluate(() => update(2));
            assert.equal(await link.evaluate(node => node === document.activeElement), true, `${engine}: live status must retain the focused Resident link`);
            await page.keyboard.press('Enter');
          } else {
            const box = await link.boundingBox();
            await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2);
            await page.mouse.down();
            await page.evaluate(() => update(2));
            await page.mouse.up();
          }
          await page.waitForURL(url => url.searchParams.get('resident') === resident, {timeout: 2000});
          const target = new URL(page.url());
          assert.equal(target.searchParams.get('lineage'), lineage);
          assert.equal(target.searchParams.get('open_chat'), '1');
          console.log(`${engine} ${mode}: exact Resident navigation survives live refresh`);
        } finally { await page.close(); }
      }
    } finally { await browser.close(); }
  }
})().catch(error => { console.error(error); process.exit(1); });
