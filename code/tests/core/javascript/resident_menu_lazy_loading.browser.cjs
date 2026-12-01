'use strict';
const { staticPath: fixtureStaticPath } = require("../../support/frontend_fixture_paths.cjs");

// Exercise the actual navigation loader on a page with no preloaded menu parts.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {chromium} = require("../../../management_portal/features/test_framework/tau_runtime/node_modules/playwright");
const root = path.resolve(__dirname, '../../../management_portal/static');
const groups = JSON.parse(fs.readFileSync(path.join(root, '../script_groups.json'), 'utf8'));

(async () => {
  const browser = await chromium.launch({headless: true});
  try {
    const page = await browser.newPage();
    const errors = [], loaded = [];
    page.on('pageerror', error => console.error(error.stack) || errors.push(error.message));
    await page.route('**/*', async route => {
      const url = new URL(route.request().url());
      if (url.hostname !== 'menu.fixture.invalid') return route.abort();
      if (url.pathname.startsWith('/static/')) {
        loaded.push(url.pathname);
        const source = url.pathname === '/static/portal_resource_routes.js'
          ? process.env.PORTAL_TEST_RESOURCE_ROUTES : fixtureStaticPath(url.pathname.slice(8));
        return route.fulfill({body: fs.readFileSync(source),
          contentType: url.pathname.endsWith('.css') ? 'text/css' : 'text/javascript'});
      }
      if (url.pathname.startsWith('/api/')) return route.fulfill({json: {}});
      return route.fulfill({contentType: 'text/html', body: '<!doctype html><html><body></body></html>'});
    });
    await page.goto('http://menu.fixture.invalid');
    const {PORTAL_COMPONENTS_STYLES} = require('./portal_components_styles.cjs');
    for (const name of [...PORTAL_COMPONENTS_STYLES, 'portal_workbench', 'portal_design_system', 'portal_themes']) await page.addStyleTag({url: `/static/${name}.css`});
    for (const name of ['portal_text', 'portal_state', 'portal_translations', 'portal_i18n',
      'portal_ui_primitives', 'portal_overlay', 'portal_theme', 'portal_resource_routes', 'portal_resource_chips']) {
      await page.addScriptTag({url: `/static/${name}.js`});
    }
    // Lineage preloads Chat through this declared group. Resident Menu and all
    // its parts must still be discovered by navigation, not by a test-only list.
    for (const url of groups['chat-workspace']) await page.addScriptTag({url});
    await page.evaluate(() => {
      // Only isolate unrelated identity/catalog/inbox services, not the loader
      // or any Resident Menu factory. The group adapter avoids business writes.
      window.PortalAPI = {get: async () => ({})};
      window.PortalIdentity = {peek: () => ({username: ''}), load: async () => ({username: ''})};
      window.PortalConversationStore = {};
      window.PortalAgentInbox = {mount() {}};
      window.PortalMailboxAlerts = {mount() {}};
    });
    await page.addScriptTag({url: '/static/portal_nav.js'});
    const result = await page.evaluate(async () => {
      const unloaded = !window.PortalResidentMenu && !window.PortalResidentMenuMemory;
      const opening = PortalNav.openResidentMenu({
        lineage: {lineage_id: 'fixture', nodes: []},
        group: {active: 'family', tabs: [{key: 'family', label: 'Family'}], render(_key, container) {
          container.textContent = 'Family settings fixture';
        }},
      });
      if (!document.querySelector("dialog.portalResidentMenuLoading[open]")) throw new Error("missing synchronous cold menu");
      const menu = await opening;
      return {unloaded, opened: Boolean(menu), noGlobalFactories: !window.PortalResidentMenuMemory && !window.PortalResidentMenu};
    });
    assert.deepEqual(result, {unloaded: true, opened: true, noGlobalFactories: true});
    await page.locator('#nodeMenuGroupPanel').waitFor({state: 'visible'});
    assert.equal(await page.locator('#nodeMenuGroupPanel').textContent(), 'Family settings fixture');
    assert.equal(loaded.filter(url => url === '/static/portal_resident_menu_memory.mjs').length, 1);
    assert.equal(loaded.some(url => url.startsWith('/static/principal_backpack.')), false);
    await page.locator('#nodeSettingsModal [data-portal-detail-close]').evaluate(button => button.click());
    await page.locator('#nodeSettingsModal').waitFor({state: 'hidden'});
    const duration = await page.evaluate(async () => {
      window.PortalResidentProjection.peek = () => ({resident: {title: "Fixture title", description: "Fixture description", lineage_id: "fixture"}, family_facade: {nodes: Array.from({length: 80}, () => ({title: "Fixture member"}))}});
      window.PortalInstructionClient = {execute: name => {
        if (name === "GetLineage") return new Promise(resolve => { window.finishResidentRead = resolve; });
        if (name === "ListResidentStates") return Promise.resolve({states: []});
        throw new Error("Repeated identity read: " + name);
      }};
      const start = performance.now();
      window.pendingMenu = PortalNav.openResidentMenu({residentId: "resident_fixture"});
      while (document.querySelector("#nodeSettingsModal").hidden) await new Promise(requestAnimationFrame);
      if (!document.querySelector("#nodeSettingsModal [role=status]").textContent.includes("Fixture description"))
        throw new Error("Missing cached Resident details");
      if (document.querySelector("#nodeSettingsModal [role=status] li")?.textContent !== "Fixture member")
        throw new Error("Missing cached Family member");
      return performance.now() - start;
    });
    assert.ok(duration < 100, `warm dialog took ${duration}ms`);
    const preview = page.locator('#nodeSettingsModal .portalMenuPanels[role=status]');
    assert.equal(await page.locator('#nodeSettingsModal .nodeSettingsBody').isVisible(), false);
    assert.ok(await preview.evaluate(panel => {
      const bounds = panel.getBoundingClientRect();
      const surface = panel.closest('[data-portal-detail-surface]').getBoundingClientRect();
      panel.scrollTop = panel.scrollHeight;
      return bounds.height > 0 && bounds.bottom <= surface.bottom && panel.scrollTop > 0;
    }), 'long roster must scroll inside the dialog');
    await page.keyboard.press('Escape');
    await page.locator('#nodeSettingsModal').waitFor({state: 'hidden'});
    assert.equal(await page.evaluate(async () => {
      finishResidentRead({lineage: {lineage_id: "fixture"}});
      return await pendingMenu === null && document.querySelector("#nodeSettingsModal").hidden;
    }), true);
    console.log(`Resident name, description and Family roster visible with Lineage read held: ${duration}ms`);
    assert.deepEqual(errors, []);
    console.log('Resident Menu opens through the cold navigation loader with all factories ready');
  } finally {
    await browser.close();
  }
})().catch(error => {console.error(error); process.exitCode = 1;});
