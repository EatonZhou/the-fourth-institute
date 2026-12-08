'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {chromium} = require('../../../management_portal/features/test_framework/tau_runtime/node_modules/playwright');
const {staticPath} = require('../../support/frontend_fixture_paths.cjs');
const {loadMenuScript} = require('./resident_menu_scripts.cjs');
const {PORTAL_COMPONENTS_STYLES} = require('./portal_components_styles.cjs');

(async () => {
  const browser = await chromium.launch({headless: true});
  try {
    const page = await browser.newPage({viewport: {width: 1440, height: 900}});
    const errors = [];
    page.on('pageerror', error => errors.push(error.message));
    await page.route('**/*', route => {
      const url = new URL(route.request().url());
      if (url.hostname !== 'runtime.fixture.invalid') return route.abort();
      if (url.pathname.startsWith('/static/')) return route.fulfill({
        body: fs.readFileSync(staticPath(url.pathname.slice(8))),
        contentType: url.pathname.endsWith('.css') ? 'text/css' : 'text/javascript',
      });
      return route.fulfill({contentType: 'text/html', body: '<!doctype html><html lang="zh-CN" data-portal-theme="light"><meta charset="utf-8"><body></body></html>'});
    });
    await page.goto('http://runtime.fixture.invalid');
    for (const name of [...PORTAL_COMPONENTS_STYLES, 'portal_workbench', 'lineage_workbench',
      'portal_design_system', 'portal_themes', 'portal_resident_menu']) {
      await page.addStyleTag({url: '/static/' + name + '.css'});
    }
    for (const name of ['portal_text', 'portal_state', 'portal_translations', 'portal_i18n', 'portal_ui_primitives',
      'portal_overlay', 'portal_ui', 'portal_detail_surface', 'portal_society_service', 'portal_resident_menu']) {
      await loadMenuScript(page, name);
    }
    await page.evaluate(async () => {
      window.PortalScopeMenu = (await import('/static/portal_scope_menu.mjs')).default;
      PortalI18n.apply('zh-CN');
      const titles = {facade:'研究协作组', router:'研究协作组 · Router', steward:'研究协作组 · Steward',
        analyst:'实验分析', writer:'文档整理', nested:'资料小组', nestedRouter:'资料小组 · Router', librarian:'资料归档', outside:'项目维护'};
      const rid = key => 'resident_' + key;
      const lineageId = 'lineage_fixture';
      const nodes = Object.entries(titles).map(([key, title]) => ({id:rid(key), resident_id:rid(key), title, lineage_id:lineageId}));
      const lineage = {lineage_id:lineageId, title:'研究工作流', nodes, allows:{}, function_blocks:[
        {id:'fbi_family', title:titles.facade, family:{facade:rid('facade'), router:rid('router'),
          steward:rid('steward'), members:['analyst','writer','nested'].map(rid)}},
        {id:'fbi_nested', title:titles.nested, family:{facade:rid('nested'), router:rid('nestedRouter'), members:[rid('librarian')]}},
      ]};
      const settings = new Map(nodes.map(node => [node.id, {revision:1, auto_switch_on_quota:false,
        switch_on_quota_close:false, emergency_switch_on_quota:true}]));
      window.writes = [];
      window.calls = [];
      window.PortalChatWorkspace = {mountFamilyStatus: () => ({destroy() {}})};
      window.PortalResidentProjection = {peek: () => ({resident:nodes[0], family_facade:{nodes:[]}}),
        load: async id => ({resident:nodes.find(node => node.id === id)}), invalidate() {}};
      window.PortalInstructionClient = {async execute(name, args) {
        calls.push([name, args]);
        if (name === 'GetLineage') {
          if (args.lineage_id !== lineageId) throw new Error('GetLineage 缺少参数：lineage_id');
          return {lineage};
        }
        if (name === 'ListResidentStates') return {states:[]};
        if (name === 'GetResidentSettings') {
          const {revision, ...values} = settings.get(args.resident_id);
          return {runtime_settings_resident_id:args.resident_id, runtime_settings_revision:String(revision), settings:values};
        }
        if (name === 'UpdateResidentSettings') {
          const current = settings.get(args.resident_id);
          if (String(current.revision) !== args.expected_revision) throw new Error('配置版本冲突');
          writes.push({id:args.resident_id, changes:args.changes});
          if (args.resident_id === rid('steward')) throw new Error('无权修改运行设置');
          Object.assign(current, args.changes);
          current.revision++;
          return {};
        }
        return {};
      }};
      window.openFamily = () => PortalResidentMenu.open({residentId:rid('facade')});
      window.openLineage = () => PortalScopeMenu.open({kind:'lineage', id:lineageId});
    });

    const row = (host, id) => host.locator(`tr[data-resident="resident_${id}"]`);
    const field = (host, key) => host.locator(`select[name="${key}"]`);
    const updateRow = async (host, id, key, value) => {
      const item = row(host, id);
      await field(item, key).selectOption(value);
      await item.locator('[data-save]').click();
      await host.locator('[role=status]').filter({hasText:'已更新 1 位'}).waitFor();
      assert.equal(await field(item, key).inputValue(), value);
    };
    const updateSelected = async (host, ids, key, value, result) => {
      for (const id of ids) await row(host, id).locator('[data-select]').check();
      await field(host.locator('form'), key).selectOption(value);
      await host.locator('form button').click();
      await host.locator('[role=status]').filter({hasText:result}).waitFor();
    };
    const shot = async filename => {
      if (process.env.PORTAL_SCOPE_RUNTIME_SCREENSHOTS) {
        await page.screenshot({path:path.join(process.env.PORTAL_SCOPE_RUNTIME_SCREENSHOTS, filename)});
      }
    };

    await page.evaluate(() => openFamily());
    assert.equal(await page.locator('#nodeIdentityPanel .scopeRuntime').count(), 0);
    const cardSize = surface => surface.evaluate(element => {
      const {width, height} = element.getBoundingClientRect();
      return {width, height};
    });
    const familySurface = page.locator('#nodeSettingsModal .nodeSettingsSurface');
    const familySize = await cardSize(familySurface);
    await page.locator('[data-resident-tab="display"]').click();
    const family = page.locator('#nodeMenuRuntime .scopeRuntime');
    await row(family, 'router').locator('[data-select]:enabled').waitFor();
    assert.equal(await family.locator('tbody tr').count(), 6);
    assert.deepEqual(await cardSize(familySurface), familySize);
    assert.match(await row(family, 'nestedRouter').innerText(), /Router.*资料小组/s);
    await updateSelected(family, [], 'emergency_switch_on_quota', 'on', '6 位成员的设置均已符合，无需更新。');
    assert.equal(await page.evaluate(() => writes.length), 0);
    await updateRow(family, 'router', 'switch_on_quota_close', 'on');
    await updateSelected(family, ['analyst','steward'], 'auto_switch_on_quota', 'on', '1 位未确认更新');
    assert.match(await family.locator('ul').innerText(), /Steward.*无权修改/);
    assert.equal(await field(row(family,'analyst'), 'auto_switch_on_quota').inputValue(), 'on');
    assert.equal(await field(row(family,'analyst'), 'emergency_switch_on_quota').inputValue(), 'on');
    await shot('family-runtime-settings.png');
    await page.keyboard.press('Escape');

    await page.evaluate(() => openLineage());
    assert.equal(await page.locator('#scopeSettingsPanel .scopeRuntime').count(), 0);
    const lineageSurface = page.locator('#scopeMenuModal .nodeSettingsSurface');
    const lineageSize = await cardSize(lineageSurface);
    await page.locator('[data-scope-tab="runtime"]').click();
    const lineage = page.locator('#scopeRuntimePanel .scopeRuntime');
    await row(lineage, 'outside').locator('[data-select]:enabled').waitFor();
    assert.equal(await lineage.locator('tbody tr').count(), 7);
    assert.deepEqual(await cardSize(lineageSurface), lineageSize);
    assert.equal(await field(row(lineage,'router'), 'switch_on_quota_close').inputValue(), 'on');
    await updateRow(lineage, 'outside', 'auto_switch_on_quota', 'on');
    await updateSelected(lineage, ['writer','outside'], 'emergency_switch_on_quota', 'off', '已更新 2 位');
    assert.equal(await field(row(lineage,'writer'), 'auto_switch_on_quota').inputValue(), 'off');
    assert.equal(await field(row(lineage,'outside'), 'emergency_switch_on_quota').inputValue(), 'off');
    await shot('lineage-runtime-settings.png');
    const {writes, calls} = await page.evaluate(() => ({writes, calls}));
    assert.equal(writes.length, 6);
    assert.ok(writes.every(write => Object.keys(write.changes).length === 1));
    assert.ok(calls.filter(([name]) => name === 'GetLineage').every(([,args]) => args.lineage_id === 'lineage_fixture'));
    for (const id of ['resident_router','resident_analyst','resident_writer','resident_outside']) {
      const lastWrite = calls.findLastIndex(([name,args]) => name === 'UpdateResidentSettings' && args.resident_id === id);
      assert.ok(calls.slice(lastWrite + 1).some(([name,args]) => name === 'GetResidentSettings' && args.resident_id === id));
    }
    await page.setViewportSize({width:600, height:760});
    assert.ok(await lineage.locator('.scopeRuntimeScroll').evaluate(element => element.scrollWidth > element.clientWidth));
    assert.ok((await cardSize(lineageSurface)).width <= 600);
    assert.deepEqual(errors, []);
    console.log('Family and Lineage runtime menus saved, read back, and reported partial failure through Chromium.');
  } finally { await browser.close(); }
})().catch(error => { console.error(error); process.exitCode = 1; });
