const assert = require('node:assert/strict');
const fs = require('node:fs');
const {createHarness} = require('./workbench_visibility_state.cjs');
const flush = async () => { for (let i = 0; i < 5; i++) await new Promise(resolve => setImmediate(resolve)); };

(async () => {
  const h = createHarness(), w = h.window, d = w.document;
  let panel;
  try {
    if (!w.PortalOverlay) w.eval(fs.readFileSync('management_portal/static/portal_overlay.js', 'utf8'));
    // jsdom does not implement the native dialog lifecycle.
    w.HTMLDialogElement.prototype.showModal = function () { this.open = true; };
    w.HTMLDialogElement.prototype.close = function () { this.open = false; };
    const calls = [];
    let accounts = [{aibackend: {manage: true}, account_id: 'my-ai', provider: 'provider_api', kind: 'api_profile', enabled: true,
      registration_version: 1, config: {api_id: 'my-api'}, registration: {version: 1, enabled: true, config: {api_id: 'my-api'}}}];
    let apis = [{aibackend: {manage: true}, api_id: 'my-api', provider: 'deepseek', default_model: 'test-model', enabled: true}];
    let rejection = null, finishDelete, residents = [], migrationError = false, otherSessions = 0;
    const plan = () => ({resident_ids: residents, resident_count: residents.length, unmanaged_count: 0,
      execution_count: 0, other_sessions: otherSessions, version: 1});
    w.PortalInstructionClient = {execute: async (name, args) => {
      calls.push({name, args});
      if (name === 'GetProviderAccountDeletionPlan') return {plan: plan()};
      if (name === 'RestartSession') {
        assert.equal(args.auto_recover_account, true);
        assert.equal(args.retiring_account_id, 'my-ai');
        if (migrationError) throw Error('没有可用账号');
        return {restart_id: 'new', status: 'completed'};
      }
      if (name === 'ListProviders') return {providers: [{provider: 'provider_api', kinds: ['api_profile']}]};
      if (name === 'ListProviderAccounts') return {accounts};
      if (name === 'ListModelApis') return {apis};
      if (name === 'SetBackendUseScope') return {resource_id: args.resource_id, use_scope: args.use_scope, version: 2};
      if (name === 'DeleteProviderAccount' || name === 'DeleteModelApi') {
        if (rejection) throw Object.assign(new Error('conflict'), {code: 'instruction.conflict', details: rejection});
        await new Promise(resolve => { finishDelete = resolve; });
        if (name === 'DeleteProviderAccount') accounts = [];
        else apis = [];
        return {};
      }
      throw Error(name);
    }};
    w.eval(fs.readFileSync('management_portal/static/portal_management_backend.js', 'utf8')
      .replaceAll('export ', '') + '\nwindow.mountBackend = mount;');
    panel = await w.mountBackend(h.root, {me: {access: {user_category: 'portal_admin', allows: {RegisterProviderAccount: true, CreateModelApi: true, CheckModelApi: true, BrowseProviderAccountDirectories: true}}}});
    const section = key => d.querySelector(`[data-backend-section="${key}"]`);
    const deleteButton = key => [...section(key).querySelectorAll('button')].find(b => b.textContent === '删除');
    const choose = async accept => {
      d.querySelector(`[data-portal-confirm-${accept ? 'accept' : 'cancel'}]`).click(); await flush();
    };
    deleteButton('accounts').click(); await flush();
    assert.equal(d.querySelector('[data-portal-confirmation]').hidden, false);
    await choose(false);
    assert(!calls.some(c => c.name === 'DeleteProviderAccount'), 'cancelling never deletes');
    assert(!/已保存|已删除/.test(d.querySelector('[data-backend-notice]').textContent), 'cancel must not claim success');
    assert(!deleteButton('accounts').disabled);

    rejection = {reason: 'account.busy', session_count: 2, execution_count: 1};
    deleteButton('accounts').click(); await flush(); await choose(true);
    let alert = d.querySelector('dialog[open] [role=status]');
    assert.match(alert.textContent, /2/); assert.match(alert.textContent, /1/);
    assert.equal(accounts.length, 1);
    d.querySelector('dialog[open] header button').click();
    assert(!section('roles'));
    assert(!calls.some(c => c.name === 'ListBackendRoles'));

    assert(!calls.some(c => /RestartSession|CancelInput|UpdateBackendRole/.test(c.name)), 'no implicit migration or cascading');

    rejection = {reason: 'account.api_in_use', account_ids: ['my-ai']};
    deleteButton('apis').click(); await flush(); await choose(true);
    alert = section('apis').querySelector('[role=alert]:not([hidden])');
    assert.match(alert.textContent, /my-ai/);
    assert.equal(apis.length, 1);
    assert([...section('apis').querySelectorAll('button')].some(b => b.textContent === '查看已接入的 AI'));

    rejection = null;
    residents = ['resident_000000000001'];
    deleteButton('accounts').click(); await flush();
    assert.match(d.querySelector('[data-portal-confirmation]').textContent, /自动迁移并删除/);
    await choose(false);
    assert(!calls.some(c => c.name === 'RestartSession'));
    const before = calls.filter(c => c.name === 'DeleteProviderAccount').length;
    migrationError = true;
    deleteButton('accounts').click(); await flush(); await choose(true);
    assert.match(d.querySelector('dialog[open] [role=status]').textContent, /没有可用账号/);
    assert.equal(calls.filter(c => c.name === 'DeleteProviderAccount').length, before);
    d.querySelector('dialog[open] header button').click();
    migrationError = false;
    otherSessions = 1;
    deleteButton('accounts').click(); await flush();
    assert.match(d.querySelector('[data-portal-confirmation]').textContent, /迁移可管理的 Resident/);
    await choose(true);
    assert.match(d.querySelector('dialog[open] [role=status]').textContent, /已迁移 1 个 Resident。账号已保留/);
    assert.equal(calls.filter(c => c.name === 'DeleteProviderAccount').length, before);
    d.querySelector('dialog[open] header button').click();
    otherSessions = 0;
    deleteButton('accounts').click(); await flush(); await choose(true);
    const pending = calls.filter(c => c.name === 'DeleteProviderAccount').length;
    deleteButton('accounts').click(); await flush();
    assert.equal(calls.filter(c => c.name === 'DeleteProviderAccount').length, pending, 'pending delete cannot be duplicated');
    finishDelete(); await flush();
    assert.equal(section('accounts').querySelector('[data-backend-account]'), null);
    assert.match(d.querySelector('[data-backend-notice]').textContent, /已删除/);
    assert.equal(apis.length, 1, 'removing an account does not remove its API');
    deleteButton('apis').click(); await flush(); await choose(true);
    finishDelete(); await flush();
    assert.equal(apis.length, 0);
    panel.destroy();
    accounts = [{account_id: 'service', provider: 'kimi', kind: 'service', enabled: true},
      {account_id: 'registered-service', provider: 'kimi', kind: 'service', enabled: true, registration_version: 1},
      {account_id: 'ordinary', provider: 'provider_api', kind: 'api_profile', enabled: true, registration_version: 1}];
    apis = [{api_id: 'my-api'}];
    // Each row says whether the reader manages its AI backend; using one grants no deletion.
    const used = {aibackend_id: 'aibackend_0123456789ab', use: true, manage: false};
    accounts = accounts.map(account => ({...account, aibackend: used})); apis = apis.map(api => ({...api, aibackend: used}));
    panel = await w.mountBackend(h.root, {me: {access: {allows: {RegisterProviderAccount: true}}}});
    assert([...section('accounts').querySelectorAll('.backendDelete button')].filter(b => !b.hidden).every(b => b.disabled));
    assert(deleteButton('apis').disabled, 'using a backend does not grant deleting it');
    const scopeButtons = () => [...h.root.querySelectorAll('button')].filter(b => b.textContent === '使用范围');
    assert.equal(scopeButtons().length, 0, 'the use scope is for those who manage the backend');
    assert(!/所有人可用|仅管理者可用/.test(h.root.textContent), 'users of a backend are not shown its use scope');
    assert.match(deleteButton('apis').title, /权限/);
    panel.destroy();
    const managed = {...used, manage: true, use_scope: ['*']};
    accounts = accounts.map(account => ({...account, aibackend: managed})); apis = apis.map(api => ({...api, aibackend: managed}));
    panel = await w.mountBackend(h.root, {me: {access: {allows: {}}}});
    assert(deleteButton('accounts').disabled, 'service identity stays read-only');
    assert.match(deleteButton('accounts').title, /Provider/);
    assert(!section('accounts').querySelector('[data-backend-account="registered-service"] .backendDelete button').disabled,
      'registered service accounts use the same server-side reference checks as other accounts');
    assert(!section('accounts').querySelector('[data-backend-account="ordinary"] .backendDelete button').disabled);
    assert(!deleteButton('apis').disabled, 'managing the backend is sufficient');
    assert(scopeButtons().length > 0 && /所有人可用/.test(h.root.textContent), 'managers see and can change the use scope');
    scopeButtons()[0].click(); await flush();
    const scopeForm = d.querySelector('dialog form') || d.querySelector('form');
    scopeForm.elements.namedItem('use_scope_mode').value = 'managers';
    scopeForm.dispatchEvent(new w.Event('submit', {cancelable: true})); await flush();
    const scoped = calls.filter(c => c.name === 'SetBackendUseScope').pop();
    assert.equal(JSON.stringify(scoped.args), JSON.stringify({resource_id: 'aibackend_0123456789ab', use_scope: []}));
    console.log('PASS backend deletion confirmation, refusal, recovery, retry and non-cascading success');
  } finally {
    panel?.destroy(); await h.cleanup();
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
