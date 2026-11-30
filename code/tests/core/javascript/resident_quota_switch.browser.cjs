'use strict';
const { staticPath: fixtureStaticPath } = require("../../support/frontend_fixture_paths.cjs");

// Real Settings, shared runtime controller and existing switch card; no live accounts.
const assert = require('node:assert/strict'), fs = require('node:fs'), path = require('node:path');
const {chromium} = require("../../../management_portal/features/test_framework/tau_runtime/node_modules/playwright");
const {PORTAL_COMPONENTS_STYLES} = require('./portal_components_styles.cjs');
const root = path.resolve(__dirname, '../../../management_portal/static');
(async () => {
  const browser = await chromium.launch({headless: true, ...(process.env.PORTAL_CHROMIUM_EXECUTABLE ? {executablePath: process.env.PORTAL_CHROMIUM_EXECUTABLE} : {})});
  try {
    const page = await browser.newPage({viewport: {width: 1000, height: 800}}), errors = [];
    page.setDefaultTimeout(10000);
    page.on('pageerror', error => errors.push(error.message));
    await page.route('**/*', route => {
      const url = new URL(route.request().url());
      if (url.hostname !== 'quota.fixture.invalid') return route.abort();
      if (url.pathname.startsWith('/static/')) return route.fulfill({body: fs.readFileSync(fixtureStaticPath(url.pathname.slice(8))), contentType: url.pathname.endsWith('.css') ? 'text/css' : 'text/javascript'});
      return route.fulfill({contentType: 'text/html', body: '<!doctype html><html lang="zh-CN"><meta charset="utf-8"><body><span id="nodeMenuSessionId"></span><button id="nodeMenuCopySession"></button><div id="nodeMenuReporting"></div><div id="nodeMenuRuntime"></div><section id="chat"><div class="chatHeadText"><span id="status"></span></div><button id="refresh">Session</button><div id="composer"><button data-workspace-runtime-settings-open><span class="composerRuntimeLabel"></span></button></div></section></body></html>'});
    });
    await page.goto('http://quota.fixture.invalid');
    for (const file of [...PORTAL_COMPONENTS_STYLES, 'portal_design_system', 'portal_themes', 'portal_resident_menu']) await page.addStyleTag({url: '/static/' + file + '.css'});
    for (const file of ['portal_text', 'portal_state', 'portal_translations', 'portal_i18n', 'portal_ui_primitives', 'portal_overlay', 'portal_ui', 'portal_model_api_settings', 'chat_workspace_runtime_settings', 'portal_resident_runtime_controller', 'portal_resident_menu_runtime', 'chat_workspace_runtime_controls', 'chat_workspace_resident_workspace']) await page.addScriptTag({url: '/static/' + file + '.js'});
    await page.evaluate(() => {
      PortalI18n.apply('zh-CN');
      const catalog = {models: ['m', 'm2'], default_model: 'm', efforts_by_model: {}, service_tiers_by_model: {}, runtime_capabilities: {settings: ['model']}};
      const contextOptions = [{id: 'preserve', enabled: true, description: '摘要重组'}];
      window.PortalInstructionClient = {execute: async () => ({accounts: [
        {provider: "claude", migration_type: {id: "claude:subscription_login", label: "Claude"}},
        {provider: "codex", migration_type: {id: "codex:subscription_login", label: "Codex"}}
      ]})};
      let settings = {model: 'm'}, revision = 'r0';
      let reporting = {initiative: 'off', quality: 'medium'}, reportingRevision = 'report-0';
      window.failRuntime = false;
      window.reportingWrites = [];
      window.saves = []; window.switches = []; window.toasts = []; window.canEdit = true; window.canSwitch = true; window.optionTargets = []; window.currentResident = "fixture";
      PortalUI.toast = message => toasts.push(message);
      const detail = () => ({resident: {backend: 'codex'}, family_facade: {}, execution_account: {account_id: 'one'}, chat_workspace: {actions: {runtime_settings: {}}}, allows: {UpdateResidentSettings: canEdit, UpdateResidentReporting: true, RestartSession: canSwitch}});
      window.PortalResidentProjection = {load: async () => detail(), invalidate() {}, subscribe: () => () => {}};
      const read = id => ({settings: {...settings}, reporting, reporting_revision: reportingRevision,
        runtime_settings_access: 'available',
        runtime_settings_resident_id: id, runtime_settings_revision: revision, quota_switch: {auto_switch_on_quota: settings.auto_switch_on_quota ?? false}});
      window.PortalResidentService = {
        projection: async () => detail(), runtimeSettings: async id => read(id), runtimeCatalog: async () => catalog,
        runtimeAccounts: async () => ({accounts: []}), observeSessionRestart: () => () => {},
        updateReporting: async (id, changes, _key, expected) => {
          if (expected !== reportingRevision) throw Error('stale reporting revision');
          reportingWrites.push({id, changes, expected});
          reporting = {...changes}; reportingRevision += '1';
        },
        updateRuntimeSettings: async (id, changes, key, expected) => {
          if (failRuntime) throw Object.assign(Error('runtime fixture conflict'), {code: 'instruction.conflict', status: 409});
          if (!canEdit) throw new Error('无权限');
          if (expected !== revision) throw new Error('stale revision');
          saves.push({id, changes, key, expected}); settings = {...settings, ...changes}; revision += '1'; return read(id);
        },
        sessionRestartOptions: async id => { optionTargets.push(id); if (window.holdOptions) await new Promise(resolve => window.releaseOptions = resolve); return ({resident_id: id, source: {provider: 'codex', account_id: 'one', has_session: true},
          providers: [{id: 'codex', label: 'Codex'}, {id: 'claude', label: 'Claude'}],
          accounts: {codex: [{id: 'one', label: 'Current', context_options: contextOptions}, {id: 'outside-default', label: 'Outside default ordering', context_options: contextOptions}], claude: [{id: 'claude-one', label: 'Claude One', context_options: contextOptions}]}}); },
        restartSession: async value => {switches.push(value); return {status: 'completed', restart_id: 'op1'};},
      };
      const api = PortalChatWorkspaceRuntimeSettings.createRuntimeSettings({escapeHtml: PortalUIPrimitives.escapeHtml});
      window.PortalChatWorkspace = api;
      const context = window.menuContext = {residentId: 'fixture', node: {backend: 'codex'}};
      const menu = PortalResidentMenuRuntime.createRuntime({changed: async () => {},$id: id => document.getElementById(id), esc: PortalUIPrimitives.escapeHtml, menuState: {nodeMenuContext: context}, nodeMenuNotice: text => toasts.push(text), renderFamilySettings() {}});
      window.reloadMenu = () => menu.loadNodeMenuRuntime();
      window.loadReporting = () => menu.loadNodeMenuReporting(context);
      window.state = {contract: {actions: {session_restart: {instruction: 'RestartSession'}}, composer: {}}};
      window.controls = PortalChatWorkspaceRuntimeControls.createRuntimeControls({contractResidentId: () => currentResident, createSessionRestartProgress: api.createSessionRestartProgress,
        currentController: () => null, els: {composer: document.getElementById('composer'), status: document.getElementById('status'), refresh: document.getElementById('refresh')},
        options: {}, residentRuntimeStatusText: api.residentRuntimeStatusText, sessionRestartActive: api.sessionRestartActive, state});
      window.quota = value => {state.contract.composer.quota_switch = value; controls.followContractResident();};
      // Use the Resident workspace facade used by the real send acknowledgement.
      const workspaceTypes = PortalChatWorkspaceResidentWorkspace.createResidentWorkspace({
        createWorkspace: () => controls, escapeHtml: PortalUIPrimitives.escapeHtml,
        messageIdentity: item => item.message_id, messageRole: item => item.role, messageTitle: () => '',
        normalizeRefs: value => value || {}, normalizeResidentTarget: value => value,
        residentProtocolMessageToWorkspace: value => value, residentSessionScope: () => 'fixture',
        workspaceInstanceId: () => 'fixture',
      });
      window.residentWorkspace = new workspaceTypes.ResidentChatWorkspace({target: {resident_id: 'fixture'}});
      residentWorkspace.controller = controls;
      controls.bindRuntimeButton();
      return reloadMenu();
    });
    assert.equal(await page.locator('#nodeMenuRuntime .portalRuntimePanel.is-inline [data-session-target]').count(), 1,
      'the Menu shows the runtime panel in place, with the account and the parameters');
    const toggle = page.locator('[data-menu-quota-switch]');
    assert.equal(await toggle.getAttribute('aria-checked'), 'false', 'unset preserves effective old policy');
    await toggle.click();
    await page.waitForFunction(() => saves.length === 1 && document.querySelector('[data-menu-quota-switch]').getAttribute('aria-checked') === 'true');
    assert.deepEqual(await page.evaluate(() => saves[0].changes), {auto_switch_on_quota: true});
    await page.evaluate(() => reloadMenu());
    assert.equal(await toggle.getAttribute('aria-checked'), 'true', 'readback retains setting');
    await toggle.click();
    await page.waitForFunction(() => saves.length === 2 && !document.querySelector('[data-menu-quota-switch]').disabled);
    assert.deepEqual(await page.evaluate(() => saves[1].changes), {auto_switch_on_quota: false});
    const emergency = page.locator('[data-menu-emergency-switch]');
    assert.equal(await emergency.getAttribute('aria-checked'), 'false');
    await emergency.click();
    const order = page.locator('#nodeMenuRuntime select[aria-label="应急替换目标"]');
    await order.selectOption('claude:subscription_login');
    await page.locator('#nodeMenuRuntime').getByRole('button', {name:'添加', exact:true}).click();
    await page.waitForFunction(() => saves.at(-1)?.changes.emergency_switch_order?.[0] === 'claude:subscription_login');
    await page.locator('#nodeMenuRuntime').getByRole('button', {name:'移除', exact:true}).click();
    await page.waitForFunction(() => saves.at(-1)?.changes.emergency_switch_order?.length === 0);
    await emergency.click();
    await order.waitFor({state:'detached'});
    const runtimeModel = page.locator('#nodeMenuRuntime [data-runtime-setting="model"]:visible');
    await page.evaluate(() => { failRuntime = true; });
    await runtimeModel.selectOption('m2');
    await page.locator('#nodeMenuRuntime .residentMenuSaveStatus', {hasText: 'runtime fixture conflict'}).waitFor();
    assert.equal(await runtimeModel.inputValue(), 'm2', 'the failed runtime draft remains editable');
    await page.evaluate(() => loadReporting());
    await page.locator('#nodeMenuReporting [name=quality][value=high]').check();
    await page.waitForFunction(() => document.querySelector('[data-reporting-status]').textContent.includes('已保存'));
    assert.match(await page.locator('[data-reporting-status]').textContent(), /汇报设置已保存/);
    assert.deepEqual(await page.evaluate(() => reportingWrites), [
      {id: 'fixture', changes: {initiative: 'off', quality: 'high'}, expected: 'report-0'},
    ]);
    assert.equal(await page.evaluate(() => saves.length), 6);
    await page.evaluate(() => { failRuntime = false; return reloadMenu(); });

    await page.evaluate(() => quota({state: 'disabled', reason: 'auto_switch_disabled', message: '额度不足，请手动选择'}));
    assert.equal(await page.locator('.portalSessionRestartOverlay').count(), 0, 'viewing existing history does not pop a card');
    await page.evaluate(() => residentWorkspace.quotaSubmitted('message1'));
    await page.locator('.portalSessionRestartOverlay [data-session-target]').waitFor({state: 'visible'});
    assert.equal(await page.locator('.portalSessionRestartOverlay [data-session-target] option:not([value=""])').count(), 2, 'manual picker includes every account of the backend, even outside priority');
    assert.equal(await page.locator('.portalSessionRestartOverlay [data-session-backend] option').count(), 2, 'every backend with accounts is offered');
    await page.locator('.portalSessionRestartOverlay [data-session-restart-close]').last().click();
    await page.evaluate(() => quota({state: 'disabled', reason: 'auto_switch_disabled'}));
    assert.equal(await page.locator('.portalSessionRestartOverlay:visible').count(), 0, 'same receipt cannot repeatedly reopen dismissed card');
    assert.equal(await page.evaluate(() => switches.length), 0, 'cancel never switches or resends');
    await page.evaluate(() => {quota({state: 'switching', reason: 'quota_used_up'}); residentWorkspace.quotaSubmitted('message2'); quota({state: 'unavailable', reason: 'quota_unknown'});});
    assert.equal(await page.locator('.portalSessionRestartOverlay:visible').count(), 0, 'unknown or switching never asks for manual choice');
    const exhausted = '当前没有默认可切换的ai后端, 请手动选择';
    await page.evaluate(message => quota({state: 'manual_required', reason: 'default_backends_unavailable', message}), exhausted);
    assert.equal(await page.locator('.portalChatQuotaNotice span').innerText(), exhausted);
    assert.equal(await page.evaluate(() => toasts.at(-1)), exhausted);
    await page.locator('.portalChatQuotaNotice button').click();
    await page.locator('.portalSessionRestartOverlay [data-session-target]').selectOption(JSON.stringify(['codex', 'outside-default']));
    await page.waitForFunction(() => !document.querySelector('.portalSessionRestartOverlay [data-session-restart-submit]').disabled);
    if (process.env.PORTAL_UI_EVIDENCE) await page.screenshot({path: process.env.PORTAL_UI_EVIDENCE, fullPage: true});
    await page.locator('.portalSessionRestartOverlay [data-session-restart-submit]').click();
    await page.waitForFunction(() => switches.length === 1);
    const payload = await page.evaluate(() => switches[0]);
    assert.equal(payload.target_account, 'outside-default');
    for (const key of ['operation', 'context_strategy', 'active_execution_policy', 'resume_failed_input']) {
      assert.equal(Object.hasOwn(payload, key), false, key);
    }
    await page.evaluate(() => {
      quota({state: 'unavailable', reason: 'quota_unknown'}); residentWorkspace.quotaSubmitted('message3');
      state.contract.request_progress = {input_states: [{message_id: 'message3', state: 'failed'}]};
      controls.followContractResident();
    });
    assert.equal(await page.locator('.portalSessionRestartOverlay:visible').count(), 0, 'a failed receipt alone never opens the picker');
    await page.evaluate(() => quota({state: 'disabled', reason: 'auto_switch_disabled'}));
    await page.locator('.portalSessionRestartOverlay [data-session-target]').waitFor({state: 'visible'});
    await page.locator('.portalSessionRestartOverlay [data-session-restart-close]').last().click();
    await page.evaluate(() => {
      quota({state: 'ready', reason: ''}); residentWorkspace.quotaSubmitted('message4');
      state.contract.request_progress = {input_states: [{message_id: 'message4', state: 'completed'}]};
      controls.followContractResident(); quota({state: 'disabled', reason: 'auto_switch_disabled'});
    });
    assert.equal(await page.locator('.portalSessionRestartOverlay:visible').count(), 0, 'completed work cannot trigger a later quota popup');
    // Family facades use exact target controls, never the facade's unused Session.
    await page.evaluate(() => {
      currentResident = 'facade'; state.contract.actions = {};
      window.target = (id, message = 'f1', extra = {}) => ({target_resident_id: id, target_title: id + ' name',
        target_role: 'member', target_role_label: '成员', can_manage: true, request_message_ids: [message],
        state: 'disabled', reason: 'auto_switch_disabled', ...extra});
      quota({targets: [target('worker'), target('router', 'f1', {target_role: 'router', target_role_label: 'Router'})]});
      controls.quotaSubmitted('f1');
    });
    assert.equal(await page.locator('.portalChatQuotaRow').count(), 2);
    assert.equal(await page.locator('.portalSessionRestartOverlay:visible').count(), 0, 'multiple blockers do not pick a member');
    assert.match(await page.locator('[data-quota-target="router"]').innerText(), /Router · router name/);
    if (process.env.PORTAL_FAMILY_UI_EVIDENCE) await page.screenshot({path: process.env.PORTAL_FAMILY_UI_EVIDENCE, fullPage: true});
    await page.locator('[data-quota-target="worker"] button').click();
    await page.locator('.portalSessionRestartOverlay [data-session-target]').waitFor({state: 'visible'});
    assert.equal(await page.evaluate(() => optionTargets.at(-1)), 'worker');
    await page.locator('.portalSessionRestartOverlay [data-session-target]').selectOption(JSON.stringify(['codex', 'outside-default']));
    await page.waitForFunction(() => !document.querySelector('.portalSessionRestartOverlay [data-session-restart-submit]').disabled);
    await page.locator('.portalSessionRestartOverlay [data-session-restart-submit]').click();
    await page.waitForFunction(() => switches.length === 2);
    assert.equal(await page.evaluate(() => switches.at(-1).resident_id), 'worker');
    await page.evaluate(() => {
      quota({targets: []}); controls.quotaSubmitted('f2');
      state.contract.request_progress = {input_states: [{message_id: 'f2', state: 'completed'}]};
      quota({targets: [target('steward', 'f2', {state: 'manual_required', reason: 'default_backends_unavailable'})]});
    });
    await page.locator('.portalSessionRestartOverlay [data-session-target]').waitFor({state: 'visible'});
    assert.equal(await page.evaluate(() => optionTargets.at(-1)), 'steward', 'exhaustion opens unique target despite completed facade relay receipt');
    await page.locator('.portalSessionRestartOverlay [data-session-restart-close]').last().click();
    await page.evaluate(() => controls.followContractResident());
    assert.equal(await page.locator('.portalSessionRestartOverlay:visible').count(), 0, 'same submission never reopens');
    await page.evaluate(() => {
      quota({targets: [target('worker', 'unrelated')]}); controls.quotaSubmitted('f3');
    });
    assert.equal(await page.locator('.portalSessionRestartOverlay:visible').count(), 0, 'unrelated request cannot auto-open');
    await page.evaluate(() => quota({targets: [target('worker', 'f3', {can_manage: false})]}));
    assert.equal(await page.locator('.portalChatQuotaRow button:visible').count(), 0, 'non-manager has no manual action');
    await page.evaluate(() => {canSwitch = false; quota({targets: [target('worker', 'unrelated')]});});
    await page.locator('.portalChatQuotaRow button').click();
    await page.waitForFunction(() => toasts.some(text => /权限/.test(text)));
    assert.equal(await page.locator('.portalSessionRestartOverlay:visible').count(), 0, 'actual target permission is rechecked by shared picker');
    await page.evaluate(() => {canSwitch = true; holdOptions = true;});
    await page.locator('.portalChatQuotaRow button').click();
    await page.waitForFunction(() => typeof releaseOptions === 'function');
    await page.evaluate(() => {quota({targets: []}); holdOptions = false; releaseOptions();});
    await page.waitForTimeout(50);
    assert.equal(await page.locator('.portalSessionRestartOverlay:visible').count(), 0, 'removed blocker cancels pending picker');
    await page.evaluate(() => {quota({targets: [target('worker', 'unrelated')]}); holdOptions = true; releaseOptions = null;});
    await page.locator('.portalChatQuotaRow button').click();
    await page.waitForFunction(() => typeof releaseOptions === 'function');
    await page.evaluate(() => {controls.releaseRuntimeTarget(); holdOptions = false; releaseOptions();});
    await page.waitForTimeout(50);
    assert.equal(await page.locator('.portalSessionRestartOverlay:visible').count(), 0, 'retargeting cancels pending target picker');
    assert.equal(await page.locator('.portalChatQuotaRow').count(), 0);
    await page.evaluate(() => {menuContext.node.family = {role: 'facade'}; return reloadMenu();});
    await toggle.waitFor({state: 'visible'});
    await page.evaluate(() => {menuContext.node.family = {role: 'member'}; return reloadMenu();});
    await toggle.waitFor({state: 'visible'});
    await page.evaluate(() => {canEdit = false; PortalResidentRuntimeController.invalidate('fixture');});
    await page.waitForFunction(() => !document.querySelector('[data-menu-quota-switch]') || document.querySelector('[data-menu-quota-switch]').disabled);
    assert.deepEqual(errors, []);
    console.log('PASS Family exact targets/roles/multiple/read-only/permission/lifecycle/facade settings; quota Settings save/readback; off send opens existing all-account card; cancel/no duplicate; unknown/switching silent; exhausted exact copy; manual switch preserves context/no replay; permission disabled.');
  } finally {await browser.close();}
})().catch(error => {console.error(error); process.exitCode = 1;});
