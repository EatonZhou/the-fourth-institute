'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {chromium} = require('../../../management_portal/features/test_framework/tau_runtime/node_modules/playwright');
const {staticPath} = require('../../support/frontend_fixture_paths.cjs');
const {loadMenuScript} = require('./resident_menu_scripts.cjs');
const {PORTAL_COMPONENTS_STYLES} = require('./portal_components_styles.cjs');

(async () => {
  const browser = await chromium.launch();
  try {
    const page = await browser.newPage({viewport:{width:960,height:720}, deviceScaleFactor:2, locale:'zh-CN', colorScheme:'dark'});
    const errors = [];
    page.on('pageerror', e => errors.push(e.message));
    page.setDefaultTimeout(5000);
    await page.route('**/*', route => {
      const url = new URL(route.request().url());
      if (url.hostname !== 'theme.fixture.invalid') return route.abort();
      if (url.pathname.startsWith('/static/')) {
        const file = staticPath(url.pathname.slice(8));
        if (!fs.existsSync(file)) return route.abort();
        return route.fulfill({path:file, contentType:file.endsWith('.css') ? 'text/css' : 'text/javascript'});
      }
      return route.fulfill({contentType:'text/html', body:`<!doctype html><html lang="zh-CN"><meta charset="utf-8">
        <script src="/static/portal_state.js"></script>
        <script data-portal-first-paint src="/static/portal_theme.js"></script>
        <style>body {font: 13px var(--portal-font); color:var(--text); background:var(--bg); min-height:100vh; margin:0}</style>
        <body><header></header></body></html>`});
    });
    await page.goto('https://theme.fixture.invalid/');
    const bootstrap = async () => {
      for (const name of [...PORTAL_COMPONENTS_STYLES, 'portal_workbench', 'lineage_workbench',
        'portal_design_system', 'portal_themes', 'portal_resident_menu']) {
        await page.addStyleTag({url:'/static/' + name + '.css'});
      }
      for (const name of ['portal_text', 'portal_translations', 'portal_i18n', 'portal_ui_primitives',
        'portal_overlay', 'portal_ui', 'portal_detail_surface', 'portal_society_service', 'portal_resident_menu', 'portal_theme']) {
        await loadMenuScript(page, name);
      }
      await page.evaluate(() => PortalI18n.apply('zh-CN'));
    };
    await bootstrap();
    const toggle = page.locator('[data-portal-theme-toggle]');
    const option = mode => page.locator('[data-portal-theme-option="' + mode + '"]');
    const choose = async mode => {
      await toggle.hover();
      await option(mode).click();
      await page.mouse.move(900, 600);
      assert.equal(await option(mode).getAttribute('aria-checked'), 'true');
      assert.equal(await page.evaluate(() => PortalTheme.mode()), mode);
    };
    for (const oldMode of ['fire', 'forest']) {
      assert.equal(await option(oldMode).count(), 0);
      await page.evaluate(mode => localStorage.setItem(PortalCompatibility.identifier('theme'), mode), oldMode);
      await page.reload();
      assert.equal(await page.locator('html').getAttribute('data-portal-theme'), 'auto');
      await bootstrap();
      assert.equal(await option('auto').getAttribute('aria-checked'), 'true');
    }
    await choose('liquid-glass');
    assert.match(await toggle.innerText(), /液态玻璃/);
    // A track may mount after the skin and rebuild its buttons on selection.
    await page.evaluate(() => {
      document.body.insertAdjacentHTML('beforeend', `
        <main id="glassControls" style="margin:80px">
          <div class="portalWorkbenchPageLayout" style="height:240px">
            <aside class="portalActivityRail">
              <button class="portalActivityRailView active" aria-pressed="true">A</button>
              <button class="portalActivityRailView" aria-pressed="false">B</button>
            </aside>
            <section class="portalWorkbenchStack">
              <div class="portalWorkbenchStackBody" style="padding:20px">
                <div class="portalSegmented"><button aria-pressed="true">左</button><button>右</button></div>
                <button class="portalButton is-primary">保存</button>
              </div>
            </section>
          </div>
        </main>`);
    });
    const aligned = selector => page.waitForFunction(sel => {
      const item = document.querySelector(sel), track = item.parentElement;
      const lens = getComputedStyle(track, '::before');
      const offset = new DOMMatrix(lens.transform);
      const a = item.getBoundingClientRect(), b = track.getBoundingClientRect();
      return lens.content !== 'none' && Number(lens.opacity) > 0.95
        && Math.abs(offset.e - (a.left - b.left - track.clientLeft)) < 0.5
        && Math.abs(offset.f - (a.top - b.top - track.clientTop)) < 0.5
        && Math.abs(parseFloat(lens.width) - a.width) < 0.5;
    }, selector);
    const rail = '.portalActivityRailView', segment = '.portalSegmented > button';
    await aligned(rail + ':first-child');
    await page.locator(rail).last().hover();
    await aligned(rail + ':last-child');
    await page.locator(segment).last().hover();
    await aligned(segment + ':last-child');
    await aligned(rail + ':first-child');
    await page.mouse.move(900, 600);
    await page.locator('.portalSegmented').evaluate(el => {
      el.innerHTML = '<button>第一项</button><button aria-pressed="true">第二项</button>';
    });
    await aligned(segment + ':last-child');
    const surface = selector => page.locator(selector).evaluate(el => getComputedStyle(el).backgroundImage);
    assert.equal(await surface('.portalActivityRail'), await surface('.portalWorkbenchStack'));
    assert.match(await surface('#glassControls .is-primary'), /rgb\(0, 122, 255\)/);
    await page.evaluate(() => PortalTheme.setMode('light'));
    assert.equal(await page.locator('[data-lg-track]').count(), 0);
    await page.evaluate(() => PortalTheme.setMode('liquid-glass'));
    await aligned(segment + ':last-child');
    await page.reload();
    assert.equal(await page.locator('html').getAttribute('data-portal-theme'), 'liquid-glass');
    await bootstrap();
    await choose('mist-glass');
    assert.match(await toggle.innerText(), /雾光玻璃/);
    assert.equal(await toggle.locator('svg').count(), 1);
    await page.reload();
    assert.equal(await page.locator('html').getAttribute('data-portal-theme'), 'mist-glass');
    assert.equal(await page.evaluate(() => document.documentElement.style.colorScheme), 'light');
    await bootstrap();
    await choose('sea-glass');
    assert.match(await toggle.innerText(), /海青玻璃/);
    assert.equal(await toggle.locator('svg').count(), 1);
    await page.reload();
    assert.equal(await page.locator('html').getAttribute('data-portal-theme'), 'sea-glass');
    assert.equal(await page.evaluate(() => document.documentElement.style.colorScheme), 'light');
    await bootstrap();
    await page.evaluate(async () => {
      const menu = (await import('/static/portal_scope_menu.mjs')).default;
      const lineage = {lineage_id:'lineage_7983b047d221', title:'Ask Me Anything | My Lineage',
        description:'由 Lineage Workbench 创建的 Resident Lineage：Ask Me Anything', allows:{},
        leader_resident_id:'resident_fixture', nodes:[{id:'resident_fixture',title:'Dolty'}], function_blocks:[]};
      window.PortalInstructionClient = {execute:async () => ({lineage})};
      await menu.open({kind:'lineage', id:lineage.lineage_id, record:lineage, onOpenAdvanced() {}});
    });
    const input = page.locator('#scopeSettingsForm input[name=title]');
    const save = page.locator('#scopeSettingsForm button[type=submit]');
    const style = (locator, prop) => locator.evaluate((el, key) => getComputedStyle(el)[key], prop);
    for (const mode of ['mist-glass','sea-glass','deepsea']) {
      await page.evaluate(id => PortalTheme.setMode(id), mode);
      await input.waitFor();
      await page.mouse.move(900, 600);
      await page.locator('#scopeMenuName').click();
      await page.evaluate(() => document.fonts.ready);
      const fill = await style(input, 'backgroundColor');
      assert.notEqual(fill, 'rgb(255, 255, 255)');
      assert.equal(await style(page.locator('#scopeSettingsForm select'), 'backgroundColor'), fill);
      assert.equal(await style(page.locator('#scopeSettingsForm textarea'), 'backgroundColor'), fill);
      const idle = await style(save, 'backgroundImage');
      assert.match(idle, /gradient/);
      if (process.env.GLASS_PREVIEWS) await page.screenshot({path:path.join(process.env.GLASS_PREVIEWS,mode + '-settings.png')});
      const shadow = await style(input, 'boxShadow');
      await input.focus();
      assert.notEqual(await style(input, 'boxShadow'), shadow);
      assert.equal(await style(input, 'backgroundColor'), fill);
      await save.hover();
      assert.notEqual(await style(save, 'backgroundImage'), idle);
      await save.focus();
      await page.emulateMedia({contrast:'more'});
      assert.equal(await style(page.locator('.scopeMenuSurface'), 'backdropFilter'), 'none');
      await page.emulateMedia({contrast:'no-preference'});
    }
    await page.keyboard.press('Escape');
    await input.waitFor({state:'hidden'});
    await page.evaluate(() => PortalI18n.apply('en'));
    assert.match(await option('mist-glass').textContent(), /Mist Glass/);
    assert.match(await option('liquid-glass').textContent(), /Liquid Glass/);
    await page.setViewportSize({width:390,height:320});
    await toggle.hover();
    await option('deepsea').focus();
    await page.keyboard.press('End');
    await page.keyboard.press('Enter');
    assert.equal(await page.evaluate(() => PortalTheme.mode()), 'liquid-glass');
    assert.deepEqual(errors, []);
    console.log('Glass themes: picker, persistence, settings fields, focus, hover and keyboard passed');
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
