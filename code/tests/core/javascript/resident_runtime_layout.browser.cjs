'use strict';
const { staticPath: fixtureStaticPath } = require("../../support/frontend_fixture_paths.cjs");
const {nativeScript} = require('../../support/native_fixture_modules.cjs');
const NATIVE = {portal_detail_surface: 'PortalDetailSurface', chat_workspace_runtime_settings: 'PortalChatWorkspaceRuntimeSettings'};

// Production runtime panel, overlay owner and CSS; provider mutations stay in this fixture.
// The panel shows the account and the parameters on one page, in a dialog and
// in place inside a host form (the Resident menu).
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {chromium} = require("../../../management_portal/features/test_framework/tau_runtime/node_modules/playwright");
const {PORTAL_COMPONENTS_STYLES} = require('./portal_components_styles.cjs');
const root = path.resolve(__dirname, '../../../management_portal/static');
(async () => {
  const browser = await chromium.launch({headless: true, ...(process.env.PORTAL_TEST_CHROMIUM ? {executablePath: process.env.PORTAL_TEST_CHROMIUM} : {})});
  try {
    const page = await browser.newPage({locale: 'zh-CN', viewport: {width: 1200, height: 900}});
    const errors = [];
    page.on('pageerror', error => errors.push(error.message));
    await page.route('**/*', route => {
      const url = new URL(route.request().url());
      if (url.hostname !== 'runtime.fixture.invalid') return route.abort();
      if (url.pathname.startsWith('/static/')) return route.fulfill({body: fs.readFileSync(fixtureStaticPath(url.pathname.slice(8))), contentType: url.pathname.endsWith('.css') ? 'text/css' : 'text/javascript'});
      return route.fulfill({contentType: 'text/html; charset=utf-8', body: '<!doctype html><html lang="zh-CN" data-portal-theme="light"><meta charset="utf-8"><body><button id="background">背景操作</button><form id="hostForm" style="width:520px;margin:16px"><div id="inlineHost"></div></form></body></html>'});
    });
    await page.goto('http://runtime.fixture.invalid');
    for (const name of [...PORTAL_COMPONENTS_STYLES, 'portal_workbench', 'lineage_workbench', 'portal_design_system', 'portal_themes', 'portal_resident_menu']) await page.addStyleTag({url: '/static/' + name + '.css'});
    for (const name of ['portal_text', 'portal_state', 'portal_translations', 'portal_i18n', 'portal_ui_primitives', 'portal_overlay', 'portal_ui', 'portal_detail_surface', 'portal_model_api_settings', 'chat_workspace_runtime_settings']) {
      await page.addScriptTag(NATIVE[name] ? {content: nativeScript(fixtureStaticPath(name + '.mjs'), NATIVE[name])} : {url: '/static/' + name + '.js'});
    }
    await page.evaluate(() => {
      window.requests = []; window.saves = []; window.backgroundClicks = 0; window.hostSubmits = 0;
      document.getElementById('background').onclick = () => backgroundClicks++;
      document.getElementById('hostForm').addEventListener('submit', event => {event.preventDefault(); hostSubmits++;});
      const catalog = {models: ['m', 'm2'], default_model: 'm', efforts_by_model: {m: ['low', 'high'], m2: ['low', 'high']}, service_tiers_by_model: {}, runtime_capabilities: {settings: ['model', 'reasoning_effort', 'permission_preset', 'collaboration_mode'], permission_presets: ['full-access'], sleep_tool: true}};
      const choices = [{id: 'preserve', enabled: true, description: '摘要重组'}];
      window.PortalResidentService = {runtimeAccounts: async () => ({accounts: []}), runtimeCatalog: async () => catalog, observeSessionRestart: () => () => {}, refreshSessionRestart: async () => ({})};
      PortalUI.toast = message => {throw new Error(message);};
      const api = PortalChatWorkspaceRuntimeSettings;
      window.initializationRequests = [];
      PortalResidentService.retryResidentInitialization = async (rid, values) => {
        initializationRequests.push({rid, ...values}); return {status: 'running'};
      };
      window.config = extra => ({resident_id: 'fixture', source: {provider: 'codex', account_id: 'one'}, runtime_settings: {model: 'm'}, runtime_catalog: catalog,
        credits_confirmation: {allowed: true, scope: 'target_session'},
        providers: [{id: 'codex', label: 'Codex'}, {id: 'claude', label: 'Claude'}], accounts: {codex: [{id: 'one', context_options: choices}, {id: 'two', context_options: choices}], claude: [{id: 'claude_one', context_options: choices}]},
        onSave: async values => {saves.push(values); return {settings: values};}, ...extra});
      window.openSettings = (extra = {}) => {
        window.dialog?.destroy();
        window.dialog = api.createSessionRestartDialog();
        dialog.open(config(extra), async values => {requests.push(values); return {status: 'completed'};});
      };
      window.inlineDone = 0;
      window.mountInline = () => {
        window.inline?.destroy();
        window.inline = api.createRuntimePanel({inline: true, onDone: () => inlineDone++});
        document.getElementById('inlineHost').replaceChildren(inline.element);
        inline.open(config(), async values => {requests.push(values); return {status: 'completed'};});
      };
      openSettings();
    });
    const surface = page.locator('.portalSessionRestartOverlay .portalRuntimeSettingsSurface');
    assert.equal(await page.locator('[data-runtime-view]').count(), 0, 'no tabs');
    for (const width of [1200, 840, 390]) {
      await page.setViewportSize({width, height: 900});
      const box = await surface.boundingBox();
      assert.ok(box.x >= 0 && box.x + box.width <= width && box.y >= 0 && box.y + box.height <= 900, 'dialog fits: ' + JSON.stringify({width, box}));
      const body = page.locator('.portalSessionRestartOverlay [data-portal-detail-body]');
      assert.ok(await body.evaluate(el => el.scrollWidth <= el.clientWidth + 1), 'no horizontal overflow');
      const close = await page.locator('[data-session-restart-close]').boundingBox();
      assert.ok(box.x + box.width - close.x - close.width < 24, 'close action stays at the right edge');
      assert.ok(await page.locator('[data-runtime-section="account"]').isVisible());
      assert.ok(await page.locator('[data-runtime-editor="current"]').isVisible(), 'account and parameters are on the same page');
    }
    await page.setViewportSize({width: 1200, height: 900});
    if (process.env.RUNTIME_SETTINGS_SCREENSHOT) await surface.screenshot({path: process.env.RUNTIME_SETTINGS_SCREENSHOT});
    // X, Escape and the backdrop close without changing anything.
    await page.locator('[data-session-restart-close]').click();
    await page.locator('#background').click();
    await page.evaluate(() => openSettings()); await page.keyboard.press('Escape'); await page.locator('#background').click();
    await page.evaluate(() => openSettings()); await page.mouse.click(3, 3); await page.locator('#background').click();
    assert.equal(await page.evaluate(() => backgroundClicks), 3);
    assert.equal(await page.locator('body').evaluate(el => el.classList.contains('modalOpen')), false);
    // The bound account can be absent from the list of migration destinations.
    // Editing its model still uses the current account's catalog.
    await page.evaluate(() => openSettings({
      source: {provider: 'codex', account_id: 'codex_zero'},
      runtime_settings: {model: 'gpt-6.2-astra', reasoning_effort: 'high', account_selection: 'fixed'},
      runtime_catalog: {...config().runtime_catalog, models: ['gpt-6.2-astra', 'gpt-6.3-astra'],
        efforts_by_model: {'gpt-6.2-astra': ['high'], 'gpt-6.3-astra': ['high']}},
    }));
    assert.equal(await page.locator('[data-session-target]').inputValue(), '');
    assert.equal(await page.locator('[data-session-restart-submit]').isDisabled(), true, 'nothing changed');
    await page.selectOption('[data-runtime-editor="current"] [data-runtime-setting="model"]', 'gpt-6.3-astra');
    assert.equal(await page.locator('[data-session-restart-submit]').isEnabled(), true, 'a model edit needs no migration target');
    assert.match(await page.locator('[data-runtime-save-hint]').innerText(), /下一轮|next turn/);
    await page.click('[data-session-restart-submit]');
    await page.waitForFunction(() => saves.length === 1);
    assert.equal(await page.evaluate(() => saves[0].model), 'gpt-6.3-astra');
    assert.equal(await page.evaluate(() => requests.length), 0, 'saving parameters keeps the Session');
    assert.equal(await page.locator('.portalSessionRestartOverlay').isVisible(), false, 'a saved change closes the dialog');
    await page.evaluate(() => openSettings());
    await page.selectOption('[data-session-backend]', 'claude');
    await page.selectOption('[data-session-target]', JSON.stringify(['claude', 'claude_one']));
    await page.waitForFunction(() => document.querySelector('[data-target-editor-host] [data-runtime-setting="model"]')?.selectedOptions[0]?.textContent === 'm (default)');
    assert.equal(await page.locator('[data-runtime-editor="current"]').isVisible(), false, 'a cross-Provider switch shows the target parameters');
    assert.equal(await page.locator('[data-memory-method]').inputValue(), 'preserve');
    assert.equal(await page.locator('[data-session-restart-submit]').innerText(), await page.evaluate(() => PortalI18n.t('切换账号')));
    await page.locator('[data-runtime-panel-reset]').click();
    assert.equal(await page.evaluate(() => requests.length), 0, 'cancel does not switch');
    await page.evaluate(() => openSettings());
    await page.selectOption('[data-session-backend]', 'claude');
    await page.selectOption('[data-session-target]', JSON.stringify(['claude', 'claude_one']));
    await page.waitForFunction(() => document.querySelector('[data-target-editor-host] [data-runtime-setting="model"]')?.selectedOptions[0]?.textContent === 'm (default)');
    await page.click('[data-session-restart-submit]');
    await page.waitForFunction(() => requests.length === 1);
    assert.equal(await page.evaluate(() => requests[0].model), 'm', 'switch submits the model displayed by the default option');
    // A same-Provider switch only saves the account configuration.
    await page.evaluate(() => openSettings());
    await page.selectOption('[data-session-target]', JSON.stringify(['codex', 'two']));
    assert.equal(await page.locator('[data-session-credits-consent]').isVisible(), false);
    await page.click('[data-session-restart-submit]');
    await page.waitForFunction(() => requests.length === 2);
    assert.deepEqual(await page.evaluate(() => requests.map(request =>
      ['operation', 'context_strategy', 'active_execution_policy', 'credits_consent'].filter(key => Object.hasOwn(request, key)))), [[], []]);
    // A failed or running initialization continues from the same panel.
    await page.evaluate(() => openSettings({initialization: {initialization_id: 'original-init', status: 'running'}}));
    assert.equal(await page.locator('[data-session-restart-submit]').innerText(), await page.evaluate(() => PortalI18n.t('继续当前初始化')));
    assert.equal(await page.locator('[data-runtime-section="account"]').isVisible(), false);
    assert.equal(await page.locator('[data-session-credits-consent]').isChecked(), false);
    await page.check('[data-session-credits-consent]');
    await page.click('[data-session-restart-submit]');
    await page.waitForFunction(() => initializationRequests.length === 1);
    const initialization = await page.evaluate(() => initializationRequests[0]);
    assert.equal(initialization.expected_initialization_id, 'original-init');
    assert.deepEqual(initialization.credits_consent, {account_id: 'one', confirmed: true});
    assert.equal(await page.evaluate(() => requests.length), 2, 'initialization must not start a Session replacement');
    await page.evaluate(() => openSettings({initialization: {initialization_id: 'next-init', status: 'running'}}));
    assert.equal(await page.locator('[data-session-credits-consent]').isChecked(), false, 'a later attempt cannot inherit confirmation');
    await page.locator('[data-session-restart-close]').click();
    await page.evaluate(() => openSettings({initialization: {initialization_id: 'next-init', status: 'running'}, credits_confirmation: {allowed: false}}));
    assert.equal(await page.locator('[data-session-credits-consent]').isVisible(), false, 'only humans can confirm');
    await page.locator('[data-session-restart-close]').click();
    // In place, inside the host's own form: the same panel, and its buttons never submit the host.
    await page.evaluate(() => mountInline());
    const inlinePanel = page.locator('#inlineHost .portalRuntimePanel.is-inline');
    assert.equal(await inlinePanel.evaluate(el => el.tagName), 'DIV');
    assert.ok(await inlinePanel.locator('[data-runtime-section="account"]').isVisible());
    assert.equal(await inlinePanel.locator('[data-runtime-panel-reset]').isDisabled(), true, 'nothing to revert');
    if (process.env.RUNTIME_SETTINGS_INLINE_SCREENSHOT) await inlinePanel.screenshot({path: process.env.RUNTIME_SETTINGS_INLINE_SCREENSHOT});
    await inlinePanel.locator('[data-runtime-editor="current"] [data-runtime-setting="model"]').selectOption('m2');
    await page.waitForFunction(() => saves.length === 2);
    assert.equal(await inlinePanel.locator('[data-runtime-editor="current"] [data-runtime-setting="model"]').inputValue(), 'm2');
    assert.equal(await inlinePanel.locator('[data-runtime-panel-reset]').isDisabled(), true, 'saved changes are the new baseline');
    assert.equal(await page.evaluate(() => inlineDone), 0, 'autosave keeps the panel open');
    assert.equal(await page.evaluate(() => hostSubmits), 0, 'the panel does not submit the host form');
    const sleep = inlinePanel.locator('[data-runtime-editor="current"] [data-runtime-setting="sleep_tool"]');
    assert.equal(await sleep.isChecked(), false);
    assert.equal(await page.evaluate(() => saves[1].backend_options), undefined);
    for (const enabled of [true, false]) {
      await sleep.locator('..').click();
      await page.waitForFunction(value => saves.at(-1)?.backend_options?.sleep_tool === value, enabled);
      await page.waitForFunction(() => document.querySelector('#inlineHost [data-runtime-panel-reset]').disabled);
      assert.equal(await sleep.isChecked(), enabled);
      assert.equal(await page.evaluate(() => saves.at(-1).model), 'm2');
    }
    // Backend is the catalog owner even before an account is selected.
    await page.evaluate(() => {
      inline.destroy();
      window.catalogReads = []; window.catalogResolvers = {}; window.catalogMode = 'normal';
      window.selectionCatalog = (provider, account = '') => ({models: [provider + '-model'], default_model: provider + '-model',
        account_id: account || (provider === 'codex' ? 'two' : provider + '_one'),
        account_selection: {enabled: true}, efforts_by_model: {}, service_tiers_by_model: {},
        runtime_capabilities: {settings: ['model']}});
      PortalResidentService.runtimeCatalog = options => {
        catalogReads.push(options);
        if (catalogMode === 'error') return Promise.reject(new Error('catalog unavailable'));
        if (catalogMode === 'deferred') return new Promise(resolve => {catalogResolvers[options.backend] = resolve;});
        const result = selectionCatalog(options.backend, options.accountId);
        if (options.backend === 'codex' && options.residentId === 'fixture' && !options.accountId)
          result.models.push('gpt-6.3-astra');
        return Promise.resolve(result);
      };
      window.toasts = []; PortalUI.toast = message => toasts.push(message);
      window.selectionConfig = (mode = 'fixed') => ({source: {provider: 'antigravity', account_id: 'antigravity_one'},
        runtime_settings: {model: 'gemini-fixture', account_selection: mode},
        runtime_catalog: {...selectionCatalog('antigravity'), models: ['gemini-fixture'], default_model: 'gemini-fixture'},
        providers: [...config().providers, {id: 'antigravity'}, {id: 'provider_api'}].map(row => ({...row, account_selection: {enabled: row.id !== 'provider_api'}})),
        accounts: {...config().accounts, antigravity: [{id: 'antigravity_one', context_options: config().accounts.claude[0].context_options}],
          provider_api: [{id: 'api_one'}, {id: 'api_two'}]}});
      const initial = selectionConfig();
      initial.providers.find(row => row.id === 'codex').recommended_route = 'two';
      openSettings(initial);
    });
    await page.selectOption('[data-session-backend]', 'codex');
    await page.waitForFunction(() => !document.querySelector('[data-target-editor-host]').hidden);
    assert.equal(await page.locator('[data-session-target]').inputValue(), JSON.stringify(['codex', 'two']));
    assert.equal(await page.locator('[data-runtime-editor="current"]').isVisible(), false);
    assert.doesNotMatch(await page.locator('[data-runtime-editor="target"] [data-runtime-setting="model"]').innerText(), /gemini/);
    assert.match(await page.locator('[data-runtime-editor="target"] [data-runtime-setting="model"]').innerText(), /codex-model/);
    assert.equal(await page.locator('[data-session-restart-submit]').isDisabled(), false, 'fixed mode can submit the preselected account');
    await page.selectOption('[data-session-policy]', 'auto');
    await page.waitForFunction(() => !document.querySelector('[data-session-restart-submit]').disabled);
    assert.equal(await page.locator('[data-session-target]').isVisible(), false, 'auto mode does not ask for an account');
    assert.deepEqual(await page.evaluate(() => catalogReads.at(-1)), {backend: 'codex', residentId: 'fixture'});
    await page.selectOption('[data-runtime-editor="target"] [data-runtime-setting="model"]', 'gpt-6.3-astra');
    assert.equal(await page.locator('[data-session-credits-consent]').isVisible(), false, 'automatic selection cannot grant credits to a preview');
    assert.equal(await page.locator('[data-runtime-editor="target"] [data-runtime-setting="account_selection"]').isVisible(), false, 'only one policy control');
    if (process.env.RUNTIME_SELECTION_SCREENSHOT) await surface.screenshot({path: process.env.RUNTIME_SELECTION_SCREENSHOT});
    await page.click('[data-session-restart-submit]');
    await page.waitForFunction(() => requests.length === 3);
    assert.deepEqual(await page.evaluate(() => ({provider: requests[2].target_provider, model: requests[2].model, policy: requests[2].account_selection,
      account: requests[2].target_account || null, resumesFailedInput: Object.hasOwn(requests[2], 'resume_failed_input')})),
      {provider: 'codex', model: 'gpt-6.3-astra', policy: 'auto', account: null, resumesFailedInput: false});
    // Changing only the policy is a settings save; it never replaces the live Session.
    await page.evaluate(() => openSettings(selectionConfig()));
    await page.selectOption('[data-session-policy]', 'auto');
    await page.click('[data-session-restart-submit]');
    await page.waitForFunction(() => saves.length === 5);
    assert.equal(await page.evaluate(() => saves[4].account_selection), 'auto');
    assert.equal(await sleep.locator('..').isVisible(), false);
    assert.equal(await page.evaluate(() => requests.length), 3);
    // Returning to fixed mode requires an explicit target and preserves the chosen model.
    await page.evaluate(() => openSettings(selectionConfig('auto')));
    await page.selectOption('[data-session-backend]', 'codex');
    await page.waitForFunction(() => !document.querySelector('[data-session-restart-submit]').disabled);
    await page.selectOption('[data-session-policy]', 'fixed');
    await page.waitForFunction(() => !document.querySelector('[data-target-editor-host]').hidden);
    assert.equal(await page.locator('[data-session-restart-submit]').isDisabled(), true);
    await page.selectOption('[data-session-target]', JSON.stringify(['codex', 'one']));
    await page.waitForFunction(() => !document.querySelector('[data-session-restart-submit]').disabled);
    await page.click('[data-session-restart-submit]');
    await page.waitForFunction(() => requests.length === 4);
    assert.equal(await page.evaluate(() => requests[3].account_selection), 'fixed');
    assert.equal(await page.evaluate(() => requests[3].target_account), 'one');
    // A delayed response from a previous provider must not overwrite the current catalog.
    await page.evaluate(() => {catalogMode = 'deferred'; openSettings(selectionConfig('auto'));});
    await page.selectOption('[data-session-backend]', 'codex');
    assert.equal(await page.locator('[data-runtime-editor="current"]').isVisible(), false);
    assert.equal(await page.locator('[data-runtime-editor="target"]').isVisible(), false);
    assert.equal(await page.locator('[data-session-restart-submit]').isDisabled(), true);
    await page.selectOption('[data-session-backend]', 'claude');
    await page.evaluate(() => catalogResolvers.claude(selectionCatalog('claude')));
    await page.waitForFunction(() => !document.querySelector('[data-target-editor-host]').hidden);
    await page.evaluate(() => catalogResolvers.codex(selectionCatalog('codex')));
    assert.match(await page.locator('[data-runtime-editor="target"] [data-runtime-setting="model"]').innerText(), /claude-model/);
    await page.selectOption('[data-session-backend]', 'antigravity');
    assert.equal(await page.locator('[data-runtime-editor="current"]').isVisible(), true);
    assert.equal(await page.locator('[data-runtime-editor="current"] [data-runtime-setting="model"]').inputValue(), 'gemini-fixture');
    // Failed catalogs expose a failure instead of an editable stale model.
    await page.evaluate(() => {catalogMode = 'error';});
    await page.selectOption('[data-session-backend]', 'codex');
    await page.waitForFunction(() => toasts.length === 1);
    assert.equal(await page.locator('[data-runtime-editor="current"]').isVisible(), false);
    assert.equal(await page.locator('[data-runtime-editor="target"]').isVisible(), false);
    assert.equal(await page.locator('[data-session-restart-submit]').isDisabled(), true);
    assert.match(await page.locator('[data-target-catalog-status]').innerText(), /catalog unavailable/);
    assert.equal(await page.locator('[data-session-policy]').isVisible(), true, 'quota/catalog failure must allow a manual choice');
    assert.equal(await page.locator('[data-session-policy]').isDisabled(), false);
    // API routes require a particular registered account and cannot inherit native auto selection.
    await page.selectOption('[data-session-backend]', 'provider_api');
    assert.equal(await page.locator('[data-session-target]').isVisible(), true);
    assert.equal(await page.locator('[data-session-policy]').inputValue(), 'fixed');
    assert.equal(await page.locator('[data-session-restart-submit]').isDisabled(), true);
    await page.locator('[data-session-restart-close]').click();
    // A configuration receipt stays readable without pretending a model handoff finished.
    await page.evaluate(() => {
      dialog.destroy();
      const runtime = PortalChatWorkspaceRuntimeSettings;
      window.dialog = runtime.createSessionRestartDialog();
      dialog.open(config({source: {provider: 'claude', account_id: 'claude_one'}, restart: {
        operation: 'restart', status: 'completed', configuration_only: true, context_result: 'pending_first_input',
        context_strategy: 'compact', source: {provider: 'codex', account_id: 'one'}, target: {provider: 'claude', account_id: 'claude_one'},
      }}), async () => {throw new Error('a receipt must not submit');});
    });
    for (const width of [390, 1200]) {
      await page.setViewportSize({width, height: 900});
      assert.match(await page.locator('.portalSessionRestartOverlay .portalSessionRestartProgress').innerText(), /账号配置已保存.*首条真实输入/s);
      const box = await surface.boundingBox();
      assert.ok(box.x >= 0 && box.x + box.width <= width, 'pending receipt fits the viewport');
      assert.equal(await surface.evaluate(node => node.scrollWidth <= node.clientWidth), true, 'pending text wraps without horizontal overflow');
      assert.equal(await page.locator('[data-session-restart-cancel]').isVisible(), false, 'waiting for input is not an in-flight migration');
    }
    await page.keyboard.press('Escape');
    // A resident already on the Luna-only subscription may explicitly switch for Astra.
    await page.evaluate(() => {
      catalogMode = 'normal';
      openSettings({runtime_settings: {model: 'luna', account_selection: 'auto'},
        runtime_catalog: {...selectionCatalog('codex', 'one'), account_kind: 'subscription_login',
          models: ['luna'], default_model: 'luna'}});
    });
    const boundModel = page.locator('[data-runtime-editor="current"] [data-runtime-setting="model"]');
    await page.waitForSelector('[data-runtime-editor="current"] option[value="gpt-6.3-astra"]', {state: 'attached'});
    assert.equal(await boundModel.inputValue(), 'luna');
    assert.equal(await page.locator('[data-session-restart-submit]').isDisabled(), true);
    await page.selectOption('[data-session-policy]', 'fixed');
    assert.doesNotMatch(await boundModel.innerText(), /astra/);
    await page.selectOption('[data-session-policy]', 'auto');
    await boundModel.selectOption('gpt-6.3-astra');
    assert.match(await page.locator('[data-session-restart-submit]').innerText(), /切换账号/);
    await page.click('[data-session-restart-submit]');
    await page.waitForFunction(() => requests.at(-1)?.model === 'gpt-6.3-astra');
    const handoff = await page.evaluate(() => requests.at(-1));
    assert.equal(handoff.account_selection, 'auto');
    assert.equal(handoff.target_provider, 'codex');
    assert.equal(handoff.target_account, undefined);
    assert.deepEqual(errors, []);
    console.log('PASS runtime panel: one page in a dialog and in place, 1200/840/390px, X/Escape/backdrop/cancel, save, handoff, credits and initialization');
  } finally {await browser.close();}
})().catch(error => {console.error(error); process.exitCode = 1;});
