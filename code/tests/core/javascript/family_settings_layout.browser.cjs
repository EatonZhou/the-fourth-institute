'use strict';
const { staticPath: fixtureStaticPath } = require("../../support/frontend_fixture_paths.cjs");

// Real menu shell and Family table, with isolated member data. No live writes.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { chromium } = require("../../../management_portal/features/test_framework/tau_runtime/node_modules/playwright");
const { loadMenuScript } = require('./resident_menu_scripts.cjs');
const { PORTAL_COMPONENTS_STYLES } = require('./portal_components_styles.cjs');
const root = path.resolve(__dirname, '../../../management_portal/static');
(async () => {
  const browser = await chromium.launch({ headless: true });
  try {
    const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
    const errors = [];
    page.on('pageerror', error => errors.push(error.message));
    await page.route('**/*', route => {
      const url = new URL(route.request().url());
      if (url.hostname !== 'family.fixture.invalid') return route.abort();
      if (url.pathname.startsWith('/static/')) return route.fulfill({
        body: fs.readFileSync(fixtureStaticPath(url.pathname.slice(8))),
        contentType: url.pathname.endsWith('.css') ? 'text/css' : 'text/javascript',
      });
      return route.fulfill({ contentType: 'text/html', body: '<!doctype html><html lang="zh-CN" data-portal-theme="light"><meta charset="utf-8"><body></body></html>' });
    });
    await page.goto('http://family.fixture.invalid');
    for (const name of [...PORTAL_COMPONENTS_STYLES, 'portal_workbench', 'lineage_workbench', 'portal_design_system', 'portal_themes', 'portal_resident_menu']) {
      await page.addStyleTag({ url: '/static/' + name + '.css' });
    }
    for (const name of ['portal_text', 'portal_state', 'portal_translations', 'portal_i18n', 'portal_ui_primitives',
      'portal_overlay', 'portal_ui', 'portal_detail_surface', 'portal_society_service', 'portal_resident_menu',
      'resident_protocol', 'portal_refresh_coordinator', 'chat_workspace_family_status']) {
      await loadMenuScript(page, name);
    }
    await page.evaluate(async () => {
      PortalI18n.apply('en');
      // Open the production menu shell through its local group adapter, then
      // populate its existing Family slot without requesting business objects.
      window.menu = await PortalResidentMenu.open({ lineage: { lineage_id: 'fixture', nodes: [] },
        group: { active: 'fixture', tabs: [{ key: 'fixture', label: 'Family' }], render() {} } });
      document.getElementById('nodeMenuGroupPanel').hidden = true;
      document.getElementById('nodeIdentityPanel').hidden = false;
      document.getElementById('nodeSettingsForm').hidden = true;
      document.querySelector('.nodeSettingsResidentTabs').hidden = false;
      document.getElementById('nodeMenuGroupTabs').hidden = true;
      const container = document.getElementById('nodeMenuFamilySettings');
      container.hidden = false;
      container.innerHTML = '<p>在这里查看和调整 Family 内部成员的工作状态、Backend、账号与接单设置。</p><div data-members></div><button id="after-members">管理成员</button>';
      const nodes = Array.from({ length: 12 }, (_, i) => ({ resident_id: 'fixture_' + i, role: 'member', title: 'ArchExplorer 开发团队 · 成员 ' + i }));
      let chatPolicy = {muted_member_ids: [], solo_member_id: ''};
      window.PortalInstructionClient = {execute: async (name, args) => {
        if (name === 'UpdateFamilyChatPreferences') {
          if (args.control === 'mute') chatPolicy.muted_member_ids = args.enabled ? [args.member_id] : [];
          else chatPolicy.solo_member_id = args.enabled ? args.member_id : '';
        }
        return {...chatPolicy};
      }};
      window.PortalAPI = { get: async () => ({ accounts: [] }) };
      window.PortalResidentRuntimeController = { bind: (_id, handlers) => {
        window.refreshMember = () => handlers.onState({});
        return ({
        state: () => ({ canEdit: true }), destroy() {},
        load: async () => ({ detail: { resident: { backend: 'codex' }, backend_capabilities: {runtime_capabilities: {settings: ['service_tier']}} }, settings: { model: 'gpt-model-long-name', reasoning_effort: '' } }),
      }); } };
      window.PortalResidentProtocol = { ...PortalResidentProtocol, loadSnapshot: async () => ({}),
        acquireStates: (ids, listener) => ({
          destroy() {}, load: async () => listener({states: Object.fromEntries(ids.map(id => [id,
            {work_state: 'idle', execution_gate: {state: 'open'}}]))}),
        }), acquire: () => ({
        destroy() {}, load: async () => ({ state: { work_state: 'idle', execution_gate: { state: 'open' } }, messages: [] }),
      }) };
      const status = PortalChatWorkspaceFamilyStatus.createFamilyStatus({
        escapeHtml: PortalUIPrimitives.escapeHtml, footerTime: x => x, sessionRestartActive: () => false,
      });
      window.familyView = status.createFamilyStatusView('fixture', null, null,
        () => ({ title: 'Family', lineage_id: 'fixture', nodes }), container.querySelector('[data-members]'));
      familyView.open();
    });
    await page.waitForFunction(() => document.querySelectorAll('[data-family-status-row]').length === 12 || document.querySelector('[data-members] [role=alert]'));
    assert.equal(await page.locator('[data-family-status-row]').count(), 12, await page.locator('[data-members]').innerText());
    await page.waitForFunction(() => document.querySelector('.familyStatusRuntime')?.textContent.includes('gpt-model-long-name'));
    const mute = page.locator('[data-family-status-row="fixture_0"] [data-family-mix="mute"]');
    await mute.click();
    await page.waitForFunction(() => document.querySelector('[data-member="fixture_0"][data-family-mix="mute"]').getAttribute('aria-pressed') === 'true');
    await page.locator('[data-member="fixture_1"][data-family-mix="solo"]').click();
    await page.waitForFunction(() => document.querySelector('[data-member="fixture_1"][data-family-mix="solo"]').getAttribute('aria-pressed') === 'true');
    await page.locator('[data-member="fixture_1"][data-family-mix="solo"]').click();
    await page.waitForFunction(() => document.querySelector('[data-member="fixture_0"][data-family-mix="mute"]').getAttribute('aria-pressed') === 'true');
    let sawHorizontalScroll = false;
    for (const width of [1440, 840, 600, 390]) {
      await page.setViewportSize({ width, height: 900 });
      const gutter = await page.evaluate(() => {
        const panel = document.querySelector('.portalMenuPanels');
        panel.scrollTop = 0;
        panel.scrollLeft = 0;
        const edge = document.querySelector('.residentMenuNavigation').getBoundingClientRect();
        return { x: edge.right + 3, y: edge.top + edge.height / 2 };
      });
      await page.mouse.move(gutter.x, gutter.y);
      await page.mouse.wheel(0, 180);
      await page.waitForFunction(() => document.querySelector('.portalMenuPanels').scrollTop > 0);
      const metrics = await page.evaluate(async () => {
        const body = document.querySelector('.portalMenuPanels');
        const nav = document.querySelector('.nodeSettingsTabs');
        let scroller = document.querySelector('.familyStatusBody');
        body.scrollLeft = 0;
        const navLeft = nav.getBoundingClientRect().left;
        body.scrollLeft = 10000;
        const scrollBefore = body.scrollLeft;
        refreshMember();
        scroller = document.querySelector('.familyStatusBody');
        await new Promise(resolve => requestAnimationFrame(resolve));
        const r = body.getBoundingClientRect(), n = nav.getBoundingClientRect();
        const hit = document.elementFromPoint(n.left + n.width / 2, n.top + 10);
        body.scrollTop = 10000;
        const action = document.getElementById('after-members').getBoundingClientRect();
        const runtimeFits = [...document.querySelectorAll('.familyStatusRuntime')].every(label => {
          const cell = label.closest('td').getBoundingClientRect();
          const range = document.createRange();
          range.selectNodeContents(label);
          return [...range.getClientRects()].every(rect => rect.left >= cell.left && rect.right <= cell.right);
        });
        return { outerScroll: body.scrollLeft, tableScroll: scroller.scrollLeft, overflow: body.scrollWidth - body.clientWidth,
          runtimeFits,
          scrollPreserved: body.scrollLeft === scrollBefore,
          navStable: Math.abs(n.left - navLeft) < 1, navUncovered: nav.contains(hit),
          inContent: r.left >= n.right && r.right <= body.getBoundingClientRect().right,
          bottomReachable: action.bottom <= body.getBoundingClientRect().bottom,
          height: scroller.clientHeight, contentHeight: scroller.scrollHeight };
      });
      console.log(JSON.stringify({ width, ...metrics }));
      assert.equal(metrics.tableScroll, 0, 'the table stays in the settings pane scroll flow');
      sawHorizontalScroll ||= metrics.outerScroll > 0;
      assert.ok(metrics.runtimeFits, 'complete runtime labels must wrap within their backend cells, without overlapping quota');
      assert.ok(metrics.scrollPreserved, 'live updates must preserve the table reading position');
      assert.ok((metrics.outerScroll === metrics.overflow) && metrics.navStable && metrics.navUncovered && metrics.inContent,
        'the wide member table must scroll only to the right of the divider');
      assert.ok(metrics.bottomReachable && metrics.height >= metrics.contentHeight - 1,
        'Settings retains one vertical scrollbar and its bottom actions stay reachable');
    }
    assert.ok(sawHorizontalScroll, 'a narrow viewport exercises horizontal scrolling');
    assert.deepEqual(errors, []);
    if (process.env.FAMILY_SETTINGS_SCREENSHOT) {
      await page.setViewportSize({ width: 840, height: 900 });
      await page.evaluate(() => {
        document.querySelector('.familyStatusBody').scrollLeft = 0;
        document.querySelector('.portalMenuPanels').scrollTop = 0;
      });
      await page.screenshot({ path: process.env.FAMILY_SETTINGS_SCREENSHOT });
    }
    await page.evaluate(() => { familyView.destroy(); menu.destroy(); });
  } finally { await browser.close(); }
})().catch(error => { console.error(error); process.exitCode = 1; });
