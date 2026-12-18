'use strict';
const { staticPath: fixtureStaticPath } = require("../../support/frontend_fixture_paths.cjs");

// Exercise the actual navigation loader on a page with no preloaded menu parts.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {chromium} = require("../../../management_portal/features/test_framework/tau_runtime/node_modules/playwright");
const root = path.resolve(__dirname, '../../../management_portal/static');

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
        if (url.pathname === '/static/portal_chat_navigation.mjs') return route.abort();
        const source = url.pathname === '/static/portal_resource_routes.js'
          ? process.env.PORTAL_TEST_RESOURCE_ROUTES : fixtureStaticPath(url.pathname.slice(8));
        return route.fulfill({body: fs.readFileSync(source),
          contentType: url.pathname.endsWith('.css') ? 'text/css' : 'text/javascript'});
      }
      if (url.pathname.startsWith('/api/')) return route.fulfill({json: {}});
      return route.fulfill({contentType: 'text/html; charset=utf-8', body: '<!doctype html><html><body></body></html>'});
    });
    await page.goto('http://menu.fixture.invalid');
    const {PORTAL_COMPONENTS_STYLES} = require('./portal_components_styles.cjs');
    for (const name of [...PORTAL_COMPONENTS_STYLES, 'portal_workbench', 'portal_design_system', 'portal_themes']) await page.addStyleTag({url: `/static/${name}.css`});
    for (const name of ['portal_text', 'portal_state', 'portal_translations', 'portal_i18n',
      'portal_ui_primitives', 'resident_protocol', 'resident_projection', 'portal_overlay', 'portal_theme', 'portal_resource_routes', 'portal_resource_chips', 'portal_refresh_coordinator']) {
      await page.addScriptTag({url: `/static/${name}.js`});
    }
    // Lineage preloads Chat through this declared group. Resident Menu and all
    // its parts must still be discovered by navigation, not by a test-only list.
    await page.addScriptTag({type:'module', url:'/static/portal_chat_workspace.mjs'});
    await page.evaluate(() => {
      // Only isolate unrelated identity/catalog/inbox services, not the loader
      // or any Resident Menu factory. The group adapter avoids business writes.
      window.PortalAPI = {get: async () => ({})};
      window.PortalIdentity = {peek: () => ({username: ''}), load: async () => ({username: 'fixture', access: {allows: {CreateUser: true}}})};
      window.PortalConversationStore = {
        subscribe: () => () => {},
        loadPin: async () => ({pinned: false}),
        entry: () => null,
      };
      window.PortalAgentInbox = {mount() {}};
      window.PortalMailboxAlerts = {mount() {}};
    });
    await page.route('**/portal_agent_inbox.mjs', route => route.abort());
    await page.route('**/portal_mailbox_alerts.mjs', route => route.fulfill({
      contentType: 'text/javascript', body: 'export default {mount() { window.alertsMounted = true; }}',
    }));
    await page.addScriptTag({url: '/static/portal_nav.js'});
    await page.waitForFunction(() => window.alertsMounted);
    if (process.env.MENU_RUNTIME_ENTRY_ONLY) {
      const modal = page.locator('#nodeSettingsModal');
      await page.evaluate(async () => {
        await import('/static/portal_ui.js');
        await import('/static/portal_instruction_client.js');
        await import('/static/portal_model_api_settings.js');
        PortalUI.toast = message => { window.lastToast = message; };
        const id = 'resident_111111111111';
        const node = {resident_id: id, title: 'Runtime target', lineage_id: 'fixture', backend: 'codex'};
        const detail = {resident: node, allows: {RestartSession: false}, chat_workspace: {actions: {runtime_settings: true}}};
        PortalResidentProjection.peek = target => target === id ? detail : null;
        PortalResidentProjection.load = async () => detail;
        window.PortalInstructionClient = {...PortalInstructionClient,
          execute: async name => {
            if (name === 'ReadResource') {
              window.descriptionReads = (window.descriptionReads || 0) + 1;
              return {text: 'A summary for the overview'};
            }
            if (name === 'ListResidentStates') return new Promise(resolve => { window.resolveRuntimeState = resolve; });
            return name === 'GetLineage' ? {lineage: {lineage_id: 'fixture', nodes: [node]}} : {};
          }};
        window.PortalResidentService = {
          projection: async () => detail,
          observeSessionRestart: () => () => {},
          runtimeSettings: async () => ({runtime_settings_access: 'available',
            runtime_settings_resident_id: id, runtime_settings_revision: 'one', settings: {model: 'fixture-model'}}),
          runtimeCatalog: async () => ({models: ['fixture-model'], runtime_capabilities: {settings: ['model']}}),
        };
        await import('/static/portal_resident_runtime_controller.js');
        const {default: runtime} = await import('/static/chat_workspace_runtime_controls.mjs');
        const composer = document.createElement('div');
        composer.innerHTML = '<button data-workspace-runtime-settings-open>Runtime settings</button>';
        document.body.append(composer);
        window.controls = runtime.createRuntimeControls({contractResidentId: () => id, contract: () => ({}), els: {composer}});
        controls.bindRuntimeButton();
      });
      await page.locator('[data-workspace-runtime-settings-open]').click({timeout: 5000});
      const model = modal.locator('#nodeMenuRuntime [data-runtime-setting="model"]:visible');
      await model.waitFor({state: 'visible', timeout: 5000})
        .catch(async error => {
          const state = await page.evaluate(() => ({toast: window.lastToast, tab: document.querySelector('[data-resident-tab][aria-selected="true"]')?.dataset.residentTab,
            panel: document.querySelector('#nodeMenuRuntime')?.innerText}));
          throw new Error(JSON.stringify(state), {cause: error});
        });
      assert.equal(await modal.locator('#nodeMenuName').textContent(), 'Runtime target');
      assert.equal(await model.inputValue(), 'fixture-model');
      const toggle = modal.locator('#nodeSettingsIntakeToggle');
      assert.equal(await toggle.getAttribute('aria-busy'), 'true');
      await page.evaluate(() => resolveRuntimeState({states: [{state: {intake_state: 'open'}}]}));
      assert.equal(await toggle.getAttribute('aria-checked'), 'true');
      assert.ok(await toggle.isDisabled(), 'reading status does not grant SetIntakeOpen');
      assert.equal(await page.locator('.portalRuntimeSettingsOverlay:visible').count(), 0);
      assert.equal(await page.evaluate(() => window.descriptionReads || 0), 0, 'runtime does not need resident.md');
      await modal.locator('#nodeIdentityTab').click();
      await page.waitForFunction(() => document.querySelector('#nodeDescriptionText').textContent === 'A summary for the overview');
      assert.equal(await page.evaluate(() => window.descriptionReads), 1);
      await modal.locator('[data-portal-detail-close]').click();
      await modal.waitFor({state: 'hidden'});
      await page.evaluate(() => controls.destroyRuntimeControls());
      assert.deepEqual(errors, []);
      console.log('Composer opens the selected Resident Menu runtime tab');
      return;
    }
    let releaseHost;
    const delayedHost = new Promise(resolve => { releaseHost = resolve; });
    await page.route('**/portal_resident_menu_host.mjs', async route => {
      await delayedHost;
      await route.fallback();
    });
    await page.evaluate(async () => {
      const {PortalHatgResidentDialogs: factory} = await import('/static/hatg_resident_dialogs.js');
      const dependencies = Object.fromEntries(factory.dependencies.map(key => [key, () => {}]));
      window.PortalResidentProjection.peek = id => ({resident_id: id, resident: {title: id}, family_facade: {}});
      const nodes = ['first', 'second', 'third'].map(id => ({id, title: 'Resident ' + id, accessible: true}));
      const canvas = factory.createResidentDialogs({...dependencies,
        displayNodeById: id => nodes.find(node => node.id === id), nodeResidentId: node => node.id,
        nodeIntakeState: () => 'closed', state: {residentRuntimeById: new Map(), lineage: {lineage_id: 'fixture', nodes}},
      });
      for (const node of nodes) {
        const button = document.createElement('button');
        button.id = 'open-' + node.id;
        button.onclick = () => { window.canvasOpen = canvas.openNodeSettingsModal(node); };
        document.body.append(button);
      }
    });
    await page.click('#open-first');
    const modal = page.locator('#nodeSettingsModal');
    await modal.waitFor({state: 'visible'});
    assert.equal(await modal.locator('#nodeMenuName').textContent(), 'Resident first');
    assert.equal(await modal.locator('#nodeMenuFamilySettings').isVisible(), false);
    assert.equal(await modal.locator('[data-family-action]').count(), 0);
    assert.equal(await modal.locator('#nodeIdentityTab').isVisible(), true);
    assert.equal(await modal.locator('#nodeMenuAvatar').isVisible(), true);
    assert.ok(await modal.locator('#nodeSettingsIntakeToggle').evaluate(button => !!button.closest('[inert]')));
    await page.locator('#open-second').evaluate(button => button.click());
    await page.waitForFunction(() => document.querySelector('#nodeMenuName')?.textContent === 'Resident second');
    await modal.locator('[data-portal-detail-close]').click();
    await modal.waitFor({state: 'hidden'});
    await page.click('#open-third');
    await modal.waitFor({state: 'visible'});
    await page.evaluate(() => { window.coldRail = document.querySelector('.residentMenuNavigation'); });
    releaseHost();
    await page.evaluate(() => canvasOpen.then(() => null));
    assert.ok(await page.evaluate(() => coldRail === document.querySelector('.residentMenuNavigation')));
    assert.equal(await modal.locator('#nodeMenuName').textContent(), 'Resident third');
    assert.equal(await modal.locator('#nodeSettingsIntakeToggle').isDisabled(), true);
    await modal.locator('[data-portal-detail-close]').click();
    await modal.waitFor({state: 'hidden'});
    const result = await page.evaluate(async () => {
      const unloaded = !window.PortalResidentMenu && !window.PortalResidentMenuMemory;
      const opening = PortalNav.openResidentMenu({
        lineage: {lineage_id: 'fixture', nodes: []},
        group: {active: 'family', tabs: [{key: 'family', label: 'Family'}], render(_key, container) {
          container.textContent = 'Family settings fixture';
        }},
      });
      if (document.querySelector("dialog.portalResidentMenuLoading")) throw new Error("temporary cold menu");
      const menu = await opening;
      return {unloaded, opened: Boolean(menu), noGlobalFactories: !window.PortalResidentMenuMemory && !window.PortalResidentMenu};
    });
    assert.deepEqual(result, {unloaded: true, opened: true, noGlobalFactories: true});
    await page.locator('#nodeMenuGroupPanel').waitFor({state: 'visible'});
    assert.equal(await page.locator('#nodeMenuGroupPanel').textContent(), 'Family settings fixture');
    assert.ok(!loaded.includes('/static/portal_chat_navigation.mjs'));
    for (const asset of ['portal_resident_menu_memory.mjs', 'portal_resident_menu_runtime.mjs',
      'portal_resident_menu_journal.mjs', 'portal_resident_menu_duties.mjs', 'hatg_mailbox_panel.js',
      'portal_bulk_account_switch.mjs']) {
      assert.ok(!loaded.includes('/static/' + asset), 'identity and group panels do not need ' + asset);
    }
    assert.equal(loaded.some(url => url.startsWith('/static/principal_backpack.')), false);
    await page.locator('#nodeSettingsModal [data-portal-detail-close]').evaluate(button => button.click());
    await page.locator('#nodeSettingsModal').waitFor({state: 'hidden'});
    const duration = await page.evaluate(async () => {
      window.PortalResidentProjection.peek = id => id !== "resident_fixture" ? null : ({resident: {title: "Fixture title", description: "Fixture description", lineage_id: "fixture"}, family_facade: {nodes: Array.from({length: 80}, (_, i) => ({resident_id: "member_" + i, role: "member", title: "Fixture member"}))}});
      window.memberReads = [];
      window.PortalResidentProjection.load = async id => {
        if (!id.startsWith('member_')) return window.PortalResidentProjection.peek(id) || new Promise(() => {});
        memberReads.push(id);
        return {resident_id: id, resident: {title: id, backend: "codex"}, allows: {}};
      };
      window.directStateReads = [];
      window.PortalResidentProtocol = {...PortalResidentProtocol, liveState: async id =>
        id === "resident_fixture" ? {work_state: "idle", intake_state: "open"} : null};
      window.PortalInstructionClient = {execute: (name, args) => {
        if (name === "GetLineage") return new Promise(resolve => {
          window.menuReads ||= [];
          window.menuReads.push(args);
          window.finishResidentRead = resolve;
        });
        if (name === "ListResidentStates") { window.directStateReads.push(args.resident_ids); return Promise.resolve({states: []}); }
        return new Promise(() => {});
      }};
      const start = performance.now();
      window.pendingMenu = PortalNav.openResidentMenu({residentId: "resident_fixture"});
      while (document.querySelector("#nodeSettingsModal").hidden) await new Promise(requestAnimationFrame);
      const modal = document.querySelector("#nodeSettingsModal");
      if (modal.querySelector("#nodeDescriptionText").textContent !== "Fixture description" ||
          !modal.querySelector("[data-family-members] tbody")?.textContent.includes("Fixture member"))
        throw new Error("Cached details missing from the settings layout");
      window.firstRail = modal.querySelector(".residentMenuNavigation");
      window.firstTable = modal.querySelector("[data-family-members] table");
      window.firstPosition = firstRail.getBoundingClientRect().toJSON();
      if (firstTable.rows.length !== 81 || !firstTable.getBoundingClientRect().height || !firstPosition.width)
        throw new Error("Expected the visible, complete 80-member roster");
      return performance.now() - start;
    });
    assert.ok(duration < 100, `warm dialog took ${duration}ms`);
    assert.deepEqual(await page.evaluate(() => menuReads), [{lineage_id: 'fixture', resident_menu_id: 'resident_fixture'}]);
    const batches = await page.evaluate(() => directStateReads);
    assert.deepEqual(batches, [Array.from({length: 80}, (_, i) => "member_" + i)],
      'one batch for the roster, no second state read for the live facade');
    assert.equal(await page.locator('#nodeSettingsModal .nodeSettingsBody').isVisible(), true);
    await page.waitForFunction(() => memberReads.includes('member_0'));
    assert.equal(await page.evaluate(() => memberReads.includes('member_79')), false);
    await modal.locator('tr[data-family-status-row="member_79"] td:last-child').evaluate(cell =>
      cell.scrollIntoView({block: 'end', inline: 'nearest'}));
    await page.waitForFunction(() => memberReads.includes('member_79'));
    assert.ok(await page.evaluate(() => !memberReads.includes('member_40') &&
      memberReads.length === new Set(memberReads).size), 'jumping skips intermediate members without rereading rows');
    const desktop = page.viewportSize();
    for (const width of [desktop.width, 480]) {
      await page.setViewportSize({width, height: desktop.height});
      const scrolling = await modal.evaluate(dialog => {
        const pane = dialog.querySelector('.nodeSettingsPanels');
        const body = dialog.querySelector('.familyStatusBody');
        const panel = body.closest('.familyStatusPanel');
        const last = body.querySelector('tbody tr:last-child td:last-child');
        last.scrollIntoView({block: 'center', inline: 'nearest'});
        const cell = last.getBoundingClientRect(), box = pane.getBoundingClientRect();
        const result = {
          outerScrolled: pane.scrollTop > 0,
          cellReached: cell.right <= box.right + 1 && cell.bottom <= box.bottom + 1,
          singleScroller: [body, panel].every(el => getComputedStyle(el).overflow === 'visible'),
        };
        pane.scrollTo(0, 0);
        return result;
      });
      assert.deepEqual(scrolling, {outerScrolled: true, cellReached: true, singleScroller: true});
    }
    await page.setViewportSize(desktop);
    const finish = () => finishResidentRead({lineage: {lineage_id: "fixture", function_blocks: [
      {id: "family_fixture", family: {facade: "resident_fixture", members: []}}
    ]}});
    await page.evaluate(finish);
    await page.evaluate(() => pendingMenu.then(() => null));
    assert.ok(await page.evaluate(() => firstTable.isConnected && firstRail.isConnected &&
      JSON.stringify(firstRail.getBoundingClientRect().toJSON()) === JSON.stringify(firstPosition)),
      'navigation geometry and the member table must survive hydration');
    await page.locator('#nodeSettingsModal [data-portal-detail-close]').click();
    await page.locator('#nodeSettingsModal').waitFor({state: 'hidden'});
    await page.evaluate(() => { window.pendingMenu = PortalNav.openResidentMenu({residentId: "resident_fixture"}); });
    await page.locator('#nodeSettingsModal').waitFor({state: 'visible'});
    await page.keyboard.press('Escape');
    await page.locator('#nodeSettingsModal').waitFor({state: 'hidden'});
    assert.equal(await page.evaluate(async () => {
      finishResidentRead({lineage: {lineage_id: "fixture"}});
      return await pendingMenu === null && document.querySelector("#nodeSettingsModal").hidden;
    }), true);
    await page.evaluate(() => {
      const projection = {resident_id: 'member', resident: {title: 'Ordinary member', lineage_id: 'fixture', intake_state: 'open'},
        family_facade: {}, allows: {SetIntakeOpen: true}};
      window.PortalResidentProjection.peek = () => null;
      window.PortalResidentProjection.load = async () => projection;
      const execute = window.PortalInstructionClient.execute;
      window.stateReads = 0;
      window.PortalInstructionClient.execute = async (name, args) => {
        if (name !== 'ListResidentStates') return execute(name, args);
        if (++window.stateReads === 1) throw new Error('state unavailable');
        return new Promise(resolve => { window.finishState = resolve; });
      };
      window.pendingMenu = PortalNav.openResidentMenu({residentId: 'member'});
    });
    await page.waitForFunction(() => document.querySelector('#nodeMenuName')?.textContent === 'Ordinary member');
    assert.equal(await modal.locator('#nodeMenuFamilySettings').isVisible(), false);
    assert.equal(await modal.locator('[data-family-action]').count(), 0);
    await page.evaluate(() => finishResidentRead({lineage: {lineage_id: 'fixture', function_blocks: [
      {family: {facade: 'resident_fixture', members: ['member']}}
    ]}}));
    await page.evaluate(() => pendingMenu.then(() => null));
    assert.equal(await modal.locator('#nodeMenuFamilySettings').isVisible(), false);
    const intake = modal.locator('#nodeSettingsIntakeToggle');
    assert.equal(await intake.getAttribute('role'), null, 'unknown intake must not default to OPEN');
    await intake.click({timeout: 3000});
    assert.equal(await page.evaluate(() => stateReads), 2, 'retry only reads status');
    assert.ok(await intake.isDisabled());
    await page.evaluate(() => {
      window.previousInstructionExecute = window.PortalInstructionClient.execute;
      const settings = {runtime_settings_access: 'available', runtime_settings_resident_id: 'member',
        runtime_settings_revision: 1, settings: {}, prompt_injection: {preset: 'standard', parts:
          Array.from({length: 40}, (_, i) => ({id: String(i), label: 'Part ' + i, choices: []}))}};
      window.PortalInstructionClient.execute = async name => name === 'GetResidentSettings' ? settings : {};
    });
    await modal.locator('#nodeHarnessTab').click();
    const lastPart = modal.locator('[data-prompt-injection-part="39"]');
    await lastPart.waitFor({state: 'visible'});
    await page.evaluate(() => finishState({states: [{resident_id: 'member', state: {intake_state: 'closed'}}]}));
    assert.equal(await intake.getAttribute('aria-checked'), 'false');
    assert.ok(await intake.isEnabled());
    assert.ok(await lastPart.evaluate(select => {
      select.scrollIntoView({block: 'center'});
      const pane = select.closest('.nodeSettingsPanels');
      for (let el = select.parentElement; el !== pane; el = el.parentElement) {
        if (el.scrollHeight > el.clientHeight && /auto|scroll/.test(getComputedStyle(el).overflowY)) return false;
      }
      return pane.scrollTop > 0 && getComputedStyle(pane.querySelector('.chatPromptInjectionText')).overflowY === 'visible';
    }));
    await modal.locator('#nodeReportingTab').click();
    const form = modal.locator('.residentMenuPromptForm');
    await form.waitFor({state: 'visible'});
    assert.ok(await form.evaluate(el => {
      const fields = [...el.querySelectorAll('textarea')].filter(field => field.getClientRects().length);
      const button = el.querySelector('button[type=submit]');
      return button.getBoundingClientRect().top - fields.at(-1).getBoundingClientRect().bottom >= 12;
    }), 'the save action needs space below the last visible field');
    await modal.locator('[data-resident-tab="memory"]').click();
    await modal.locator('#nodeMemoryRows').waitFor({state: 'visible'});
    assert.equal(loaded.filter(url => url === '/static/portal_resident_menu_memory.mjs').length, 1);
    await modal.locator('[data-portal-detail-close]').click();
    await page.evaluate(() => { window.PortalInstructionClient.execute = window.previousInstructionExecute; });
    console.log(`Resident name, description and Family roster visible with Lineage read held: ${duration}ms`);
    await page.route('**/principal_backpack.*', route => route.abort());
    for (const kind of ['project', 'lineage']) {
      await page.evaluate(async kind => {
        const menu = await PortalNav.openScopeMenu({kind, id: 'fixture', record: {title: 'Fixture ' + kind, function_blocks: []}});
        if (!menu) throw new Error('Scope menu failed');
      }, kind);
      assert.equal(await page.locator('#scopeMenuName').textContent(), 'Fixture ' + kind);
      await page.locator('#scopeMenuModal [data-portal-detail-close]').click();
    }
    await page.unroute('**/principal_backpack.*');
    await page.evaluate(() => { void PortalNav.openPermissionManagement({view: 'entries'}); });
    const account = page.locator('[data-portal-account-overlay]');
    await account.waitFor({state: 'visible', timeout: 5000});
    assert.ok(await account.locator('[data-portal-account-body] button').count(),
      'management opens with the mounted controls while its records are pending');
    assert.equal(await account.locator('.portalAccountLoading').count(), 0);
    assert.deepEqual(errors, []);
    console.log('Resident Menu opens through the cold navigation loader with all factories ready');
  } finally {
    await browser.close();
  }
})().catch(error => {console.error(error); process.exitCode = 1;});
