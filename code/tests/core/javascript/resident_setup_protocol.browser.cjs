'use strict';
const { staticPath: fixtureStaticPath } = require("../../support/frontend_fixture_paths.cjs");

const assert = require('node:assert/strict'), fs = require('node:fs'), path = require('node:path');
const {chromium} = require("../../../management_portal/features/test_framework/tau_runtime/node_modules/playwright");
const {PORTAL_COMPONENTS_STYLES} = require('./portal_components_styles.cjs');
const NATIVE_BINDINGS = {chat_workspace_runtime_settings: 'PortalChatWorkspaceRuntimeSettings'};
const root = path.resolve(__dirname, '../../../management_portal/static');
(async () => {
  const browser = await chromium.launch({headless: true});
  try {
    const page = await browser.newPage({viewport: {width: 1280, height: 900}}), errors = [];
    page.setDefaultTimeout(10000);
    page.on('pageerror', error => errors.push(error.message));
    await page.route('**/*', route => {
      const url = new URL(route.request().url());
      if (url.hostname !== 'resident.fixture.invalid') return route.abort();
      if (url.pathname.startsWith('/static/')) return route.fulfill({body: fs.readFileSync(fixtureStaticPath(url.pathname.slice(8))), contentType: url.pathname.endsWith('.css') ? 'text/css' : 'text/javascript'});
      return route.fulfill({contentType: 'text/html', body: '<!doctype html><html lang="zh-CN"><meta charset="utf-8"><body></body></html>'});
    });
    await page.goto('http://resident.fixture.invalid');
    for (const file of [...PORTAL_COMPONENTS_STYLES, 'portal_design_system', 'portal_themes', 'portal_resident_menu']) await page.addStyleTag({url: '/static/' + file + '.css'});
    // Native modules load through the page's module loader (one instance per page)
    // and keep the window names the cases and classic scripts use.
    for (const file of ['portal_text', 'portal_state', 'portal_translations', 'portal_i18n', 'portal_ui_primitives', 'portal_overlay', 'portal_ui', 'portal_model_api_settings', 'chat_workspace_runtime_settings']) {
      const binding = NATIVE_BINDINGS[file];
      if (!binding) await page.addScriptTag({url: '/static/' + file + '.js'});
      else await page.evaluate(async ([url, name]) => { window[name] ??= (await import(url)).default; }, ['/static/' + file + '.mjs', binding]);
    }
    await page.evaluate(() => {
      const catalog = {models: ['m', 'm2'], default_model: 'm', efforts_by_model: {}, service_tiers_by_model: {}, runtime_capabilities: {settings: ['model', 'permission_preset'], permission_presets: ['full-access']}};
      window.calls = []; window.saves = [];
      window.PortalResidentService = {runtimeAccounts: async () => ({accounts: []}), runtimeCatalog: async ({backend, accountId}) => {
        if (backend !== 'codex' || accountId !== 'codex_three') throw new Error('wrong target account');
        return {...catalog, models: ['b-default', 'b-only'], default_model: 'b-default'};
      }, observeSessionRestart: (_id, callback) => {window.notify = callback; return () => {};}};
      window.runtime = PortalChatWorkspaceRuntimeSettings;
      window.dialog = runtime.createSessionRestartDialog();
      window.openDialog = () => dialog.open({resident_id: 'fixture', source: {provider: 'codex', account_id: 'two', has_session: true}, runtime_settings: {model: 'm'}, runtime_catalog: catalog,
        // The server declares which context transfers each target account supports.
        providers: [{id: 'codex', label: 'Codex'}], accounts: {codex: [{id: 'two', account_id: 'codex_two', label: 'two', context_options: [{id: 'preserve', enabled: true, description: '摘要重组'}]}, {id: 'three', account_id: 'codex_three', label: 'three', context_options: [{id: 'preserve', enabled: true, description: '摘要重组'}]}]},
        application: {items: [{path: 'capability_config', status: 'unknown', delivery: 'unknown'}]},
        onSave: async values => {saves.push(values); return {settings: values};}}, async values => {calls.push(values); return {status: 'completed', restart_id: 'done'};}, async () => ({}));
      openDialog();
    });
    assert.equal(await page.locator('[data-session-restart-submit]').isDisabled(), true, 'nothing changed yet');
    assert.equal(await page.locator('[data-runtime-view]').count(), 0, 'account and parameters share one page');
    assert.equal(await page.locator('[data-capability-add]').count(), 0, 'no capability configuration');
    assert.equal(await page.locator('[data-session-restart="strategy"]').count(), 0, 'no same-account restart');
    assert.equal(await page.locator('[data-session-binding-snapshot]').count(), 0);
    await page.locator('[data-session-target]').selectOption(JSON.stringify(['codex', 'three']));
    await page.locator('[data-runtime-panel-reset]').click();
    assert.equal(await page.evaluate(() => calls.length), 0, 'cancelling drops the draft without switching');
    await page.evaluate(() => openDialog());
    await page.locator('[data-runtime-editor="current"] [data-runtime-setting="model"]').selectOption('m2');
    await page.locator('[data-session-restart-submit]').click();
    await page.waitForFunction(() => saves.length === 1);
    assert.equal(await page.evaluate(() => saves[0].model), 'm2');
    assert.equal(await page.evaluate(() => calls.length), 0, 'saving parameters keeps the Session');
    await page.evaluate(() => openDialog());
    await page.locator('[data-session-target]').selectOption(JSON.stringify(['codex', 'three']));
    const model = page.locator('[data-runtime-editor="target"] [data-runtime-setting="model"]');
    await model.waitFor({state: 'visible'});
    assert.deepEqual(await model.locator('option').allTextContents(), ['b-default (default)', 'b-default', 'b-only']);
    assert.equal(await page.locator('[data-runtime-editor="current"]').isVisible(), false);
    await model.selectOption('b-only');
    assert.equal(await page.locator('[data-memory-method]').inputValue(), 'preserve');
    for (const width of [1280, 390]) {
      await page.setViewportSize({width, height: 900});
      await page.locator('[data-session-restart-submit]').scrollIntoViewIfNeeded();
      const size = await page.locator('[role="dialog"]').evaluate(el => ({width: el.getBoundingClientRect().width, scroll: el.scrollWidth, client: el.clientWidth}));
      assert(size.width <= width && size.scroll <= size.client + 1, 'dialog must fit without horizontal overflow');
    }
    if (process.env.PORTAL_UI_EVIDENCE) await page.screenshot({path: process.env.PORTAL_UI_EVIDENCE, fullPage: true});
    await page.locator('[data-session-restart-submit]').click();
    const payload = await page.evaluate(() => calls[0]);
    assert.equal(payload.model, 'b-only');
    assert.equal(payload.target_account, 'three');
    assert.equal(await page.evaluate(() => saves.length), 1, 'only the earlier edit was saved to the source');
    for (const key of ['operation', 'context_strategy', 'active_execution_policy', 'resume_failed_input']) {
      assert.equal(Object.hasOwn(payload, key), false, key);
    }
    assert.equal(await page.locator('.portalSessionRestartOverlay').isVisible(), false);
    assert.deepEqual(errors, []);
    console.log('PASS browser: one-page runtime panel; cancel/save/switch; 1280/390px; one Chromium page');
  } finally {await browser.close();}
})().catch(error => {console.error(error); process.exitCode = 1;});
