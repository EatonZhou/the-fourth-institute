'use strict';
const { staticPath: fixtureStaticPath } = require("../../support/frontend_fixture_paths.cjs");


const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {chromium} = require("../../../management_portal/features/test_framework/tau_runtime/node_modules/playwright");
const {openNativeModulePage} = require('./tau_native_module_page.cjs');
const templates = path.resolve(__dirname, '../../../management_portal/web/templates');
const scenarios = [
  {page: 'hatg-panel', form: 'nodeForm', overlay: 'nodeModal', action: 'create'},
  {page: 'hatg-panel', form: 'branchForm', overlay: 'branchModal', action: 'fork'},
  {page: 'lineage', form: 'residentRegisterForm', overlay: 'residentRegisterOverlay', action: 'attach'},
];

(async () => {
  const browser = await chromium.launch();
  try {
    for (const scenario of scenarios) {
      const page = await browser.newPage();
      page.setDefaultTimeout(5000);
      const errors = [];
      page.on('pageerror', error => errors.push(error.message));
      await openNativeModulePage(page, '<main></main>');
      await page.evaluate(({html, overlay}) => {
        const documentWithDialog = new DOMParser().parseFromString(html, 'text/html');
        document.querySelector('main').append(documentWithDialog.getElementById(overlay));
      }, {...scenario, html: fs.readFileSync(path.join(templates, scenario.page + '.html'), 'utf8')});
      for (const script of ['portal_lineage_catalogs', 'lineage_workbench_resident_dialogs']) {
        await page.addScriptTag({path: fixtureStaticPath(script + '.js')});
      }
      await page.evaluate(async ({form, overlay, action}) => {
        const $id = id => document.getElementById(id);
        const source = {id: 'resident_source', title: 'Source', backend: 'codex'};
        const child = {id: 'resident_child', title: 'Created'};
        const state = {
          lineage: {lineage_id: 'lineage_fixture', nodes: [source], revision: 1},
          selectedNodeId: source.id,
          detail: {},
          residents: [],
          residentAttachSource: {lineageId: 'lineage_fixture'},
          graphController: {getPlacementGeometry: () => ({})},
        };
        const noop = () => {};
        const show = id => { $id(id).hidden = false; };
        const hide = id => { $id(id).hidden = true; };
        const interpolate = String.raw;
        window.PortalI18n = {t: value => value, text: interpolate, html: interpolate};
        window.PortalInstructionClient = {execute: async (name) => {
          if (name !== 'GetResidentRuntimeCatalog') throw Error('Unexpected instruction ' + name);
          return {backends: [{backend: 'codex', label: 'Codex', routes: [{backend_route_id: 'account_fixture'}]}]};
        }};
        window.PortalUI = {
          toast: message => { throw Error(message); },
          createDialogController: ({modal}) => ({open: () => show(modal.id), close: () => hide(modal.id)}),
        };
        window.requests = [];
        const record = payload => {
          window.requests.push(structuredClone(payload));
          return {resident_id: child.id, lineage: {...state.lineage, nodes: [source, child]}};
        };
        const dependencies = {
          $id, state, currentNode: () => source, nodeById: () => source, nodeResidentId: node => node.id,
          clone: structuredClone, esc: value => value, familyForFacade: () => null,
          familyForNewResident: () => null, setBusy: (button, busy) => {button.disabled = busy;},
          openModal: show, closeModal: hide, commitLineage: value => {state.lineage = value;},
          societyService: {createNode: record, branchNode: record}, selectNode: noop,
          flushLineageLayoutSave: noop, setSyncStatus: noop, separateGraphObject: noop,
          bindResidentStateCollection: noop, toast: noop, residentService: {attach: record},
          beginResidentSidebarMutation: noop, endResidentSidebarMutation: noop,
          commitChatTarget: noop, residentChatTarget: noop, registeredLineageIdForResident: noop,
          beginChatWorkspaceNavigation: noop, writeLastSelection: noop, rememberResidentShortcutSession: noop,
          revealResidentSidebarTarget: noop,
          syncSelectedResidentSurface: noop, refreshResidentSidebarIfDue: noop, loadDetail: noop, loadFolder: noop,
        };
        const module = action === 'attach' ? PortalLineageWorkbenchResidentDialogs
          : (await import('/static/hatg_resident_dialogs.js')).PortalHatgResidentDialogs;
        const dialogs = module.createResidentDialogs(Object.fromEntries(module.dependencies.map(name => [
          name, dependencies[name] ?? (() => { throw Error('Unexpected dependency ' + name); }),
        ])));
        const open = async () => {
          if (action === 'fork') {
            await dialogs.openBranchModal();
            $id('branchModelInput').value = 'fork-model';
          } else {
            const prefix = action === 'create' ? 'node' : 'resident';
            $id(prefix + 'BackendSelect').replaceChildren(new Option('Codex', 'codex'));
            $id(prefix + 'TitleInput').value = 'Fixture';
            state.residentAttachSource = {lineageId: 'lineage_fixture'};
            show(overlay);
          }
        };
        window.reopen = async () => {
          PortalLineageCatalogs.resetInitialReporting($id(form));
          await open();
        };
        const handler = {fork: dialogs.submitBranch, create: dialogs.submitNodeForm, attach: dialogs.submitResidentRegister}[action];
        $id(form).addEventListener('submit', handler);
        await open();
      }, scenario);
      const form = page.locator('#' + scenario.form);
      const initiative = form.locator('[name=initial_reporting_initiative]');
      const quality = form.locator('[name=initial_reporting_quality]');
      const submit = form.locator('button[type=submit]');
      const error = form.locator('[data-initial-reporting-error]');
      await initiative.selectOption('off');
      await submit.click();
      assert.deepEqual(await page.evaluate(() => requests), [], scenario.action);
      assert.equal(await error.innerText(), '请选择汇报质量。');
      assert.equal(await quality.evaluate(node => node === document.activeElement), true);
      await initiative.selectOption('');
      await quality.selectOption('high');
      await submit.click();
      assert.deepEqual(await page.evaluate(() => requests), [], scenario.action);
      assert.equal(await error.innerText(), '请选择汇报主动性。');
      assert.equal(await initiative.evaluate(node => node === document.activeElement), true);
      await initiative.selectOption('off');
      await submit.click();
      await page.waitForFunction(() => requests.length === 1);
      await page.locator('#' + scenario.overlay).waitFor({state: 'hidden'});
      assert.deepEqual(await page.evaluate(() => requests[0].reporting), {initiative: 'off', quality: 'high'});
      await page.evaluate(() => reopen());
      await submit.click();
      await page.waitForFunction(() => requests.length === 2);
      const omitted = await page.evaluate(() => requests[1]);
      assert.equal(Object.hasOwn(omitted, 'reporting'), false, scenario.action);
      if (scenario.action === 'fork') assert.deepEqual(omitted.settings, {model: 'fork-model'});
      assert.deepEqual(errors, []);
      await page.close();
    }
  } finally {
    await browser.close();
  }
  console.log('Native Create, Fork and Attach dialogs require both reporting values or omit reporting.');
})().catch(error => { console.error(error); process.exitCode = 1; });
