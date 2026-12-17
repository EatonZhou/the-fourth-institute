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
        <body class="portalBoardShell"><header class="portalSiteHeader"><nav class="portalModuleNav">
          <a class="portalModuleLink active"><span class="portalModuleLinkLabel">首页</span></a>
          <a class="portalModuleLink"><span class="portalModuleLinkLabel">工作台</span></a>
        </nav></header></body></html>`});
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
                <button class="portalButton" id="resetLayout">恢复默认布局</button>
                <button class="portalButton is-compact is-primary sendIconBtn" aria-label="发送">↑</button>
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
    const primary = '#glassControls .is-primary:not(.sendIconBtn)';
    assert.equal(await surface(primary), await surface('#resetLayout'));
    assert.match(await surface(primary), /linear-gradient/);
    assert.equal(await page.locator(primary).evaluate(el=>getComputedStyle(el).color), 'rgb(24, 24, 24)');
    const imageSave = await page.locator(primary).evaluate(el=>{
      const tools=document.createElement('div');
      tools.className='imageLightboxToolbar';
      const save=tools.appendChild(el.cloneNode(true));
      document.body.append(tools);
      const style=getComputedStyle(save);
      const result=[style.backgroundImage,style.color];
      tools.remove();
      return result;
    });
    assert.deepEqual(imageSave,[await surface(primary),'rgb(24, 24, 24)']);
    const tones = await page.evaluate(() => {
      // A projection paints the root --bg inside its own opaque document.
      const pixel = document.createElement('canvas').getContext('2d');
      const rgb = (...layers) => {
        pixel.clearRect(0, 0, 1, 1);
        for (const layer of layers) {
          pixel.fillStyle = layer;
          pixel.fillRect(0, 0, 1, 1);
        }
        return Array.from(pixel.getImageData(0, 0, 1, 1).data);
      };
      const panel = getComputedStyle(document.querySelector('.portalWorkbenchStack'));
      const send = getComputedStyle(document.querySelector('#glassControls .sendIconBtn'));
      const selected = document.querySelector('.portalActivityRailView.active');
      return {
        projection: rgb(getComputedStyle(document.documentElement).getPropertyValue('--bg')),
        panel: rgb(getComputedStyle(document.body).backgroundColor, panel.backgroundColor),
        selection: rgb(getComputedStyle(selected).color),
        lens: rgb(getComputedStyle(selected.parentElement, '::before').backgroundColor),
        arrow: rgb(send.color), button: rgb(send.backgroundColor),
      };
    });
    assert.ok(tones.projection.every((value, i) => Math.abs(value - tones.panel[i]) <= 1));
    for (const [name, [r, g, b, a]] of Object.entries(tones)) {
      assert.ok(a > 0 && Math.max(r, g, b) - Math.min(r, g, b) <= 1, name + ' should be neutral');
    }
    assert.ok(tones.arrow[0] < 80 && tones.button[0] > 200);
    const liquidPanel = await surface('.portalWorkbenchStack');
    assert.match(liquidPanel, /linear-gradient/);
    const composerGlass = () => page.evaluate(() => {
      const root = document.createElement('div');
      root.className = 'portalChatWorkspaceRoot';
      root.innerHTML = '<div class="composer"></div>';
      document.body.append(root);
      const style = getComputedStyle(root.firstChild, '::before');
      const material = [style.backgroundColor, style.backdropFilter];
      root.remove();
      return material;
    });
    const liquidComposer = await composerGlass();
    assert.match(liquidComposer[1], /blur/);
    await page.evaluate(() => PortalTheme.setMode('mist-glass'));
    assert.deepEqual(await composerGlass(), liquidComposer);
    assert.equal(await surface('.portalWorkbenchStack'), await surface('.portalActivityRail'));
    assert.match(await surface('#glassControls .is-primary:not(.sendIconBtn)'), /rgb\(70, 94, 117\)/);
    assert.equal(await page.locator('.portalNavGlassDroplet').count(), 1);
    await page.locator(rail).last().hover();
    await aligned(rail + ':last-child');
    await page.locator('.portalModuleLink').last().hover();
    const hasLight = () => !!document.querySelector('header').style.getPropertyValue('--liquid-glass-light');
    await page.waitForFunction(hasLight);
    await page.emulateMedia({reducedMotion:'reduce'});
    await page.locator('.portalModuleLink').first().hover();
    assert.equal(await page.evaluate(hasLight), false);
    await page.emulateMedia({reducedMotion:'no-preference'});
    await page.evaluate(() => PortalTheme.setMode('light'));
    assert.equal(await page.locator('[data-lg-track]').count(), 0);
    assert.equal(await page.locator('.portalNavGlassDroplet').count(), 0);
    await page.evaluate(() => PortalTheme.setMode('mist-glass'));
    await aligned(segment + ':last-child');
    assert.equal(await page.locator('.portalNavGlassDroplet').count(), 1);
    await page.waitForFunction(() => document.querySelector('header').style.getPropertyValue('--liquid-glass-filter'));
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
    const dialog = page.locator('.scopeMenuSurface');
    await page.evaluate(() => PortalTheme.setMode('liquid-glass'));
    const liquidSurface = await style(dialog, 'backgroundImage');
    const liquidBlur = await style(dialog, 'backdropFilter');
    assert.match(liquidBlur, /blur/);
    for (const mode of ['mist-glass','sea-glass','deepsea']) {
      await page.evaluate(id => PortalTheme.setMode(id), mode);
      await input.waitFor();
      await page.mouse.move(900, 600);
      await page.locator('#scopeMenuName').click();
      await page.evaluate(() => document.fonts.ready);
      await input.evaluate(el => Promise.all(el.getAnimations().map(a => a.finished)));
      if (mode === 'mist-glass') {
        assert.equal(await style(dialog, 'backgroundImage'), liquidSurface);
        assert.equal(await style(dialog, 'backdropFilter'), liquidBlur);
      }
      const fill = await style(input, 'backgroundColor');
      assert.notEqual(fill, 'rgb(255, 255, 255)');
      assert.equal(await style(page.locator('#scopeSettingsForm select'), 'backgroundColor'), fill);
      assert.equal(await style(page.locator('#scopeSettingsForm textarea'), 'backgroundColor'), fill);
      const idle = await style(save, 'backgroundImage');
      assert.match(idle, /gradient/);
      if (process.env.GLASS_PREVIEWS) await page.screenshot({path:path.join(process.env.GLASS_PREVIEWS,mode + '-settings.png')});
      const shadow = await style(input, 'boxShadow');
      await input.focus();
      await input.evaluate(el => Promise.all(el.getAnimations().map(a => a.finished)));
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
