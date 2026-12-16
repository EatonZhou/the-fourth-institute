'use strict';
const {fixtureScript} = require('../../support/native_fixture_modules.cjs');
const { staticPath: fixtureStaticPath } = require("../../support/frontend_fixture_paths.cjs");

// Real runtime dialog with isolated provider reads and mutation boundary.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {JSDOM} = require('jsdom');
const root = path.resolve(__dirname, '../../../management_portal/static');
const dom = new JSDOM('<body></body>', {url: 'https://fixture.invalid', pretendToBeVisual: true, runScripts: 'outside-only'});
const w = dom.window;
w.CSS = {escape: s => s};
w.matchMedia = () => ({matches: false, addEventListener() {}, removeEventListener() {}});
for (const name of ['portal_text', 'portal_state', 'portal_translations', 'portal_i18n', 'portal_ui_primitives', 'portal_overlay', 'portal_ui', 'portal_model_api_settings']) {
  w.eval(fixtureScript(fixtureStaticPath(name + '.js')));
}
const catalog = {models: ['m', 'm2'], default_model: 'm', efforts_by_model: {}, service_tiers_by_model: {}, runtime_capabilities: {settings: ['model', 'permission_preset'], permission_presets: ['restricted', 'full-access'],
  permission_labels: {restricted: 'Restricted', 'full-access': 'Full Access'}, default_permission_preset: 'full-access'}};
const changes = [], saves = [], errors = [];
let observe;
w.PortalResidentService = {runtimeAccounts: async () => ({accounts: []}), runtimeCatalog: async () => catalog,
  observeSessionRestart: (_id, fn) => {observe = fn; return () => {};}, refreshSessionRestart: async () => ({}),
  retrySessionRestart: async () => ({status: 'accepted', restart_id: 'same'})};
w.PortalUI.toast = message => errors.push(String(message));
const api = w.eval(fixtureScript(fixtureStaticPath('chat_workspace_runtime_settings.mjs')) + '\nfixtureModule.default');
const contextOptions = [
  {id: 'preserve', label: '完整上下文', enabled: true, description: '保留完整有效上下文和工具过程'},
];
const config = {resident_id: 'fixture', choose_runtime_settings: true, runtime_settings: {model: 'm'}, runtime_catalog: catalog,
  source: {provider: 'codex', account_id: 'two', has_session: true},
  providers: [{id: 'codex', label: 'Codex', recommended_route: 'three'}, {id: 'claude', label: 'Claude', recommended_route: null}],
  accounts: {codex: [{id: 'two', account_id: 'codex_two', label: 'two', context_options: contextOptions}, {id: 'three', account_id: 'codex_three', label: 'three', context_options: contextOptions}], claude: [{id: 'one', account_id: 'claude_one', label: 'one', context_options: contextOptions}]},
  onSave: async values => {saves.push(values); return {settings: values};}};
