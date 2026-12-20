'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { chromium } = require('../../../management_portal/features/test_framework/tau_runtime/node_modules/playwright');
const { staticPath } = require('../../support/frontend_fixture_paths.cjs');
const { nativeScript } = require('../../support/native_fixture_modules.cjs');
const { loadHatgModules } = require('./hatg_browser_modules.cjs');

async function setup(page) {
  const template = name => fs.readFileSync(path.join(__dirname, '../../../management_portal/web/templates', name), 'utf8');
  await page.route('**/*', route => route.abort());
  await page.setContent(template('lineage.html'));
  await page.evaluate(html => document.body.insertAdjacentHTML('beforeend', html), template('hatg-panel.html'));
  for (const sheet of ['portal_design_system', 'lineage_workbench']) {
    await page.addStyleTag({ path: staticPath(sheet + '.css') });
  }
  for (const name of ['portal_text', 'portal_state', 'portal_translations', 'portal_i18n', 'portal_ui_primitives',
    'portal_overlay', 'portal_ui', 'portal_lineage_catalogs']) {
    await page.addScriptTag({ path: staticPath(name + '.js') });
  }
  for (const name of ['resident_dialogs', 'dialog_controls', 'card_menus']) {
    await page.addScriptTag({ content: nativeScript(staticPath('lineage_workbench_' + name + '.mjs'), name) });
  }
  await loadHatgModules(page, ['hatg_lineage_dialogs', 'hatg_resident_dialogs']);
  await page.evaluate(() => {
    PortalI18n.apply('zh-CN');
    const $id = id => document.getElementById(id);
    const lineage = { lineage_id: 'lineage_111111111111', title: 'Team', nodes: [] };
    const state = { residents: [] };
    window.writes = [];
    window.pending = {};
    window.backends = [{ backend: 'limited', label: 'Limited', routes: [], runtime_settings: ['model'] }];
    window.PortalInstructionClient = { execute: async (name, args) => {
      if (name === 'ListProjects') {
        if (window.failProjects) throw new Error('project lookup failed');
        return { projects: window.projects || [] };
      }
      if (name !== 'GetResidentRuntimeCatalog') throw new Error(name);
      if (args.include_backends) return { backends };
      return new Promise((resolve, reject) => { pending[args.account_id] = { resolve, reject }; });
    }};
    const deps = (owner, overrides) => ({
      ...Object.fromEntries(owner.dependencies.map(key => [key, () => {}])),
      state, $id, esc: PortalUIPrimitives.escapeHtml,
      lineageIdForResident: item => item.lineage_id,
      lineageLeaderResidentId: item => item.leader_resident_id,
      openModal: id => { $id(id).hidden = false; $id(id).setAttribute("aria-hidden", "false"); },
      closeModal: id => { $id(id).hidden = true; $id(id).setAttribute("aria-hidden", "true"); },
      ...overrides,
    });
    const node = PortalHatgResidentDialogs.createResidentDialogs(deps(PortalHatgResidentDialogs));
    const dialogs = PortalHatgLineageDialogs.createLineageDialogs(deps(PortalHatgLineageDialogs, {
      societyService: { createLineage: async args => {
        writes.push(args);
        if (writes.length === 1) throw new Error('Project access denied');
        return lineage;
      }},
      selectLineage: async () => { state.lineage = lineage; },
      openNodeModal: node.openNodeModal,
    }));
    $id('lineageForm').addEventListener('submit', dialogs.submitLineageForm);
    window.openBlank = () => dialogs.openCreateLineageModal();
    const attach = resident_dialogs.createResidentDialogs(deps(resident_dialogs, {
      lineageSidebarRoots: () => [lineage],
      residentService: { attach: async payload => {
        writes.push(payload);
        return { resident_id: 'resident_111111111111' };
      }},
    }));
    dialog_controls.createDialogControls(deps(dialog_controls, attach));
    const menu = card_menus.createCardMenus(deps(card_menus, {
      ...attach,
      menuTargetById: type => ({ type, item: type === 'project' ? { project_id: 'Science' } : lineage }),
      currentLineageWorkbench: () => ({ isPanelVisible: () => false, showPanel() {},
        getPanel: () => ({ createLineage: ({ projectId }) => dialogs.openCreateLineageModal(projectId) }) }),
    }));
    window.action = menu.handleAgentCardAction;
  });
}

