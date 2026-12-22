'use strict';
const { staticPath: fixtureStaticPath } = require("../../support/frontend_fixture_paths.cjs");

const assert = require('node:assert/strict');
const fs = require('node:fs'), path = require('node:path');
const { chromium } = require("../../../management_portal/features/test_framework/tau_runtime/node_modules/playwright");
const { loadMenuScript } = require('./resident_menu_scripts.cjs');
const { PORTAL_COMPONENTS_STYLES } = require('./portal_components_styles.cjs');
const root = path.resolve(__dirname, '../../../management_portal/static');
const evidence = process.env.REPORTING_MENU_EVIDENCE;
(async () => {
  const browser = await chromium.launch({ headless: true });
  try {
    const page = await browser.newPage({ viewport: { width: 1280, height: 960 } });
    page.setDefaultTimeout(5000);
    const errors = [], observations = [];
    page.on('pageerror', error => errors.push(error.message));
    await page.route('**/*', route => route.abort());
    await page.route('**/static/portal_resident_avatar.css', route => route.fulfill({contentType:'text/css', body:'/* fixture */'}));
    await page.route('https://fixture.test/', route => route.fulfill({contentType:'text/html',
      body:'<!doctype html><html lang="zh-CN" data-portal-theme="light"><body></body></html>'}));
    await page.goto('https://fixture.test/');
    for (const name of [...PORTAL_COMPONENTS_STYLES, 'portal_workbench', 'lineage_workbench', 'portal_design_system', 'portal_themes', 'portal_resident_menu']) {
      await page.addStyleTag({ path: fixtureStaticPath(name + '.css') });
    }
    for (const name of ['portal_text', 'portal_state', 'portal_translations', 'portal_i18n', 'portal_ui_primitives',
      'portal_overlay', 'portal_ui', 'portal_detail_surface', 'portal_resident_avatar', 'portal_avatar_editor', 'portal_resident_menu']) {
      await loadMenuScript(page, name);
    }
    await page.evaluate(async () => {
      PortalI18n.apply('zh-CN');
      window.PortalSocietyService = { createClient: () => ({}) };
      window.PortalInstructionClient = { execute: async name => {
        if (name !== 'ListUsers') throw Error('Unexpected instruction ' + name);
        return { users: [] };
      }};
      window.shell = await PortalResidentMenu.open({ lineage: { lineage_id: 'fixture', nodes: [] },
        group: { active: 'fixture', tabs: [{ key: 'fixture', label: '设置' }], render() {} } });
      const residentTabs = document.querySelector('.nodeSettingsResidentTabs');
      if (!residentTabs.hidden) throw Error('The ungrouped group-panel adapter must hide Resident tabs');
      const labels = [...residentTabs.querySelectorAll('[role=group]')].map(group =>
        [group.getAttribute('aria-label'), ...[...group.querySelectorAll('[role=tab]')].map(tab => tab.textContent)]);
      const expected = [['身份', '基本信息', '权限'], ['配置', '运行', '指令与汇报', '工具与 Skill', 'Prompt 与 Harness'],
        ['工作', '职责', '记忆', 'Mailbox']];
      if (JSON.stringify(labels) !== JSON.stringify(expected)) throw Error(JSON.stringify(labels));
      if (residentTabs.querySelector('[aria-selected=true]').id !== 'nodeIdentityTab') throw Error('Incorrect initial tab');
      document.getElementById('nodeMenuGroupPanel').hidden = true;
      document.getElementById('nodeReportingPanel').hidden = false;
      // Keep the real Menu layout and real reporting renderer. Only service data is local.
      window.calls = []; window.reject = false; window.readOnly = false; window.failRead = false;
      let reporting = { initiative: 'medium', quality: 'high' }, revision = 7;
      window.PortalResidentService = {
        projection: async () => ({ allows: { UpdateResidentReporting: !readOnly, UpdateResidentSettings: false } }),
        runtimeSettings: async () => {
          if (failRead) throw Error('read offline');
          return { reporting, reporting_revision: revision };
        },
        updateReporting: async (id, policy, key, expected) => {
          calls.push({ id, changes: { reporting: policy }, key, expected });
          if (reject) throw Object.assign(Error('保存失败，请重试'), { status: 403 });
          if (expected !== revision) throw Error('Unexpected revision');
          reporting = { ...policy }; revision++;
        },
      };
      window.PortalResidentRuntimeController = { bind: () => ({ mount: async () => {
        throw Error('Router runtime access denied');
      } }) };
      window.menuState = { nodeMenuContext: { residentId: 'resident_facade', node: {}, family: {} } };
      const {default: PortalResidentMenuRuntime} = await import('/static/portal_resident_menu_runtime.mjs');
      window.runtime = PortalResidentMenuRuntime.createRuntime({changed: async () => {},
        $id: id => document.getElementById(id), esc: PortalUIPrimitives.escapeHtml,
        menuState, nodeMenuNotice() {}, renderFamilySettings() {},
      });
      await runtime.loadNodeMenuReporting(menuState.nodeMenuContext);
    });
    await page.locator('.residentMenuReportingForm input').first().waitFor();
    if (evidence) fs.mkdirSync(evidence, { recursive: true });
    for (const [width, theme, language = 'zh-CN'] of [[1280, 'light'], [734, 'light'], [390, 'light'], [734, 'dark'], [734, 'light', 'en'], [390, 'light', 'en']]) {
      await page.setViewportSize({ width, height: 960 });
      await page.evaluate(theme => { document.documentElement.dataset.portalTheme = theme; }, theme);
      await page.evaluate(async language => {
        if (PortalI18n.locale() === language) return;
        PortalI18n.apply(language);
        menuState.nodeMenuContext = { residentId: 'resident_facade', node: {}, family: {} };
        await runtime.loadNodeMenuReporting(menuState.nodeMenuContext);
      }, language);
      await page.locator('.residentMenuReportingForm input').first().waitFor();
      if (language === 'en') {
        assert.equal(await page.locator('.residentReportingLabel').first().textContent(), 'Reporting initiative');
        assert.equal(await page.locator('.residentReportingChoice strong').first().textContent(), 'Off');
        assert.equal(await page.getByRole('button', { name: 'About reporting quality' }).count(), 1);
      }
      const metrics = await page.locator('.residentMenuReportingForm').evaluate(form => {
        const body = form.closest('.nodeSettingsBody'), fr = form.getBoundingClientRect();
        const controls = [...form.querySelectorAll('label')].map(label => {
          const r = label.getBoundingClientRect(), text = label.querySelector('strong');
          return { width: r.width, height: r.height, inside: r.left >= fr.left - 1 && r.right <= fr.right + 1,
            unbroken: text.getBoundingClientRect().height <= parseFloat(getComputedStyle(text).lineHeight) + 1,
            selected: label.querySelector('input').checked, color: getComputedStyle(label).color,
            borderless: parseFloat(getComputedStyle(label).borderWidth) === 0 && getComputedStyle(label).backgroundColor === 'rgba(0, 0, 0, 0)' };
        });
        const fonts = [...form.querySelectorAll('legend, strong, small, p, button')].filter(e => e.textContent.trim())
          .map(e => ({ size: parseFloat(getComputedStyle(e).fontSize), text: e.textContent.slice(0, 35) }));
        const noSaveButton = !form.querySelector('[type=submit]');
        const rows = [...form.querySelectorAll('.residentReportingRow')].map(row => {
          const label = row.querySelector('.residentReportingLabel').getBoundingClientRect();
          const choices = [...row.querySelectorAll('.residentReportingChoice')].map(e => e.getBoundingClientRect());
          const group = row.querySelector('.residentReportingLevels, .residentReportingFormats').getBoundingClientRect();
          return { height: row.getBoundingClientRect().height,
            rightAligned: Math.abs(choices.at(-1).right - group.right) < 1,
            choicesOnOneLine: choices.every(r => Math.abs(r.top - choices[0].top) < 1),
            labelAlongside: label.top >= choices[0].top && label.bottom <= choices[0].bottom };
        });
        return { controls, fonts, rows, noSaveButton, height: fr.height, overflow: body.scrollWidth - body.clientWidth,
          selected: [...form.querySelectorAll('input:checked')].map(e => [e.name, e.value]) };
      });
      observations.push({ width, theme, language, ...metrics });
      assert.ok(metrics.controls.every(c => c.inside && c.height >= 40), 'visible choices fit the content column');
      assert.ok(metrics.controls.every(c => c.unbroken), 'short option labels do not break inside words');
      assert.ok(metrics.fonts.every(f => f.size >= 13), 'all explanatory text stays legible');
      assert.ok(metrics.overflow <= 1, 'no outer horizontal scroll');
      assert.deepEqual(metrics.selected, [['initiative', 'medium'], ['quality', 'high']]);
      assert.ok(metrics.controls.every(c => c.borderless), 'choices have no surrounding border or card fill');
      assert.notEqual(metrics.controls[0].color, metrics.controls[2].color, 'selected level retains a visible accent');
      assert.ok(metrics.noSaveButton, 'changes save automatically without a manual save button');
      assert.ok(await page.locator('[data-reporting-retry]').isHidden(), 'retry is only shown when needed');
      assert.equal(metrics.rows.length, 2);
      assert.ok(metrics.rows.every(r => r.rightAligned), 'each option group aligns with the right edge');
      if (language !== 'en' || width >= 734) assert.ok(metrics.rows.every(r => r.choicesOnOneLine), 'each group remains a single compact option row');
      if (width >= 734) assert.ok(metrics.rows.every(r => r.labelAlongside && r.height <= 48), `normal widths show two compact settings rows: ${JSON.stringify({ width, language, rows: metrics.rows })}`);
      assert.ok(metrics.height < (width >= 734 ? 260 : 390), 'collapsed explanations do not occupy the settings card');
      assert.equal(await page.locator('.residentReportingHelp[aria-expanded=false]').count(), 2);
      if (evidence) await page.screenshot({ path: path.join(evidence, `${width}-${theme}${language === 'en' ? '-en' : ''}.png`) });
    }
    await page.evaluate(async () => {
      PortalI18n.apply('zh-CN');
      menuState.nodeMenuContext = { residentId: 'resident_facade', node: {}, family: {} };
      await runtime.loadNodeMenuReporting(menuState.nodeMenuContext);
    });
    await page.locator('.residentMenuReportingForm input').first().waitFor();
    await page.setViewportSize({ width: 390, height: 960 });
    const initiativeHelp = page.getByRole('button', { name: '汇报主动性说明' });
    await initiativeHelp.click();
    assert.ok(await page.locator('#resident-reporting-initiative-note').isVisible(), 'help expands in narrow layout');
    await initiativeHelp.focus(); await page.keyboard.press('Enter');
    assert.ok(await page.locator('#resident-reporting-initiative-note').isHidden(), 'help collapses with keyboard');
    const qualityHelp = page.getByRole('button', { name: '汇报质量说明' });
    await qualityHelp.click();
    assert.ok(await page.locator('#resident-reporting-quality-note').isVisible());
    assert.match(await page.locator('#resident-reporting-quality-note').textContent(), /独立 Resident 审查与修改直至达标/);
    assert.equal(await page.evaluate(() => calls.length), 0, 'help never submits a setting change');
    if (evidence) await page.screenshot({ path: path.join(evidence, '390-help.png') });
    await qualityHelp.click();
    await page.setViewportSize({ width: 1280, height: 960 });
    const medium = page.locator('[name=initiative][value=medium]');
    await medium.focus(); await page.keyboard.press('ArrowRight');
    assert.ok(await page.locator('[name=initiative][value=high]').isChecked(), 'native keyboard navigation');
    await page.waitForFunction(() => calls.length === 1 && document.querySelector('[data-reporting-status]').textContent.includes('已保存'));
    assert.deepEqual(await page.evaluate(() => calls[0].changes), { reporting: { initiative: 'high', quality: 'high' } });
    assert.equal(await page.evaluate(() => calls[0].id), 'resident_facade');
    assert.equal(await page.evaluate(() => calls[0].expected), 7);
    assert.equal(await page.locator('#nodeMenuRuntime').textContent(), "正在读取运行设置…");
    await page.locator('[name=quality][value=low]').check();
    await page.waitForFunction(() => calls.length === 2 && document.querySelector('[data-reporting-status]').textContent.includes('已保存'));
    assert.deepEqual(await page.evaluate(() => calls[1].changes), { reporting: { initiative: 'high', quality: 'low' } });
    assert.equal(await page.evaluate(() => calls[1].expected), 8);
    await page.evaluate(() => { reject = true; });
    await page.locator('[name=quality][value=high]').check();
    await page.waitForFunction(() => document.querySelector('[data-reporting-status]').textContent.includes('保存失败'));
    assert.ok(await page.locator('[name=quality][value=high]').isChecked(), 'failure keeps edited choice');
    assert.ok(await page.locator('[data-reporting-retry]').isVisible(), 'failed automatic save offers an explicit retry');
    await page.evaluate(() => { reject = false; });
    await page.locator('[data-reporting-retry]').click();
    await page.waitForFunction(() => calls.length === 4 && document.querySelector('[data-reporting-status]').textContent.includes('已保存'));
    assert.ok(await page.locator('[data-reporting-retry]').isHidden());
    await page.evaluate(() => { failRead = true; });
    await page.locator('[name=quality][value=medium]').check();
    await page.waitForFunction(() => document.querySelector('[data-reporting-status]').textContent.includes('设置已提交'));
    assert.ok(await page.locator('[name=quality][value=medium]').isDisabled());
    await page.evaluate(() => { failRead = false; });
    await page.getByRole('button', { name: '重试读取', exact: true }).click();
    await page.waitForFunction(() => document.querySelector('[data-reporting-status]').textContent.includes('已保存'));
    assert.equal(await page.evaluate(() => calls.length), 5, 'readback retry does not write again');
    await page.evaluate(() => {
      readOnly = true; menuState.nodeMenuContext = { residentId: 'readonly_fixture', family: {} };
      return runtime.loadNodeMenuReporting(menuState.nodeMenuContext);
    });
    await page.waitForFunction(() => document.querySelector('[data-reporting-status]')?.textContent === '无权限');
    for (const radio of await page.locator('.residentMenuReportingForm input').all()) assert.ok(await radio.isDisabled());
    await page.getByRole('button', { name: '汇报质量说明' }).click();
    assert.ok(await page.locator('#resident-reporting-quality-note').isVisible(), 'read-only viewers can still read help');
    await page.evaluate(async () => {
      const node = {id: 'resident_identity', title: 'Initial title', lineage_id: 'lineage_fixture',
        work_state: 'running', workspace_path: '/projects/数据流芯片与互联/agents/lineage_fixture/residents/resident_identity/workspace'};
      window.PortalResidentProjection = {load: id => PortalResidentService.projection({residentId: id})};
      PortalResidentService.projection = async () => ({resident: {...node, description: "Initial description", backend: "fixture-backend"}, execution_account: {backend_route_id: "fixture-route"}, allows: {UpdateResident: true, ApplyLineageChanges: true, SetIntakeOpen: true}});
      const originalExecute = PortalInstructionClient.execute;
      PortalInstructionClient.execute = async (name, args) => {
        if (name === 'GetPortalAvatarSettings') return {sprites: []};
        if (name === 'GetDisplayAvatar') return {avatar: null};
        if (name === 'ReadResource') {
          window.identityFileAddress = args.address;
          return {text: '# Fixture\n\n你是 Resident resident_identity。\n\n## 职责与交付\n\n维护原生菜单。'};
        }
        if (name === 'UpdateResident') { window.identityWrite = args; return {resident: {...node, ...args}}; }
        return originalExecute(name, args);
      };
      window.PortalUI.confirm = async () => false;
      await PortalResidentMenu.open({node, lineage: {lineage_id: node.lineage_id, title: '答辩', nodes: [node],
        function_blocks: [], edge_counts: {incoming: 0, outgoing: 5}}});
    });
    await page.locator('#nodeIdentityPanel').waitFor({state: 'visible'});
    await page.waitForFunction(() => !document.getElementById('nodeIdentitySave').disabled);
    assert.ok(await page.locator('#nodeSettingsForm').isHidden());
    assert.equal(await page.locator('#nodeDescriptionText').innerText(), 'Initial description');
    await page.locator('#nodeMenuAvatar [data-avatar-open]').waitFor({state:'visible'});
    await page.waitForFunction(() => !document.querySelector('#nodeMenuAvatar [data-avatar-open]').disabled);
    assert.equal(await page.getByText('危险区', {exact:true}).count(), 0);
    const overview = page.locator('#nodeOverview');
    assert.ok(await overview.getByText('工作中', {exact: true}).isVisible());
    const values = await overview.locator('dt').evaluateAll(terms =>
      Object.fromEntries(terms.map(term => [term.innerText, term.nextElementSibling.innerText])));
    assert.deepEqual(values, {
      '后端': 'fixture-backend', '账号': 'fixture-route', '所属 Lineage': '答辩',
      '自有 Workspace': '/projects/数据流芯片与互联/agents/lineage_fixture/residents/resident_identity/workspace',
      '职责': '0', '上游连线': '0', '下游连线': '5',
    });
    for (const width of [1280, 390]) {
      await page.setViewportSize({width, height:960});
      const close = page.locator('#nodeSettingsModal [data-portal-detail-close]');
      await close.hover();
      const offset = await close.evaluate(button => {
        const box = button.getBoundingClientRect();
        const ink = button.querySelector('svg path').getBoundingClientRect();
        return [ink.x + ink.width / 2 - box.x - box.width / 2,
          ink.y + ink.height / 2 - box.y - box.height / 2];
      });
      assert.ok(offset.every(delta => Math.abs(delta) <= 0.5), 'close glyph centered on both axes: ' + offset);
      const metrics = await page.locator('#nodeIdentityPanel').evaluate(panel => {
        const box = selector => panel.querySelector(selector).getBoundingClientRect();
        const center = rectangle => rectangle.top + rectangle.height / 2;
        return {
          lefts: ['#nodeMenuAvatar strong', '#nodeDescriptionReadout strong'].map(s => box(s).left),
          rights: ['[data-avatar-open]', '#nodeDescriptionEdit', '#removeNodeBtn'].map(s => box(s).right),
          centered: Math.abs(center(box('#nodeMenuAvatar strong')) - center(box('[data-avatar-open]'))) <= 1,
          fonts: ['#nodeMenuAvatar strong', '#nodeDescriptionReadout strong'].map(s => getComputedStyle(panel.querySelector(s)).fontSize),
        };
      });
      assert.equal(metrics.lefts[0], metrics.lefts[1], 'labels share a column');
      assert.ok(metrics.rights.every(right => Math.abs(right - metrics.rights[0]) <= 1), 'actions share a right edge');
      assert.ok(metrics.centered, 'avatar label and button align vertically');
      assert.equal(metrics.fonts[0], metrics.fonts[1], 'label typography is consistent');
    }
    for (const [width, zoom] of [[1280, 1], [390, 1], [360, 1.25]]) {
      await page.setViewportSize({width, height: 960});
      await page.evaluate(scale => { document.documentElement.style.zoom = scale; }, zoom);
      const layout = await overview.evaluate(section => {
        const [backend, account, lineage, workspace] = [...section.querySelectorAll('dd')].map(el => el.getBoundingClientRect());
        return {
          aligned: backend.top === account.top && account.top === lineage.top,
          separatePath: workspace.top >= lineage.bottom && workspace.width > backend.width,
          fits: [section, ...section.querySelectorAll('dt, dd')].every(el => el.scrollWidth <= el.clientWidth + 1),
        };
      });
      assert.ok(layout.fits, `overview fits the pane at ${width}px and zoom ${zoom}`);
      if (width === 1280) assert.ok(layout.aligned && layout.separatePath, 'execution data shares a row above the full-width path');
      const rail = page.locator('#nodeSettingsModal .residentMenuNavigation');
      assert.ok(await rail.evaluate(node => node.scrollWidth <= node.clientWidth + 1), 'Resident rail has no horizontal overflow');
      if (evidence) await page.locator('.nodeSettingsSurface').screenshot({path: path.join(evidence, `basic-${width}.png`)});
    }
    await page.evaluate(() => document.documentElement.style.removeProperty('zoom'));
    await page.setViewportSize({width: 1280, height: 960});
    await page.locator('#nodeDescriptionEdit').click();
    assert.equal(await page.locator('#nodeSettingsDescription').inputValue(), 'Initial description');
    await page.locator('#nodeSettingsDescription').fill('Revised description');
    await page.locator('#nodeReportingTab').click();
    assert.equal(await page.locator('#nodeIdentityTab').getAttribute('aria-selected'), 'true');
    await page.locator('#nodeIdentitySave').click();
    await page.waitForFunction(() => window.identityWrite?.description === 'Revised description');
    await page.locator('#nodeSettingsForm').waitFor({state: 'hidden'});
    assert.equal(await page.locator('#nodeDescriptionText').innerText(), 'Revised description');
    assert.equal(await page.evaluate(() => Object.hasOwn(window.identityWrite, 'title')), false);
    assert.ok(await page.locator('#removeNodeBtn').isVisible());
    assert.match(await page.locator('#nodeOverview').innerText(), /fixture-route/);
    assert.equal(await page.evaluate(() => window.identityFileAddress), undefined);
    await page.locator('#nodeDescriptionEdit').click();
    await page.locator('#nodeSettingsDescription').fill('');
    await page.locator('#nodeIdentitySave').click();
    await page.getByText('维护原生菜单。', {exact: true}).waitFor();
    assert.equal(await page.locator('#nodeDescriptionSource').innerText(), '来自 resident.md');
    assert.equal(await page.evaluate(() => window.identityFileAddress), 'resident_identity/file/resident.md');
    assert.equal(await page.evaluate(() => window.identityWrite.description), '');

    await page.evaluate(() => {
      PortalResidentService.runtimeSettings = async () => ({
        runtime_settings_access: 'available', runtime_settings_resident_id: 'resident_identity', runtime_settings_revision: 'run-5',
        settings: {prompt_context: {system_prompt: 'Original prompt', messages: [{role: 'user', content: 'Keep me'}]}},
        reporting: {initiative: 'medium', quality: 'low'}, reporting_revision: 'report-9',
      });
      PortalResidentService.projection = async () => ({allows: {UpdateResidentSettings: true}});
      const originalExecute = PortalInstructionClient.execute;
      PortalInstructionClient.execute = async (name, args) => {
        if (name === 'UpdateResidentSettings') {
          window.promptWrite = args;
          return {settings: args.changes, runtime_settings_revision: 'run-6'};
        }
        return originalExecute(name, args);
      };
    });
    await page.locator('#nodeReportingTab').click();
    const prompt = page.locator('#nodeMenuPrompt');
    await prompt.locator('textarea').first().fill('New instruction');
    await page.locator('#nodeIdentityTab').click();
    assert.equal(await page.locator('#nodeReportingTab').getAttribute('aria-selected'), 'true');
    await prompt.getByRole('button', {name: '保存', exact: true}).click();
    await page.waitForFunction(() => window.promptWrite?.changes?.prompt_context?.system_prompt === 'New instruction');
    assert.deepEqual(await page.evaluate(() => window.promptWrite), {
      resident_id: 'resident_identity', expected_revision: 'run-5',
      changes: {prompt_context: {system_prompt: 'New instruction', messages: [{role: 'user', content: 'Keep me'}]}},
    });
    await page.evaluate(() => {
      const originalExecute = PortalInstructionClient.execute;
      PortalInstructionClient.execute = async (name, args) => {
        if (name === 'GetResidentSummaries') {
          if (!args.include_maintenance) throw Error('Summary layers were not requested');
          return {summaries: [{resident_id: 'resident_identity', summary: {}, layers: {
            recent: {current_focus: 'Recent fixture'}, phase: {current_focus: 'Phase fixture'},
            long_term: {current_focus: 'Long-term fixture'},
          }}]};
        }
        return originalExecute(name, args);
      };
    });
    await page.locator('#nodeMemoryTab').click();
    await page.locator('#nodeJournalRows').getByText('Long-term fixture', {exact: true}).waitFor();
    assert.deepEqual(await page.locator('#nodeJournalRows > section > h4').allTextContents(), ['近期', '阶段', '长期']);
    for (const name of ['portal_model_api_settings', 'chat_workspace_runtime_settings']) {
      await loadMenuScript(page, name);
    }
    await page.evaluate(() => {
      const api = PortalChatWorkspaceRuntimeSettings;
      const editor = api.createRuntimeSettingsEditor({menu: true});
      editor.open({model: 'fixture-model'}, {catalog: {models: ['fixture-model'], runtime_capabilities: {
        settings: ['model'], harness_capabilities: ['subagents'], permission_presets: ['full-access'], sleep_tool: true,
      }}});
      document.getElementById('nodeMemoryPanel').hidden = true;
      document.getElementById('nodeDisplayPanel').hidden = false;
      document.getElementById('nodeMemoryTab').setAttribute('aria-selected', 'false');
      document.getElementById('nodeMemoryTab').classList.remove('active');
      document.getElementById('nodeDisplayTab').setAttribute('aria-selected', 'true');
      document.getElementById('nodeMenuRuntime').replaceChildren(editor.element);
    });
    for (const width of [1280, 390]) {
      await page.setViewportSize({width, height: 900});
      for (const key of ['allow_subagents', 'sleep_tool']) {
        const row = page.locator(`#nodeMenuRuntime label:has([data-runtime-setting="${key}"])`);
        const title = await row.locator('.chatSessionSwitchText').boundingBox();
        const track = await row.locator('.chatSessionSwitchTrack').boundingBox();
        assert.ok(title && track && Math.abs(title.y + title.height / 2 - track.y - track.height / 2) < 2);
        assert.ok(track.x >= title.x + title.width && track.x + track.width <= width);
      }
      if (evidence) await page.locator('.nodeSettingsSurface').screenshot({path: path.join(evidence, `runtime-${width}.png`)});
    }
    assert.deepEqual(errors, []);
    if (evidence) fs.writeFileSync(path.join(evidence, 'report.json'), JSON.stringify({ status: 'passed', observations, errors,
      behavior: ['borderless right-aligned options', 'automatic save on radio change', 'two compact rows', 'narrow layout', 'expandable help without writes', 'English labels', 'native radio keys', 'CAS save/readback', 'failed save retry', 'readback retry without rewrite', 'read-only'],
      boundary: 'Real menu shell and reporting component; local service fixture, no user setting changed' }, null, 2));
    console.log(JSON.stringify({ status: 'passed', views: observations.length, errors }));
  } finally { await browser.close(); }
})().catch(error => { console.error(error); process.exitCode = 1; });