const flush = async () => {for (let i = 0; i < 8; i++) await new Promise(resolve => setTimeout(resolve, 0));};
const click = selector => w.document.querySelector(selector).click();
const select = (selector, value) => {
  // Accounts are listed per backend: choose the backend before the account.
  if (selector === '[data-session-target]' && value) {
    const backend = w.document.querySelector('[data-session-backend]'), provider = JSON.parse(value)[0];
    if (backend.value !== provider) {backend.value = provider; backend.dispatchEvent(new w.Event('change', {bubbles: true}));}
  }
  const el = w.document.querySelector(selector); el.value = value; el.dispatchEvent(new w.Event('change', {bubbles: true}));
};
const plain = value => JSON.parse(JSON.stringify(value));
(async () => {
  const dialog = api.createSessionRestartDialog();
  dialog.open(config, async values => {changes.push(plain(values)); return {status: 'accepted', restart_id: 'op1'};}, async () => ({settings: {model: 'm'}}));
  await flush();
  const submit = w.document.querySelector('[data-session-restart-submit]');
  assert.equal(submit.disabled, true, 'nothing changed: neither a switch nor a save');
  assert.equal(w.document.querySelector('[data-runtime-view]'), null, 'account and parameters share one page, without tabs');
  assert.equal(w.document.querySelector('[data-capability-add]'), null, 'capability configuration is not offered');
  assert.equal(w.document.querySelector('[data-session-restart="strategy"]'), null, 'restarting the same account is not offered');
  assert.equal(w.document.querySelector('[data-session-restart="resume-failed"]'), null, 'switch must not retry a different failed input');
  const permission = w.document.querySelector('[data-runtime-editor="current"] [data-runtime-setting="permission_preset"]');
  assert.deepEqual([...permission.options].map(option => [option.value, option.textContent]),
    [['restricted', 'Restricted'], ['full-access', 'Full Access (default)']], 'no empty default option; only the actual default is marked');
  assert.equal(permission.value, 'full-access', 'an unset preset selects the actual default');
  const accountSelection = w.document.querySelector('[data-runtime-editor="current"] [data-runtime-setting="account_selection"]');
  assert(accountSelection.closest('label').hidden, 'catalogs without account selection must hide the control');
  accountSelection.value = 'auto';
  select('[data-runtime-editor="current"] [data-runtime-setting="model"]', 'm2');
  assert.match(submit.textContent, /^(保存|Save)$/); assert.equal(submit.disabled, false);
  click('[data-session-restart-submit]'); await flush();
  assert.equal(saves.length, 1); assert.equal(saves[0].model, 'm2'); assert.equal(changes.length, 0);
  assert.equal(saves[0].account_selection, undefined, 'unsupported account selection never reaches the mutation');
  assert.equal(Object.hasOwn(saves[0], 'permission_preset'), false, 'the shown default is not a change');
  dialog.open({...config, runtime_settings: {model: 'm', permissions: ':workspace', sandbox: 'workspace-write'}},
    async values => {changes.push(plain(values));}); await flush();
  select('[data-runtime-editor="current"] [data-runtime-setting="permission_preset"]', 'restricted');
  click('[data-session-restart-submit]'); await flush();
  const changedPreset = saves.pop();
  assert.equal(changedPreset.permission_preset, 'restricted');
  for (const field of ['permissions', 'sandbox', 'approval_policy', 'approvals_reviewer', 'sandbox_explicit', 'profile']) assert.equal(Object.hasOwn(changedPreset, field), false, field);
  dialog.open(config, async values => {changes.push(plain(values)); return {status: 'accepted', restart_id: 'op1'};}); await flush();
  select('[data-session-backend]', 'claude'); await flush();
  const target = w.document.querySelector('[data-session-target]');
  assert.equal(target.value, '', 'no positive quota leaves even a sole account unselected');
  select('[data-session-target]', JSON.stringify(['claude', 'one'])); await flush();
  assert.equal(submit.disabled, false, 'an explicit exhausted account is selectable');
  select('[data-session-backend]', 'codex'); await flush();
  assert.equal(target.value, JSON.stringify(['codex', 'three']), 'changing back uses the recommendation');
  assert.doesNotMatch(submit.textContent, /^(保存|Save)$/, 'another account turns the action into a switch');
  click('[data-session-restart-submit]'); await flush();
  assert.equal(changes.length, 1);
  for (const key of ['operation', 'context_strategy', 'active_execution_policy', 'resume_failed_input']) {
    assert.equal(Object.hasOwn(changes[0], key), false, key);
  }
  assert.equal(changes[0].target_account, 'three'); assert.equal(changes[0].model, undefined, 'same-provider switch must not overwrite model with a default');
  observe({restart: {restart_id: 'op1', status: 'completed', operation: 'switch_account'}}); await flush();
  dialog.destroy();
  // Parameters edited together with a same-Provider switch are saved first, then the switch is requested.
  const together = api.createSessionRestartDialog();
  together.open(config, async values => {changes.push(plain(values)); return {status: 'completed'};}); await flush();
  select('[data-runtime-editor="current"] [data-runtime-setting="model"]', 'm2');
  select('[data-session-target]', JSON.stringify(['codex', 'three'])); await flush();
  click('[data-session-restart-submit]'); await flush();
  assert.equal(saves.length, 2); assert.equal(saves[1].model, 'm2');
  assert.equal(changes.length, 2); assert.equal(changes[1].target_account, 'three'); assert.equal(changes[1].model, undefined);
  together.destroy();
  // A different account on the same backend has its own live model list.
  const originalCatalog = w.PortalResidentService.runtimeCatalog;
  const reads = [], switches = [];
  w.PortalResidentService.runtimeCatalog = options => new Promise((resolve, reject) => {
    reads.push({options: plain(options), resolve, reject});
  });
  const scoped = api.createSessionRestartDialog();
  scoped.open({...config, accounts: {...config.accounts, codex: [...config.accounts.codex,
    {id: 'four', account_id: 'codex_four', context_options: contextOptions}]}},
    async values => {switches.push(plain(values)); return {status: 'completed'};});
  await flush();
  const choose = id => select('[data-session-target]', JSON.stringify(['codex', id]));
  const scopedSubmit = w.document.querySelector('[data-session-restart-submit]');
  const host = w.document.querySelector('[data-target-editor-host]');
  const modelList = () => [...host.querySelector('[data-runtime-setting="model"]').options].map(o => o.value);
  choose('three');
  assert.deepEqual(reads[0].options, {backend: 'codex', accountId: 'codex_three'});
  assert.equal(scopedSubmit.disabled, true);
  assert.equal(w.document.querySelector('[data-runtime-editor="current"]').hidden, true);
  choose('four');
  assert.equal(reads[1].options.accountId, 'codex_four');
  reads[1].resolve({...catalog, models: ['four-only'], default_model: 'four-only'}); await flush();
  reads[0].resolve(catalog); await flush();
  assert.deepEqual(modelList(), ['', 'four-only'], 'late reply cannot replace a newer account');
  choose('three');
  assert.equal(host.hidden, true);
  reads[2].reject(new Error('catalog unavailable')); await flush();
  assert.match(errors.pop(), /catalog unavailable/);
  assert.equal(scopedSubmit.disabled, true);
  assert.equal(host.hidden, true);
  choose('two');
  assert.equal(w.document.querySelector('[data-runtime-editor="current"]').hidden, false);
  choose('three');
  reads[3].resolve({...catalog, models: ['three-default', 'three-only'], default_model: 'three-default',
    efforts_by_model: {'three-only': ['high']}, runtime_capabilities: {settings: ['model', 'reasoning_effort']}}); await flush();
  assert.deepEqual(modelList(), ['', 'three-default', 'three-only']);
  assert.match(host.querySelector('[data-runtime-setting="model"]').selectedOptions[0].textContent, /three-default/);
  select('[data-target-editor-host] [data-runtime-setting="model"]', 'three-only');
  select('[data-target-editor-host] [data-runtime-setting="reasoning_effort"]', 'high');
  scopedSubmit.click(); await flush();
  assert.equal(saves.length, 2, 'destination settings never reach the source account');
  assert.equal(switches.length, 1);
  assert.equal(switches[0].target_account, 'three');
  assert.equal(switches[0].model, 'three-only');
  assert.equal(switches[0].reasoning_effort, 'high');
  scoped.destroy();
  w.PortalResidentService.runtimeCatalog = originalCatalog;
  const cancellations = [];
  const pending = api.createSessionRestartDialog();
  pending.open({...config, source: {...config.source, account_id: 'codex_two'}}, async values => {changes.push(plain(values)); return {status: 'accepted', restart_id: 'cancel-me'};}, null,
    async values => {cancellations.push(plain(values)); return {status: 'cancelling', restart_id: values.restart_id};}); await flush();
  assert.equal(w.document.querySelector('[data-session-restart-submit]').disabled, true, 'canonical account and display alias are the same account');
  select('[data-session-target]', JSON.stringify(['codex', 'three'])); await flush();
  click('[data-session-restart-submit]'); click('[data-session-restart-submit]'); await flush();
  assert.equal(changes.length, 3, 'double submit admits only one request');
  click('[data-session-restart-cancel]'); await flush();
  assert.deepEqual(cancellations, [{restart_id: 'cancel-me'}]);
  observe({restart: {status: 'cancelled', restart_id: 'cancel-me'}}); await flush(); pending.destroy();
  const retry = api.createSessionRestartDialog();
  retry.open({...config, restart: {status: 'confirming', operation: 'switch_account'}}, async () => {throw new Error('must use the existing pending request');}); await flush();
  click('[data-session-restart-submit]'); await flush();
  assert.equal(w.document.querySelector('[data-session-restart-submit]').disabled, true, 'retry follows the existing receipt and returns to tracking');
  retry.destroy();
  assert.deepEqual(errors, []);
  const cross = api.createSessionRestartDialog();
  cross.open(config, async values => {changes.push(plain(values)); return {status: 'completed'};}); await flush();
  select('[data-session-target]', JSON.stringify(['claude', 'one'])); await flush();
  assert.equal(w.document.querySelector('[data-switch-context]'), null, 'handoff does not require choosing an implementation strategy');
  assert.equal(w.document.querySelector('[data-memory-method]').value, 'preserve');
  assert.equal(changes.length, 3, 'selecting an account does not submit');
  const defaultModel = w.document.querySelector('[data-target-editor-host] [data-runtime-setting="model"]');
  assert.equal(defaultModel.selectedOptions[0].textContent, 'm (default)');
  assert.equal(defaultModel.value, '', 'the default option uses an inheritance value in the editor');
  assert.equal(w.document.querySelector('[data-runtime-section="parameters"] .portalRuntimeSettingsEditor').hidden, true,
    'a cross-Provider switch shows the target parameters, not the current ones');
  assert.equal(w.document.querySelector('[data-session-restart-submit]').textContent, w.PortalI18n.t('切换账号'));
  click('[data-session-restart-submit]'); await flush();
  assert.equal(changes.length, 4, 'the displayed catalog default is a valid choice for a cross-provider switch');
  assert.equal(changes[3].model, 'm'); assert.equal(changes[3].target_provider, 'claude');
  assert.equal(Object.hasOwn(changes[3], 'active_execution_policy'), false);
  cross.destroy();
  const handoff = api.createSessionRestartDialog();
  handoff.open(config, async values => {changes.push(plain(values)); return {status: 'accepted', restart_id: 'compact'};}); await flush();
  select('[data-session-target]', JSON.stringify(['claude', 'one'])); await flush();
  select('[data-session-target]', JSON.stringify(['codex', 'three'])); await flush();
  assert.equal(w.document.querySelector('[data-session-restart-submit]').textContent, w.PortalI18n.t('切换账号'));
  select('[data-session-target]', JSON.stringify(['claude', 'one'])); await flush();
  select('[data-target-editor-host] [data-runtime-setting="model"]', 'm2');
  click('[data-session-restart-submit]'); await flush();
  assert.equal(changes.at(-1).model, 'm2', 'an explicit target model still overrides the catalog default');
  observe({restart: {status: 'accepted', restart_id: 'compact', operation: 'restart', context_strategy: 'compact', target: {provider: 'claude', account_id: 'claude_one'}}}); await flush();
  assert.equal(w.document.querySelector('[data-runtime-section="account"]').hidden, false);
  assert.equal(w.document.querySelector('[data-session-target]').disabled, true);
  handoff.destroy();
  const beforeCancel = changes.length;
  const cancelChoice = api.createSessionRestartDialog();
  cancelChoice.open(config, async values => {changes.push(values);}); await flush();
  select('[data-session-target]', JSON.stringify(['claude', 'one'])); await flush();
  click('[data-session-restart-close]'); await flush();
  assert.equal(changes.length, beforeCancel, 'closing the dialog never changes the session');
  cancelChoice.destroy();
  for (const available of [[], [{id: 'fresh', enabled: true}], [{id: 'visible', enabled: true}, {id: 'fresh', enabled: true}]]) {
    const unsupported = api.createSessionRestartDialog();
    unsupported.open({...config, accounts: {...config.accounts, claude: [{id: 'one', context_options: available}]}}, async values => {changes.push(values);}); await flush();
    select('[data-session-target]', JSON.stringify(['claude', 'one'])); await flush();
    assert.equal(w.document.querySelector('[data-session-restart-submit]').disabled, true, 'never automatically fall back to visible-only or blank context');
    click('[data-session-restart-submit]'); await flush();
    assert.equal(changes.length, beforeCancel);
    unsupported.destroy();
  }
  assert.deepEqual(errors, []);
  console.log('PASS full Fork context handoff, no blank fallback, cancellation, progress and settings drafts');
  const defaults = api.createSessionRestartDialog();
  defaults.open(config, async () => {throw new Error('parameter edits must not switch the session');}); await flush();
  select('[data-runtime-editor="current"] [data-runtime-setting="model"]', '');
  const beforeDefaultSave = saves.length;
  click('[data-session-restart-submit]'); await flush();
  assert.equal(saves.length, beforeDefaultSave + 1);
  assert.equal(saves.at(-1).model, '', 'ordinary parameter edits must retain follow-default semantics');
  defaults.destroy();
  assert.deepEqual(errors, []);
  const beforeInvalidDefault = changes.length;
  for (const invalidDefault of ['', 'unavailable-model']) {
    catalog.default_model = invalidDefault;
    const invalid = api.createSessionRestartDialog();
    try {
      invalid.open(config, async values => {changes.push(values);}); await flush();
      select('[data-session-target]', JSON.stringify(['claude', 'one'])); await flush();
      click('[data-session-restart-submit]'); await flush();
      assert.equal(changes.length, beforeInvalidDefault, 'an absent or unavailable default must not start a switch');
      assert.match(errors.pop(), /默认模型未出现在此账号的 Provider 能力列表/);
    } finally {
      invalid.destroy();
      catalog.default_model = 'm';
    }
  }
  assert.deepEqual(errors, []);
  console.log('PASS target default resolution, explicit model override, default inheritance and invalid catalog rejection');
  const paid = api.createSessionRestartDialog();
  const paidRequests = [];
  paid.open({...config, credits_confirmation: {allowed: true, scope: 'target_session'}},
    async values => {paidRequests.push(plain(values)); return {status: 'completed'};}); await flush();
  const consent = () => w.document.querySelector('[data-session-credits-consent]');
  assert.equal(consent().checked, false);
  select('[data-session-target]', JSON.stringify(['codex', 'three'])); await flush();
  consent().checked = true; consent().dispatchEvent(new w.Event('change'));
  select('[data-session-target]', JSON.stringify(['codex', 'two'])); await flush();
  assert.equal(consent().checked, false, 'changing target cannot carry a credit confirmation');
  select('[data-session-target]', JSON.stringify(['codex', 'three'])); await flush();
  assert.equal(w.document.querySelector('[data-session-credits-confirmation]').hidden, true);
  consent().checked = true;
  click('[data-session-restart-submit]'); await flush();
  assert.equal(Object.hasOwn(paidRequests[0], 'credits_consent'), false, 'account switching cannot authorize spending');
  assert.ok(paidRequests[0].idempotency_key);
  paid.open({...config, credits_confirmation: {allowed: true}},
    async values => {paidRequests.push(plain(values)); return {status: 'completed'};}); await flush();
  assert.equal(consent().checked, false, 'a later Session needs a new human choice');
  assert.equal(w.document.querySelector('[data-session-credits-confirmation]').hidden, true, 'staying on the account asks for no credits');
  paid.destroy();
  const noConsent = api.createSessionRestartDialog();
  noConsent.open({...config, credits_confirmation: {allowed: false}}, async () => ({})); await flush();
  assert.equal(w.document.querySelector('[data-session-credits-confirmation]').hidden, true);
  noConsent.destroy();
  const selectable = api.createSessionRestartDialog();
  const selectedSettings = [];
  const selectionCatalog = {...catalog, account_selection: {enabled: true}};
  selectable.open({...config, runtime_catalog: selectionCatalog,
    onSave: async values => {selectedSettings.push(plain(values)); return {settings: values};}}, async () => ({}));
  await flush();
  const supportedSelection = w.document.querySelector('[data-session-policy]');
  assert.equal(supportedSelection.closest('label').hidden, false, 'explicitly supported account selection is available');
  select('[data-session-policy]', 'auto');
  click('[data-session-restart-submit]'); await flush();
  assert.equal(selectedSettings[0].account_selection, 'auto');
  selectable.destroy();
  const fixedSelection = api.createSessionRestartDialog();
  fixedSelection.open({...config, runtime_catalog: selectionCatalog,
    runtime_settings: {...config.runtime_settings, account_selection: 'auto'},
    onSave: async values => {selectedSettings.push(plain(values)); return {settings: values};}}, async () => ({}));
  await flush();
  const restoredSelection = w.document.querySelector('[data-session-policy]');
  assert.equal(restoredSelection.value, 'auto', 'saved automatic policy is shown when settings reopen');
  select('[data-session-policy]', 'fixed');
  click('[data-session-restart-submit]'); await flush();
  assert.equal(selectedSettings[1].account_selection, 'fixed', 'switching back to fixed sends explicit policy');
  fixedSelection.destroy();
  assert.deepEqual(errors, []);
  console.log('PASS account switching sends only configuration; credits consent is not carried over');
})().catch(error => {console.error(error); process.exitCode = 1;}).finally(async () => {await flush(); dom.window.close();});
