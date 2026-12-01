'use strict';
const { loadHatgModules } = require('./hatg_browser_modules.cjs');
const { staticPath: fixtureStaticPath } = require("../../support/frontend_fixture_paths.cjs");

const assert = require('node:assert/strict'), fs = require('node:fs'), path = require('node:path');
const { chromium } = require("../../../management_portal/features/test_framework/tau_runtime/node_modules/playwright");
const { HATG_PANEL_STYLES } = require('./hatg_panel_styles.cjs');
const portal = path.resolve(__dirname, '../../../management_portal');

(async () => {
  const browser = await chromium.launch({headless: true});
  try {
    const page = await browser.newPage({viewport: {width: 1440, height: 900}});
    const errors = []; page.on('pageerror', e => errors.push(e.message));
    await page.route('**/*', route => {
      const name = new URL(route.request().url()).pathname;
      if (name.startsWith('/static/')) return route.fulfill({body: fs.readFileSync(path.join(portal, name)), contentType: 'text/css'});
      return route.fulfill({contentType: 'text/html', body: '<!doctype html><html><body><div class="portalHatgPanelComponent">'
        + fs.readFileSync(path.resolve(__dirname, "../../../management_portal/web/templates/hatg-panel.html"), 'utf8') + '</div></body></html>'});
    });
    await page.goto('http://hatg-feedback.fixture.invalid');
    for (const name of ['portal_design_system', 'portal_themes', ...HATG_PANEL_STYLES])
      await page.addStyleTag({url: '/static/' + name + '.css'});
    await page.addStyleTag({content: 'html,body {margin:0;height:100%} .portalHatgPanelComponent {height:100vh} #agentLineageShell {height:100%;display:block} #hatgPane {height:100%;display:flex;flex-direction:column}'});
    for (const name of ['portal_state', 'portal_text', 'portal_i18n'])
      await page.addScriptTag({path: fixtureStaticPath(name + '.js')});
    await loadHatgModules(page, ['hatg_program_edits', 'hatg_toolbar']);
    await page.evaluate(() => {
      window.$id = id => document.getElementById(id);
      window.state = {lineage: {lineage_id: 'fixture'}};
      window.toastCalls = []; window.requestCount = 0;
      window.toast = (...args) => toastCalls.push(args);
      // The edit and its status line are the production program edit module's;
      // a dependency this page does not give fails when it is used.
      const given = {
        $id, state, toast, lineageEditQueue: {capture: id => id, isCurrent: () => true, enqueue: (_intent, fn) => fn()},
        programFeature: {beginMutation() {}, endMutation() {}},
        renderProgramInspector: () => {}, renderLineageSurface: () => {},
        commitLineage: lineage => {state.lineage = lineage;},
      };
      window.applyProgramMutation = PortalHatgProgramEdits.createProgramEdits(Object.fromEntries(
        PortalHatgProgramEdits.dependencies.map(name => [name, given[name] ?? (() => { throw new Error(`Unexpected use of ${name}`); })]),
      )).applyProgramMutation;
      PortalHatgToolbar.observeNavigationHeight($id('hatgViewport'), $id('graphNavigationBar'));
    });
    await page.evaluate(async () => {
      for (let i = 1; i <= 5; i++) await applyProgramMutation(async () => {
        requestCount++; return {lineage: {lineage_id: 'fixture'}};
      }, `Wire ${i} saved`);
    });
    assert.equal(await page.locator('#programMutationStatus').innerText(), 'Wire 5 saved');
    assert.deepEqual(await page.evaluate(() => toastCalls), [], 'successful edits must not stack floating overlays');
    assert.equal(await page.evaluate(() => requestCount), 5, 'feedback never resubmits an edit');
    for (const width of [1440, 600, 420]) {
      await page.setViewportSize({width, height: 900});
      for (const inspectorOpen of [false, true]) {
        await page.evaluate(open => {
          $id('programInspectorPanel').hidden = !open;
          $id('programInspectorPanel').textContent = 'Effect inspector';
        }, inspectorOpen);
        await page.waitForFunction(() => {
          const bar = document.getElementById('graphNavigationBar');
          const measured = parseFloat(document.getElementById('hatgViewport').style.getPropertyValue('--hatg-navigation-height'));
          return Math.abs(measured - bar.getBoundingClientRect().height) < 1;
        });
        const geometry = await page.evaluate(() => Object.fromEntries(['hatgCanvas', 'graphNavigationBar', 'programMutationStatus', 'hatgViewport']
          .map(id => [id, document.getElementById(id).getBoundingClientRect().toJSON()])));
        assert.ok(Math.abs(geometry.hatgCanvas.top - geometry.hatgViewport.top) < 1
            && geometry.graphNavigationBar.bottom < geometry.hatgViewport.bottom,
          `the toolbar floats over a full-height canvas (${width}, inspector ${inspectorOpen}): ${JSON.stringify(geometry)}`);
        assert.ok(geometry.programMutationStatus.bottom <= geometry.hatgViewport.top,
          'success feedback occupies layout space above the canvas and palette');
        assert.ok(geometry.hatgCanvas.height > 100, 'wrapped navigation leaves a usable canvas');
      }
    }
    await page.evaluate(async () => {
      try { await applyProgramMutation(async () => {throw Error('fixture write rejected');}, 'Should not appear'); }
      catch (_) {}
    });
    assert.equal(await page.locator('#programMutationStatus').innerText(), 'Wire 5 saved', 'failure cannot replace last success');
    const notices = await page.evaluate(() => toastCalls);
    assert.equal(notices.length, 1); assert.equal(notices[0][1], 'error', 'write errors remain prominent');
    assert.deepEqual(errors, []);
    console.log('HATG feedback and wrapped navigation reserve space at desktop and narrow widths');
  } finally { await browser.close(); }
})().catch(error => {console.error(error); process.exitCode = 1;});
