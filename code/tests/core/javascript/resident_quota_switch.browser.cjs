'use strict';
const { staticPath: fixtureStaticPath } = require("../../support/frontend_fixture_paths.cjs");

// Real Settings, shared runtime controller and existing switch card; no live accounts.
const assert = require('node:assert/strict'), fs = require('node:fs'), path = require('node:path');
const {chromium} = require("../../../management_portal/features/test_framework/tau_runtime/node_modules/playwright");
const {PORTAL_COMPONENTS_STYLES} = require('./portal_components_styles.cjs');
const NATIVE_BINDINGS = {
  chat_workspace_runtime_settings: 'PortalChatWorkspaceRuntimeSettings',
  portal_resident_menu_runtime: 'PortalResidentMenuRuntime',
  chat_workspace_runtime_controls: 'PortalChatWorkspaceRuntimeControls',
  chat_workspace_messages: 'PortalChatWorkspaceMessages',
  chat_workspace_refs: 'PortalChatWorkspaceRefs',
  chat_workspace_resident_workspace: 'PortalChatWorkspaceResidentWorkspace',
};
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
    // Native modules load through the page's module loader (one instance per page)
    // and keep the window names the cases and classic scripts use.
    for (const file of ['portal_text', 'portal_state', 'portal_translations', 'portal_i18n', 'portal_ui_primitives', 'portal_overlay', 'portal_ui', 'portal_model_api_settings', 'chat_workspace_runtime_settings', 'portal_resident_runtime_controller', 'portal_resident_menu_runtime', 'chat_workspace_runtime_controls', 'chat_workspace_messages', 'chat_workspace_refs', 'chat_workspace_resident_workspace']) {
      const binding = NATIVE_BINDINGS[file];
      if (!binding) await page.addScriptTag({url: '/static/' + file + '.js'});
      else await page.evaluate(async ([url, name]) => { window[name] ??= (await import(url)).default; }, ['/static/' + file + '.mjs', binding]);
    }
    await page.evaluate(() => {
      PortalI18n.apply('zh-CN');
      const catalog = {models: ['m', 'm2'], default_model: 'm', efforts_by_model: {}, service_tiers_by_model: {}, runtime_capabilities: {settings: ['model']}};
      const contextOptions = [{id: 'preserve', enabled: true, description: '摘要重组'}];
      const account = (account_id, provider, models) => ({account_id, provider,
        quota_reserve: {fresh: true, status: "available", remaining: 50},
        migration_type: {id: provider + ':subscription_login', label: provider},
        selection_catalog: {models, fresh: true}});
      const directory = [account('one', 'codex', ['m']), account('B', 'codex', ['m', 'other']),
        account('A', 'codex', ['m', 'other']), account('C', 'claude', ['z', 'a']),
        ...[14,15,20].map(n => ({...account('quota' + n, 'codex', ['m']),
          quota_reserve: {fresh: true, status: 'available', remaining: n}})),
        {...account('disabled', 'kimi', ['excluded']), enabled: false},
        {...account('stale', 'codex', ['m']), selection_catalog: {fresh:false, models:['m']}}];
      window.registerNewPeer = () => directory.push(account('D', 'codex', ['m']));
      let settings = {model: 'm'}, revision = 'r0';
      let reporting = {initiative: 'off', quality: 'medium'}, reportingRevision = 'report-0';
      window.failRuntime = false;
      window.hasQuota = false;
      window.reportingWrites = [];
      window.saves = []; window.switches = []; window.toasts = []; window.canEdit = true; window.canSwitch = true; window.optionTargets = []; window.currentResident = "fixture";
      PortalUI.toast = message => toasts.push(message);
      const detail = () => ({resident: {backend: 'codex'}, family_facade: {}, execution_account: {account_id: 'one'}, chat_workspace: {actions: {runtime_settings: {}}}, allows: {UpdateResidentSettings: canEdit, UpdateResidentReporting: true, RestartSession: canSwitch}});
      window.PortalResidentProjection = {load: async () => detail(), invalidate() {}, subscribe: () => () => {}};
      const read = id => ({settings: {...settings}, reporting, reporting_revision: reportingRevision,
        runtime_settings_access: 'available',
        runtime_settings_resident_id: id, runtime_settings_revision: revision,
        quota_switch: hasQuota ? {auto_switch_on_quota: settings.auto_switch_on_quota ?? false} : undefined});
      window.PortalResidentService = {
        projection: async () => detail(), runtimeSettings: async id => read(id), runtimeCatalog: async () => catalog,
        runtimeAccounts: async () => { window.accountReads = (window.accountReads || 0) + 1; return {accounts: directory, quota_model_defaults: [
          ...['a', 'z'].map(model => ({kind:'claude:subscription_login', model, enabled:true})),
          {kind:'codex:subscription_login', model:'other', enabled:true}]}; },
        observeSessionRestart: (_id, notify) => { window.restartHeartbeat = () => notify({restart: null}); return () => {}; },
        updateReporting: async (id, changes, _key, expected) => {
          if (expected !== reportingRevision) throw Error('stale reporting revision');
          reportingWrites.push({id, changes, expected});
          reporting = {...changes}; reportingRevision += '1';
        },
        updateRuntimeSettings: async (id, changes, key, expected) => {
          if (window.holdOrder && changes.quota_model_order) {
            window.holdOrder = false;
            await new Promise(resolve => window.releaseOrder = resolve);
          }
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
      const api = PortalChatWorkspaceRuntimeSettings;
      window.PortalChatWorkspace = api;
      const context = window.menuContext = {residentId: 'fixture', node: {backend: 'codex'}};
      window.menuChanges = 0;
      const menu = PortalResidentMenuRuntime.createRuntime({changed: async () => { window.menuChanges++; },$id: id => document.getElementById(id), esc: PortalUIPrimitives.escapeHtml, menuState: {nodeMenuContext: context}, nodeMenuNotice: text => toasts.push(text), renderFamilySettings() {}});
      window.reloadMenu = () => menu.loadNodeMenuRuntime();
      window.loadReporting = () => menu.loadNodeMenuReporting(context);
      window.state = {contract: {actions: {session_restart: {instruction: 'RestartSession'}}, composer: {}}};
      window.controls = PortalChatWorkspaceRuntimeControls.createRuntimeControls({contractResidentId: () => currentResident, contract: () => state.contract,
        els: {composer: document.getElementById('composer'), status: document.getElementById('status'), refresh: document.getElementById('refresh')}});
      window.quota = value => {state.contract.composer.quota_switch = value; controls.followContractResident();};
      // Use the Resident workspace facade used by the real send acknowledgement.
      const workspaceTypes = PortalChatWorkspaceResidentWorkspace.createResidentWorkspace({
        createWorkspace: () => controls, residentProtocolMessageToWorkspace: value => value,
      });
      window.residentWorkspace = new workspaceTypes.ResidentChatWorkspace({target: {resident_id: 'fixture'}});
      residentWorkspace.controller = controls;
      controls.bindRuntimeButton();
      return reloadMenu();
    });
    assert.equal(await page.locator('#nodeMenuRuntime .portalRuntimePanel.is-inline [data-session-target]').count(), 1,
      'the Menu shows the runtime panel in place, with the account and the parameters');
    const toggle = page.locator('[data-menu-quota-switch]');
    const merge = page.getByRole('switch', {name: '自动合并'});
    const inject = page.getByRole('switch', {name: '自动 Inject'});
    assert.equal(await toggle.count(), 0);
    assert.equal(await merge.getAttribute('aria-checked'), 'false');
    assert.equal(await inject.getAttribute('aria-checked'), 'false');
    await merge.click();
    await page.locator('[data-menu-auto-merge][aria-checked=true]').waitFor();
    assert.equal(await inject.getAttribute('aria-checked'), 'false');
    await inject.click();
    await page.locator('[data-menu-auto-inject][aria-checked=true]').waitFor();
    assert.equal(await merge.getAttribute('aria-checked'), 'true');
    await page.evaluate(() => { failRuntime = true; });
    await merge.click();
    await page.locator('.residentMenuRuntimeExtras [role=status]', {hasText:'runtime fixture conflict'}).waitFor();
    assert.equal(await merge.getAttribute('aria-checked'), 'true');
    await page.evaluate(() => { failRuntime = false; });
    await merge.click();
    await page.locator('[data-menu-auto-merge][aria-checked=false]').waitFor();
    assert.deepEqual(await page.evaluate(() => saves.map(({id, changes, expected}) => [id, changes, expected])), [
      ['fixture', {auto_merge: true}, 'r0'],
      ['fixture', {auto_inject: true}, 'r01'],
      ['fixture', {auto_merge: false}, 'r011'],
    ]);
    await page.evaluate(() => { hasQuota = true; PortalResidentRuntimeController.invalidate('fixture'); });
    await toggle.waitFor();
    assert.equal(await inject.getAttribute('aria-checked'), 'true');
    assert.equal(await toggle.getAttribute('aria-checked'), 'false', 'unset preserves effective old policy');
    const saveQuota = page.locator('#nodeMenuRuntime [data-session-restart-submit]');
    assert.equal(await page.locator('#nodeMenuRuntime').getByRole('button', {name:'保存', exact:true}).count(), 1);
    assert.equal(await saveQuota.isEnabled(), false);
    await toggle.click();
    await page.waitForFunction(() => document.querySelector('[data-menu-quota-switch]').getAttribute('aria-checked') === 'true');
    assert.equal(await page.evaluate(() => saves.length), 3);
    await saveQuota.click();
    await page.waitForFunction(() => !menuContext.saving);
    assert.deepEqual(await page.evaluate(() => saves.at(-1).changes), {auto_switch_on_quota: true});
    await page.evaluate(() => reloadMenu());
    assert.equal(await toggle.getAttribute('aria-checked'), 'true', 'readback retains setting');
    const viewport = page.viewportSize();
    for (const [width, zoom] of [[viewport.width, 1], [420, 1.25]]) {
      await page.setViewportSize({...viewport, width});
      await page.evaluate(scale => { document.documentElement.style.zoom = scale; }, zoom);
      const headings = await page.locator('#nodeMenuRuntime :is([data-runtime-section], .residentMenuRuntimeExtras) > h3:visible')
        .evaluateAll(nodes => nodes.map(node => ({title: node.textContent, top: node.getBoundingClientRect().top}))
          .sort((a, b) => a.top - b.top).map(item => item.title));
      assert.deepEqual(headings, ['后端与账号', '模型与运行参数', '消息处理', '额度切换'],
        `runtime menu section order at ${width}px, zoom ${zoom}`);
    }
    await page.evaluate(() => document.documentElement.style.removeProperty('zoom'));
    await page.setViewportSize(viewport);
    const closeSwitch = page.getByRole("switch", {name:"因额度不足暂停接单时自动换号"});
    assert.equal(await closeSwitch.getAttribute("aria-checked"), "false");
    await closeSwitch.click();
    assert.equal(await closeSwitch.getAttribute('aria-checked'), 'true');
    const emergency = page.locator('[data-menu-emergency-switch]');
    const peers = page.getByRole('list', {name:'同类账号优先级（保持当前模型）'});
    const backups = page.getByRole('list', {name:'备用顺序'});
    assert.deepEqual(await peers.locator('li').allTextContents(), ['A↑↓', 'B↑↓', 'quota20↑↓', 'stale↑↓']);
    const stable = await page.evaluate(async () => {
      const field = document.querySelector('.residentQuotaPercent input');
      field.focus();
      field.value = '8';
      const reads = window.accountReads;
      window.restartHeartbeat();
      window.dispatchEvent(new CustomEvent('portal:change', {detail: {snapshot_required: true}}));
      await new Promise(resolve => setTimeout(resolve, 0));
      const heading = document.querySelector('.familyAutoMigrateSetting > span');
      const subheading = document.querySelector('.residentMenuRuntimeExtras h4');
      const result = field === document.activeElement && field.value === '8' && reads === window.accountReads
        && Number(getComputedStyle(heading).fontWeight) > Number(getComputedStyle(subheading).fontWeight);
      field.value = '3';
      return result;
    });
    assert.ok(stable, 'background notifications preserve the focused draft and directory; switches outrank list labels');
    await peers.getByRole('button', {name:'上移 B'}).press('Enter');
    assert.equal(await peers.locator('li').first().textContent(), 'B↑↓');
    assert.equal(await page.getByRole('spinbutton').first().inputValue(), '3');
    assert.equal(await page.getByRole('spinbutton').last().inputValue(), '15');
    // Use the production menu surface: its generic label rule previously stacked each row.
    await page.evaluate(() => document.querySelector('#nodeMenuRuntime').parentElement.classList.add('nodeSettingsSurface'));
    for (const theme of ['light', 'liquid-glass']) {
      await page.evaluate(value => document.documentElement.dataset.portalTheme = value, theme);
      const dimensions = await page.evaluate(() => {
        const control = element => {
          const style = getComputedStyle(element);
          return [element.getBoundingClientRect().height, style.fontFamily, style.fontSize,
            style.fontWeight, style.borderRadius];
        };
        const expected = control(document.querySelector('[data-session-target]'));
        return Array.from(document.querySelectorAll('.residentQuotaPercent'), row => {
          const input = row.querySelector('input'), box = input.getBoundingClientRect();
          const aligned = [row.firstChild, row.lastChild].every(node => {
            const range = document.createRange();
            range.selectNodeContents(node);
            const text = range.getBoundingClientRect();
            return text.top < box.bottom && text.bottom > box.top;
          });
          return {expected, actual: control(input), aligned};
        });
      });
      for (const row of dimensions) {
        assert.deepEqual(row.actual, row.expected);
        assert.equal(row.aligned, true);
      }
    }
    await page.evaluate(() => {
      delete document.documentElement.dataset.portalTheme;
      document.querySelector('#nodeMenuRuntime').parentElement.classList.remove('nodeSettingsSurface');
    });
    await page.getByRole('spinbutton').last().fill('22');
    await page.getByRole('spinbutton').last().press('Tab');
    assert.equal(await page.evaluate(() => saves.length), 4);
    await page.waitForFunction(() => !document.querySelector('.residentQuotaOrder')?.textContent.includes('quota20'));
    await emergency.click();
    await backups.waitFor();
    const codexModel = backups.getByRole('checkbox', {name:'codex · other'});
    const claudeModel = backups.getByRole('checkbox', {name:'claude · z'});
    assert.equal(await backups.getByRole('checkbox').count(), 3);
    const originalList = await backups.elementHandle();
    await page.evaluate(() => {
      window.panelChanges = 0;
      document.querySelector('#nodeMenuRuntime .portalRuntimePanel').addEventListener('change', () => panelChanges++);
    });
    const counters = () => page.evaluate(() => [accountReads, menuChanges, panelChanges]);
    const beforeOrder = await counters();
    await backups.locator('li').nth(1).dragTo(backups.locator('li').first());
    const all = page.getByRole('button', {name:'全选', exact:true});
    const none = page.getByRole('button', {name:'全不选', exact:true});
    assert.equal(await page.locator('#nodeMenuRuntime').getByRole('button', {name:'保存', exact:true}).count(), 1);
    await none.click();
    assert.equal(await backups.locator('input:checked').count(), 0);
    await all.click();
    assert.equal(await backups.locator('input:checked').count(), 3);
    await codexModel.uncheck();
    assert.equal(await page.evaluate(() => saves.length), 4, 'edit locally until Save');
    assert.deepEqual(await counters(), beforeOrder);
    assert.ok(await originalList.evaluate(list => list.isConnected));
    await page.evaluate(() => { window.holdOrder = true; });
    await saveQuota.click();
    await page.waitForFunction(() => !!window.releaseOrder);
    assert.equal(await saveQuota.isEnabled(), false);
    await page.evaluate(() => releaseOrder());
    await page.waitForFunction(() => !menuContext.saving);
    assert.equal(await page.evaluate(() => saves.length), 5);
    const saved = await page.evaluate(() => saves.at(-1).changes);
    assert.deepEqual(saved.quota_model_order.map(row => [row.model, row.enabled]), [['a',true],['other',false],['z',true]]);
    assert.deepEqual(saved.quota_account_order, ['B','A','quota20','stale']);
    assert.equal(saved.switch_on_quota_close, true);
    assert.equal(saved.quota_candidate_percent, 22);
    assert.equal(saved.emergency_switch_on_quota, true);
    assert.equal(await saveQuota.isEnabled(), false);
    await backups.waitFor();
    const beforeRapid = await counters();
    const down = backups.getByRole('button', {name:'下移 claude · a'});
    await down.press('Enter');
    assert.equal(await down.evaluate(button => document.activeElement === button), true);
    await down.press('Enter');
    assert.deepEqual(await backups.locator('li').allTextContents(), ['codex · other↑↓', 'claude · z↑↓', 'claude · a↑↓']);
    await backups.locator('li').last().dragTo(backups.locator('li').first());
    assert.equal(await backups.getByRole('button', {name:'下移 codex · other'}).isEnabled(), true);
    await none.click();
    await page.evaluate(() => { failRuntime = true; });
    await saveQuota.click();
    await page.locator('#nodeMenuRuntime .residentMenuSaveStatus', {hasText:'runtime fixture conflict'}).waitFor();
    assert.equal(await backups.locator('input:checked').count(), 0);
    await page.evaluate(() => { failRuntime = false; });
    await saveQuota.click();
    await page.waitForFunction(() => !menuContext.saving);
    assert.equal(await page.evaluate(() => saves.length), 6);
    assert.deepEqual(await page.evaluate(() => saves.at(-1).changes.quota_model_order.map(row=>row.enabled)), [false,false,false]);
    assert.deepEqual(await counters(), beforeRapid);
    await all.click();
    await codexModel.uncheck();
    await saveQuota.click();
    await page.waitForFunction(() => !menuContext.saving);
    assert.equal(await page.evaluate(() => saves.length), 7);
    await none.click();
    await page.locator('#nodeMenuRuntime [data-runtime-panel-reset]').click();
    await backups.waitFor();
    assert.equal(await backups.locator('input:checked').count(), 2);
    assert.equal(await saveQuota.isDisabled(), true);
    assert.equal(await page.evaluate(() => saves.length), 7);
    assert.equal(await page.locator('#nodeMenuRuntime').getByRole('button', {name:/添加|移除/}).count(), 0);
    await emergency.click();
    await backups.waitFor({state:'detached'});
    assert.equal(await peers.count(), 1);
    await toggle.click();
    await emergency.waitFor({state:'detached'});
    assert.equal(await page.getByRole('spinbutton').count(), 0);
    await toggle.click();
    await peers.waitFor();
    assert.equal(await peers.locator('li').first().textContent(), 'B↑↓');
    assert.equal(await page.getByRole('spinbutton').last().inputValue(), '22');
    await page.evaluate(() => registerNewPeer());
    await emergency.click();
    await backups.waitFor();
    assert.deepEqual(await peers.locator('li').allTextContents(), ['B↑↓', 'A↑↓', 'stale↑↓', 'D↑↓']);
    await peers.locator('li').last().dragTo(peers.locator('li').nth(1));
    assert.equal(await peers.getByRole('button', {name:'下移 D'}).isEnabled(), true);
    assert.equal(await peers.getByRole('button', {name:'下移 stale'}).isDisabled(), true);
    await page.waitForFunction(() => !menuContext.saving);
    assert.equal(await backups.getByRole('checkbox').first().getAttribute('aria-label'), 'claude · a');
    assert.equal(await codexModel.isChecked(), false);
    assert.equal(await claudeModel.isChecked(), true);
    const quotaSaveCount = await page.evaluate(() => saves.length);
    const runtimeModel = page.locator('#nodeMenuRuntime [data-runtime-setting="model"]:visible');
    await page.evaluate(() => { failRuntime = true; });
    await runtimeModel.selectOption('m2');
    assert.equal(await page.evaluate(() => saves.length), quotaSaveCount);
    await saveQuota.click();
    await page.locator('#nodeMenuRuntime .residentMenuSaveStatus', {hasText: 'runtime fixture conflict'}).waitFor();
    assert.equal(await runtimeModel.inputValue(), 'm2', 'the failed runtime draft remains editable');
    await page.evaluate(() => loadReporting());
    await page.locator('#nodeMenuReporting [name=quality][value=high]').check();
    await page.waitForFunction(() => document.querySelector('[data-reporting-status]').textContent.includes('已保存'));
    assert.match(await page.locator('[data-reporting-status]').textContent(), /汇报设置已保存/);
    assert.deepEqual(await page.evaluate(() => reportingWrites), [
      {id: 'fixture', changes: {initiative: 'off', quality: 'high'}, expected: 'report-0'},
    ]);
    assert.equal(await page.evaluate(() => saves.length), quotaSaveCount);
    await page.evaluate(() => { failRuntime = false; });
    await saveQuota.click();
    await page.waitForFunction(() => !menuContext.saving);
    assert.equal(await page.evaluate(() => saves.length), quotaSaveCount + 1);
    assert.equal(await page.evaluate(() => saves.at(-1).changes.model), 'm2');
    assert.ok(await page.evaluate(() => saves.at(-1).changes.quota_account_order.includes('D')));
    await page.evaluate(() => reloadMenu());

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
    await page.evaluate(() => {quota({state: 'switching', reason: 'quota_used_up'}); residentWorkspace.quotaSubmitted('message2');});
    assert.equal(await page.locator('.portalChatQuotaRow:visible').count(), 1);
    assert.equal(await page.locator('.portalChatQuotaRow button:visible').count(), 0);
    await page.evaluate(() => quota({state: 'retry_pending', message: '已切换账号，等待重试原消息'}));
    assert.match(await page.locator('.portalChatQuotaRow:visible').innerText(), /重试原消息/);
    await page.evaluate(() => quota({state: 'ready'}));
    assert.equal(await page.locator('.portalChatQuotaRow').count(), 0);
    await page.evaluate(() => quota({state: 'unavailable', reason: 'quota_unknown'}));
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
    await page.evaluate(() => quota({targets: [target('worker', 'blocked-request', {state: 'account_blocked',
      reason: 'login_expired', account_id: 'claude_two', message: 'claude_two：账号登录已失效。'})]}));
    const recovery = page.locator('[data-quota-target="worker"]');
    assert.match(await recovery.innerText(), /登录已失效/);
    assert.equal(await recovery.locator('button:visible').count(), 2);
    await recovery.getByRole('button', {name: '自动迁移'}).click();
    await page.waitForFunction(() => switches.length === 3);
    assert.deepEqual(await page.evaluate(() => [switches.at(-1).resident_id, switches.at(-1).auto_recover_account]), ['worker', true]);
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
    assert.equal(await merge.isDisabled(), true);
    assert.equal(await inject.isDisabled(), true);
    assert.deepEqual(errors, []);
    console.log('PASS Family exact targets/roles/multiple/read-only/permission/lifecycle/facade settings; quota Settings save/readback; off send opens existing all-account card; cancel/no duplicate; unknown/switching silent; exhausted exact copy; manual switch preserves context/no replay; permission disabled.');
  } finally {await browser.close();}
})().catch(error => {console.error(error); process.exitCode = 1;});