(async () => {
  const browser = await chromium.launch();
  try {
    const page = await browser.newPage();
    page.setDefaultTimeout(4000);
    const errors = [];
    page.on('pageerror', error => errors.push(error.message));
    await setup(page);
    await page.evaluate(() => openBlank());
    await page.fill('#lineageNameInput', 'Team');
    const projectHint = page.locator('#lineageProjectHint');
    const retryProjects = projectHint.getByRole('button', { name: '重试' });
    assert.match(await projectHint.innerText(), /还没有可选项目/);
    assert.equal(await page.isDisabled('#lineageSubmitBtn'), true);
    await page.evaluate(() => { window.failProjects = true; });
    await retryProjects.click();
    assert.match(await projectHint.innerText(), /读取失败/);
    assert.equal(await page.isDisabled('#lineageSubmitBtn'), true);
    await page.evaluate(() => { window.failProjects = false; window.projects = [{project_id:'New'}]; });
    await retryProjects.click();
    assert.equal(await page.inputValue('#lineageNameInput'), 'Team');
    assert.equal(await page.isEnabled('#lineageSubmitBtn'), true);
    await page.selectOption('#lineageProjectInput', 'New');
    assert.equal(await page.evaluate(() => writes.length), 0);
    await page.evaluate(() => action('create-lineage', 'project'));
    assert.equal(await page.inputValue('#lineageProjectInput'), 'Science');
    await page.fill('#lineageNameInput', 'Team');
    await page.click('#lineageSubmitBtn');
    assert.match(await page.innerText('#lineageFormError'), /access denied/);
    assert.equal(await page.inputValue('#lineageNameInput'), 'Team');
    await page.click('#lineageSubmitBtn');
    await page.waitForSelector('#nodeModal');
    assert.equal(await page.evaluate(() => writes[1].project_id), 'Science');
    assert.equal(await page.isDisabled('#nodeSubmitBtn'), true);
    assert.match(await page.innerText('#nodeFormRuntimeStatus'), /没有可用的执行账号/);
    await page.evaluate(() => { nodeModal.hidden = true; writes.length = 0; });
    const open = async () => {
      await page.evaluate(() => action('attach-resident', 'lineage'));
      await page.waitForSelector('#residentAttachNewButton');
      assert.equal(await page.isVisible('#residentAttachForkDetails'), false);
      await page.click('#residentAttachNewButton');
      await page.waitForSelector('#residentRegisterForm');
    };
    await open();
    const backend = page.locator('#residentBackendSelect');
    const submit = page.locator('#residentRegisterSubmit');
    const status = page.locator('#residentRegisterForm [role=status]');
    assert.equal(await backend.inputValue(), '');
    assert.match(await status.innerText(), /管理员/);
    await backend.selectOption('limited');
    await page.evaluate(() => residentRegisterForm.requestSubmit());
    assert.deepEqual(await page.evaluate(() => writes), [], 'no route must not submit an unbound account');
    assert.equal(await submit.isDisabled(), true);
    assert.match(await status.innerText(), /账号/);
    await page.click('#residentRegisterCancel');
    await page.evaluate(() => backends.push({
      backend: 'live', label: 'Live', runtime_settings: ['model'], recommended_route: null,
      routes: ['a', 'b', 'c'].map(id => ({ account_id: id, backend_route_id: id, label: id })),
    }, { backend: 'native', label: 'Native', runtime_settings: ['model'], recommended_route: 'one',
      runtime_capabilities: { session_model_default: true },
      routes: [{ backend_route_id: 'one', label: 'One', models: ['m'], default_model: 'm' }] }));
    await open();
    await page.fill('#residentTitleInput', 'My draft');
    await backend.selectOption('limited');
    assert.match(await status.innerText(), /该 Provider 暂无可用账号/);
    await backend.selectOption('live');
    await page.selectOption('#residentAccountSelection', 'auto');
    assert.match(await status.innerText(), /手动选择账号/);
    assert.equal(await submit.isDisabled(), true);
    await page.selectOption('#residentAccountSelection', 'fixed');
    const account = page.locator('#residentRouteSelect');
    assert.equal(await account.inputValue(), '');
    assert.equal(await submit.isDisabled(), true);
    await account.selectOption('a');
    assert.equal(await submit.isDisabled(), true);
    await account.selectOption('b');
    await page.evaluate(() => pending.b.reject(new Error('catalog unavailable')));
    assert.match(await status.innerText(), /catalog unavailable/);
    assert.equal(await submit.isDisabled(), true);
    await status.getByRole('button', { name: '重试' }).click();
    await page.evaluate(() => pending.b.resolve({ models: [] }));
    assert.match(await status.innerText(), /没有可用模型/);
    assert.equal(await submit.isDisabled(), true);
    await backend.selectOption('native');
    assert.equal(await page.inputValue('#residentRuntimeModelSelect'), '');
    assert.equal(await submit.isEnabled(), true);
    await page.evaluate(() => pending.a.reject(new Error('old failure')));
    assert.equal(await submit.isEnabled(), true);
    await backend.selectOption('live');
    await account.selectOption('c');
    await page.evaluate(() => pending.c.resolve({ default_model: 'new', models: ['new'] }));
    await page.waitForSelector('#residentRegisterSubmit:enabled');
    assert.equal(await page.inputValue('#residentRuntimeModelSelect'), 'new');
    await submit.click();
    const writes = await page.evaluate(() => window.writes);
    assert.equal(writes.length, 1);
    assert.equal(writes[0].title, 'My draft');
    assert.equal(writes[0].backend_route_id, 'c');
    assert.equal(writes[0].runtime_settings.model, 'new');
    assert.deepEqual(errors, []);
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
