'use strict';
const { staticPath: fixtureStaticPath } = require("../../support/frontend_fixture_paths.cjs");

const assert = require('node:assert/strict');
const fs = require('node:fs'), path = require('node:path');
const root = path.resolve(__dirname, '../../../management_portal/static');
const {chromium} = require(process.env.PORTAL_UI_PLAYWRIGHT || path.resolve(__dirname, "../../../management_portal/features/test_framework/tau_runtime/node_modules/playwright"));
const {RESIDENT_MENU_SCRIPTS} = require('./resident_menu_scripts.cjs');
const {PORTAL_COMPONENTS_STYLES} = require('./portal_components_styles.cjs');
(async () => {
  const browser = await chromium.launch({headless: true});
  try {
    const page = await browser.newPage({viewport: {width: 1100, height: 850}});
    page.setDefaultTimeout(5000);
    const errors = []; page.on('pageerror', error => errors.push(error.message));
    await page.route('http://fixture.test/**', route => {
      const name = new URL(route.request().url()).pathname;
      if (name.startsWith('/static/')) return route.fulfill({body: fs.readFileSync(fixtureStaticPath(name.slice(8))), contentType: 'text/javascript; charset=utf-8'});
      return route.fulfill({body: '<!doctype html><html lang="zh-CN" data-portal-theme="light"><head><meta charset="utf-8"></head><body></body></html>', contentType: 'text/html; charset=utf-8'});
    });
    await page.goto('http://fixture.test/');
    for (const name of [...PORTAL_COMPONENTS_STYLES, 'portal_workbench', 'portal_design_system', 'portal_themes', 'portal_resident_menu']) {
      await page.addStyleTag({path: fixtureStaticPath(name + '.css')});
    }
    for (const name of ['portal_text', 'portal_state', 'portal_i18n', 'portal_ui_primitives', 'portal_overlay', 'portal_ui', 'portal_detail_surface', ...RESIDENT_MENU_SCRIPTS]) {
      await page.addScriptTag({path: fixtureStaticPath(name + '.js')});
    }
    await page.evaluate(() => {
      window.calls = []; window.approve = false; window.deferSave = false;
      window.PortalToolClient = {list: async () => ({tools: [{
        resource_id: 'tool_000000000002', name: 'paper', capabilities: [
          {name: 'ExportPaperBibtex', description: 'Export bibliography'},
          {name: 'GetPaperTranslationBinding', description: 'Show translation binding'},
        ],
      }]})};
      PortalUI.confirm = async () => approve;
      window.PortalSocietyService = {createClient: () => ({})};
      window.PortalAvatarEditor = {read: async () => null, paint() {}, mount: () => ({close() {}, destroy() {}, isBusy: () => false})};
      window.PortalResidentProjection = {invalidate() {}, subscribe: () => () => {}};
      window.PortalResidentRuntimeController = {invalidate() {}, bind: () => ({mount: async () => {}, destroy() {}})};
      window.PortalResidentService = {runtimeSettings: async () => ({settings: {}, settings_revision: 'rev1'}), projection: async () => ({allows: {}})};
      let watchboardInstalled = false;
      PortalResidentService.watchboard = async () => ({
        watchboard_capabilities: {installed: watchboardInstalled, can_install: !watchboardInstalled, can_remove: watchboardInstalled},
      });
      PortalResidentService.updateWatchboard = async (action, args) => {
        calls.push(['watchboard', action, args.resident_id]);
        watchboardInstalled = action === 'add';
        return {};
      };
      window.PortalChatWorkspace = {mountResidentHarnessPanel: () => ({destroy() {}})};
      window.PortalInstructionClient = {execute: async (name, args) => {
        if (name === 'GetResident') return {resident: {title: 'Resident fixture'}};
        if (name === 'SearchResources') {
          calls.push(['search', structuredClone(args)]);
          return {items: args.resource_type === 'tool'
            ? [{resource_id: 'tool_000000000001', title: 'Paper2', mount_type: 'mcp'},
               {resource_id: 'tool_000000000002', title: 'Built-in Paper', mount_type: 'builtin'}]
            : [{resource_id: 'skill_000000000001', title: 'Paper reading'}]};
        }
        if (name === 'ReadResource') return {text: JSON.stringify({
          resource_id: args.address, description: args.address.endsWith('001') ? 'x'.repeat(17000) : 'Paper',
          usage: 'Use the selected tool', mount: {connection: {secret: 'must not render'}},
        })};
        throw Error('Unexpected instruction ' + name);
      }};
      const config = {tools: [], skills: []};
      window.PortalAPI = {
        get: async url => {
          calls.push(['get', url]);
          const id = new URL(url, location.href).searchParams.get('resident_id');
          const result = {resident: {resident_id: id, runtime_settings_resident_id: id, runtime_settings_access: "available", can_edit: true, settings_revision: 'rev1', capability_config: structuredClone(config)}};
          return result;
        },
        request: async (url, options) => {
          calls.push(['save', structuredClone(options.body)]);
          if (deferSave) await new Promise(resolve => {window.finishSave = resolve;});
          return {settings: {capability_config: options.body.capability_config}, settings_revision: 'rev2',
            application: {observations: [
              {ref: 'tool_000000000001', observation: 'unknown', reason: 'provider_mcp_unsupported'},
              {ref: 'tool_000000000001', observation: 'unknown', reason: 'credential_unavailable'},
              {ref: 'tool_000000000001', observation: 'unknown', reason: 'mcp_startup_failed', message: 'must not render'},
            ]}};
        },
      };
      window.openResident = async id => {
        const node = {resident_id: id, id, title: id.endsWith('aaa') ? '视觉研究' : '方案评审', lineage_id: 'fixture', intake_state: 'open'};
        window.menu = await PortalResidentMenu.open({node, lineage: {lineage_id: 'fixture', project_id: 'project_fixture', nodes: [node]}, tab: 'tools'});
      };
    });
    const a = 'resident_aaaaaaaaaaaa', b = 'resident_bbbbbbbbbbbb';
    await page.evaluate(id => openResident(id), a);
    const tools = page.locator('#nodeToolsPanel');
    await tools.getByText('Paper2', {exact: true}).waitFor();
    assert.equal(await tools.locator('input[type=search]').count(), 1);
    assert.deepEqual(await page.evaluate(() => calls.find(row => row[0] === 'search' && row[1].resource_type === 'skill')[1]),
      {resource_type: 'skill', q: '', limit: 50, project_id: 'project_fixture'});
    await page.evaluate(() => {deferSave = true;});
    const mcp = tools.locator('[data-tool-ref="tool_000000000001"]');
    await mcp.getByText('MCP · 整服选择', {exact: true}).waitFor();
    await mcp.getByText(/说明较长/).waitFor();
    await mcp.getByRole('checkbox', {name: '选择', exact: true}).click();
    await page.waitForFunction(() => !!window.finishSave);
    assert.equal(await page.evaluate(() => calls.find(row => row[0] === 'save')[1].resident_id), a);
    await page.locator('#nodeHarnessTab').click();
    await page.locator('[data-portal-detail-close]').click();
    await page.evaluate(id => openResident(id), b);
    assert.equal(await tools.isVisible(), true, 'saving blocks a tab change and close');
    await page.evaluate(() => {deferSave = false; finishSave();});
    await tools.getByText('已保存', {exact: true}).waitFor();
    await tools.getByRole('checkbox', {name: 'Paper reading'}).click();
    await page.waitForFunction(() => calls.filter(row => row[0] === 'save').length === 2);
    const writes = await page.evaluate(() => calls.filter(row => row[0] === 'save').map(row => row[1]));
    assert.deepEqual(writes[1].capability_config, {
      tools: [{ref: 'tool_000000000001', enabled: true, required: false}],
      skills: [{ref: 'skill_000000000001', enabled: true, required: false}],
    });
    assert.equal(writes[1].expected_revision, 'rev2');
    await tools.getByText('已保存', {exact: true}).waitFor();
    for (const label of ['当前后端不支持原生 MCP', 'MCP 凭据不可用', 'MCP 启动失败']) {
      await mcp.getByText(label, {exact: true}).waitFor();
    }
    assert.equal(await mcp.getByText(/必须不显示|must not render|发现能力|ExportPaperBibtex/).count(), 0);
    const builtin = tools.locator('[data-tool-ref="tool_000000000002"]');
    await builtin.getByRole('checkbox', {name: '选择', exact: true}).click();
    await builtin.getByRole('checkbox', {name: 'ExportPaperBibtex', exact: true}).uncheck();
    await page.waitForFunction(() => calls.filter(row => row[0] === 'save').length === 4);
    assert.deepEqual(await page.evaluate(() => calls.filter(row => row[0] === 'save').at(-1)[1].capability_config.tools),
      [{ref: 'tool_000000000001', enabled: true, required: false},
       {ref: 'tool_000000000002', enabled: true, required: false, capabilities: ['GetPaperTranslationBinding']}]);
    await tools.getByRole('button', {name: '安装 Watchboard'}).click();
    await tools.getByRole('button', {name: '移除 Watchboard'}).waitFor();
    assert.deepEqual(await page.evaluate(() => calls.find(row => row[0] === 'watchboard')), ['watchboard', 'add', a]);
    for (const [width, theme] of [[1100, 'light'], [390, 'dark']]) {
      await page.setViewportSize({width, height: 850});
      await page.evaluate(theme => document.documentElement.dataset.portalTheme = theme, theme);
      assert.equal(await tools.evaluate(node => node.scrollWidth <= node.clientWidth + 1), true, 'tools fit the Resident menu');
      if (process.env.PORTAL_TOOL_EVIDENCE) {
        fs.mkdirSync(process.env.PORTAL_TOOL_EVIDENCE, {recursive: true});
        await page.screenshot({path: path.join(process.env.PORTAL_TOOL_EVIDENCE, `resident-tools-${width}.png`)});
      }
    }
    await page.locator('[data-portal-detail-close]').click();
    await page.locator('#nodeSettingsModal').waitFor({state: 'hidden'});
    assert.equal(await tools.textContent(), '', 'confirmed close disposes the tool editor');
    assert.deepEqual(errors, []);
    console.log('PASS: Resident Menu auto-saves Tool and Skill selections using CAS and preserves save/close/switch guards');
  } finally {await browser.close();}
})().catch(error => {console.error(error); process.exitCode = 1;});
