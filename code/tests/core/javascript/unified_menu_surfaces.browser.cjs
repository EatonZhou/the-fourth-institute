'use strict';

const assert = require('node:assert/strict');
const path = require('node:path');
const { chromium } = require('../../../management_portal/features/test_framework/tau_runtime/node_modules/playwright');
const { PORTAL_COMPONENTS_STYLES } = require('./portal_components_styles.cjs');

const assets = path.resolve(__dirname, '../../../management_portal/static');

(async () => {
  const browser = await chromium.launch({headless: true});
  try {
    const page = await browser.newPage({viewport: {width: 1024, height: 800}});
    const errors = [];
    page.on('pageerror', error => errors.push(error.message));
    const origin = 'http://localhost';
    await page.route('**/*', route => {
      const url = new URL(route.request().url());
      if (url.origin !== origin) return route.abort();
      if (url.pathname === '/') return route.fulfill({contentType: 'text/html', body: '<main id="workshop"></main>'});
      if (url.pathname === '/static/portal_resident_menu.css') {
        return route.fulfill({contentType: 'text/css', path: path.join(assets, 'portal_resident_menu.css')});
      }
      if (/^\/static\/(?:[\w.-]+\/)*[\w.-]+\.(?:m?js|json)$/.test(url.pathname)) {
        return route.fulfill({contentType: url.pathname.endsWith('.json') ? 'application/json' : 'text/javascript', path: path.join(assets, url.pathname.slice(8))});
      }
      return route.abort();
    });
    await page.goto(origin);
    for (const name of [...PORTAL_COMPONENTS_STYLES, 'portal_workspace_menu', 'principal_backpack', 'lineage_templates', 'template_workshop']) {
      await page.addStyleTag({path: path.join(assets, name + '.css')});
    }
    for (const name of ['portal_state', 'portal_text', 'portal_i18n', 'portal_ui_primitives', 'portal_overlay', 'portal_ui', 'portal_detail_surface',
      'portal_workspace_menu', 'principal_backpack']) {
      await page.addScriptTag({path: path.join(assets, name + '.js')});
    }
    await page.evaluate(() => {
      window.PortalButtonTooltips = {hide() {}};
      window.PortalAPI = {get: () => new Promise(() => {})};
      window.PortalIdentity = {permissionSystemOff: async () => false};
      window.PortalInstructionClient = {execute: () => new Promise(() => {})};
      window.workspaceMenu = PortalWorkspaceMenu.create({execute: async (instruction, args) => {
        if (instruction === 'ResolveResource') return {
          resource: {resource_id: args.address, version: 1, title: 'Fixture workspace'},
          target: {directory_status: 'available'},
          operations: ['update'],
        };
        if (instruction === 'GetResourceType') return {updatable: true};
        throw new Error(instruction);
      }});
    });

    const activeMenu = () => page.locator('.portalMenuSurface:visible');
    await page.evaluate(() => workspaceMenu.open({workspaceId: 'workspace_0123456789ab'}));
    assert.equal(await activeMenu().locator('[data-workspace-menu-name]').inputValue(), 'Fixture workspace');
    await activeMenu().locator('[data-portal-detail-close]').click();
    assert.equal(await activeMenu().count(), 0);
    await page.evaluate(() => workspaceMenu.destroy());

    await page.evaluate(async () => {
      const {loadGraphVendor} = await import("/static/portal_graph_vendor.mjs");
      await loadGraphVendor(path => path);
      const {LineageTemplateResidentMenu} = await import("/static/lineage_template_resident_menu.js");
      window.templateMenu = LineageTemplateResidentMenu.create({
        root: document.querySelector('#workshop'), draft: {kind: 'role'}, editorState: {},
        readDraft() {}, projection: () => ({
          body: {presentation: {residents: {fixture: {title: 'Draft Resident', settings: {model: 'fixture'}}}}},
        }),
      });
      await templateMenu.open('fixture');
    });
    const template = activeMenu();
    assert.equal(await template.getByRole('heading', {name: 'Draft Resident'}).count(), 1);
    await template.locator('[data-template-menu-tab="settings"]').click();
    assert.equal(await template.locator('[data-template-menu-tab="settings"]').getAttribute('aria-selected'), 'true');
    assert.match(await template.getByRole('tabpanel').innerText(), /"model": "fixture"/);
    await template.locator('[data-portal-detail-close]').click();
    await page.evaluate(() => templateMenu.destroy());

    await page.evaluate(() => PortalPrincipalBackpack.open({principalId: 'fixture'}).then(() => undefined));
    assert.equal(await activeMenu().getByRole('heading', {name: 'Menu', exact: true}).count(), 1);
    await activeMenu().locator('[data-portal-detail-close]').click();
    await activeMenu().waitFor({state: 'hidden'});
    assert.deepEqual(errors, []);
    console.log('Workspace, Template Resident and principal dialogs share the frame and retain panel behavior');
  } finally {
    await browser.close();
  }
})().catch(error => {
  console.error(error);
  process.exitCode = 1;
});
