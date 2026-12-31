'use strict';

const assert = require('node:assert/strict');
const path = require('node:path');
const engines = require("../../../management_portal/features/test_framework/tau_runtime/node_modules/playwright");
const { portalWorkbenchScripts, STATIC } = require('./portal_workbench_scripts.cjs');
const { nativeScript } = require('../../support/native_fixture_modules.cjs');
const { PORTAL_COMPONENTS_STYLES } = require('./portal_components_styles.cjs');

(async () => {
  for (const engine of ['chromium', 'webkit', 'firefox']) {
    const browser = await engines[engine].launch({ headless: true });
    try {
      const page = await browser.newPage({ viewport: { width: 1100, height: 720 } });
      const errors = [];
      page.on('pageerror', error => errors.push(String(error)));
      await page.route('**/*', route => route.request().url() === 'http://workbench.fixture/'
        ? route.fulfill({ contentType: 'text/html', body: '<!doctype html><html data-portal-theme="liquid-glass"><body><main id="root" style="height:640px;overflow:hidden"></main></body></html>' })
        : route.abort());
      await page.goto('http://workbench.fixture/');
      for (const file of ['portal_design_system.css', ...PORTAL_COMPONENTS_STYLES.map(name => name + '.css'), 'portal_workbench.css', 'portal_themes.css']) {
        await page.addStyleTag({ path: path.join(STATIC, file) });
      }
      for (const file of ['portal_text.js', 'portal_state.js', 'portal_i18n.js', 'portal_ui.js', 'portal_ui_primitives.js', 'portal_editor_open_service.js',
        'portal_command_registry.js', 'portal_workbench_context.js', ...portalWorkbenchScripts()]) {
        await page.addScriptTag({ content: nativeScript(path.join(STATIC, file)) });
      }
      await page.evaluate(() => {
        PortalWorkbench.registerPanelPackage({ type: 'controls-fixture', version: 1,
          presentation: { title: 'Fixture', icon: 'panel' }, sizing: { minWidth: 100, minHeight: 100 },
          instances: 'multiple', capabilities: [], context: { channels: [] }, persistence: { schemaVersion: 1 },
          behavior: { canHide: true, canCollapse: true, canMove: true, closable: false },
          create: (_options, context) => {
            const element = document.createElement('section');
            element.textContent = context?.panelId || 'Panel content';
            return element;
          },
        });
        const { stack, split } = PortalWorkbench.model;
        const root = document.querySelector('#root');
        const ids = Array.from({ length: 10 }, (_, i) => 'editor-' + i);
        window.wb = PortalWorkbench.create({
          id: 'controls', root, store: { read: () => ({}), replace: value => value },
          initialEditors: [...ids, 'preview'].map(id => ({ id, title: id, type: 'controls-fixture' })),
          defaultLayout: split('horizontal', [stack(ids), stack(['preview'])], [1, 2]),
        });
      });
      await check(page, engine);
      assert.deepEqual(errors, []);
    } finally { await browser.close(); }
  }
})().catch(error => { console.error(error); process.exitCode = 1; });

async function check(page, engine) {
  const settle = () => page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
  const tab = page.locator('.portalWorkbenchTab').first();
  const handle = page.locator('.portalWorkbenchSplitHandle').first();
  const selection = () => page.evaluate(() => [
    document.activeElement.dataset.portalWorkbenchTab,
    document.querySelector('.portalWorkbenchTab.is-active').dataset.portalWorkbenchTab,
  ]);
  const visible = async () => {
    await settle();
    const overrun = await page.evaluate(() => {
      const slot = document.querySelector('.portalWorkbenchTab.is-active').parentElement;
      const strip = slot.parentElement.getBoundingClientRect();
      const rect = slot.getBoundingClientRect();
      return Math.max(strip.left - rect.left, rect.right - strip.right);
    });
    assert.ok(overrun < 2, engine + ' selected tab or its close button clipped by ' + overrun);
  };
  const checkSize = async () => {
    const [size, value, min, max] = await handle.evaluate(el => [
      el.previousElementSibling.getBoundingClientRect().width,
      ...['now', 'min', 'max'].map(key => Number(el.getAttribute('aria-value' + key))),
    ]);
    assert.ok(Math.abs(size - value) < 1 && min > 0 && min < value && value < max,
      engine + ' separator ' + JSON.stringify({ size, value, min, max }));
    return size;
  };

  await settle();
  await checkSize();
  assert.ok(await tab.locator('span').evaluate(el => el.clientWidth > 30), 'ten tabs retain readable text');
  await tab.focus();
  for (const [key, id] of [['ArrowRight', 1], ['Home', 0], ['ArrowLeft', 9], ['ArrowRight', 0], ['End', 9]]) {
    await page.keyboard.press(key);
    assert.deepEqual(await selection(), ['editor-' + id, 'editor-' + id]);
    await visible();
  }
  await page.setViewportSize({ width: 870, height: 720 });
  await visible();
  await checkSize();
  await page.setViewportSize({ width: 1100, height: 720 });
  await visible();
  await page.locator('.portalWorkbenchTab.is-active + .portalWorkbenchTabClose').first().press('Enter');
  assert.deepEqual(await selection(), ['editor-0', 'editor-0'], 'close returns focus to the active sibling');
  await visible();
  const width = await checkSize();
  await handle.press('ArrowRight');
  assert.ok(Math.abs((await checkSize()) - width - 24) < 1);
  const pos = await handle.boundingBox();
  await page.mouse.move(pos.x + pos.width / 2, pos.y + 50);
  await page.mouse.down();
  assert.ok(await handle.evaluate(el => el.classList.contains('active')));
  await page.evaluate(() => wb.setLayoutLocked(true));
  assert.equal(await page.evaluate(() => document.body.classList.contains('resizingWorkbenchPane')), false);
  assert.equal(await handle.evaluate(el => el.classList.contains('active')), false);
  await page.mouse.up();
  const fixed = page.locator('.portalWorkbenchFixedPanelSelect');
  await fixed.focus();
  await page.evaluate(() => wb.setPanelTitle('editor-0', 'renamed'));
  assert.deepEqual(await fixed.evaluate(el => [el === document.activeElement, el.selectedOptions[0].textContent]), [true, 'renamed']);
  await fixed.selectOption('editor-1');
  assert.equal(await page.locator('[data-portal-workbench-panel="editor-1"]').isVisible(), true);

  await page.evaluate(() => {
    wb.setLayoutLocked(false);
    document.querySelector('#root').style.cssText = 'overflow:hidden;height:260px;width:280px';
    wb.setPanelTitle('editor-0', 'longName'.repeat(20));
  });
  const customize = page.locator('.portalWorkbenchCustomizeButton');
  await customize.click();
  const menu = page.locator('.portalWorkbenchMenu');
  const dimensions = await menu.evaluate(el => {
    const rect = el.getBoundingClientRect(), root = el.closest('main').getBoundingClientRect();
    return { fits: rect.left >= root.left && rect.bottom <= root.bottom && rect.right <= root.right,
      width: el.clientWidth, scrollWidth: el.scrollWidth };
  });
  assert.ok(dimensions.fits && dimensions.width >= dimensions.scrollWidth, JSON.stringify(dimensions));
  await menu.locator('[data-workbench-reset]').focus();
  assert.ok(await menu.evaluate(el => el.scrollTop > 0), 'last action can scroll into view');
  await page.keyboard.press('Escape');
  assert.ok(await menu.isHidden());
  assert.ok(await customize.evaluate(el => document.activeElement === el));

  await page.evaluate(() => {
    document.querySelector('#root').style.cssText = 'height:600px;overflow:hidden';
    const frame = document.createElement('iframe');
    frame.style.cssText = 'width:100%;height:100%;border:0';
    wb.descriptors.get('preview').element.replaceChildren(frame);
    frame.contentDocument.body.innerHTML = '<input>';
    frame.contentDocument.querySelector('input').value = 'draft';
    window.originalDoc = frame.contentDocument;
  });
  await page.setViewportSize({ width: 360, height: 640 });
  const first = page.locator('[data-portal-workbench-mobile-panel="editor-0"]');
  await first.waitFor({ state: 'visible', timeout: 3000 });
  assert.ok(await first.evaluate(el => el.clientWidth < el.parentElement.clientWidth));
  for (const id of ['preview', 'editor-0']) {
    const button = page.locator('[data-portal-workbench-mobile-panel="' + id + '"]');
    await button.press('Enter');
    await settle();
    assert.ok(await button.evaluate(el => {
      const rect = el.getBoundingClientRect(), bar = el.parentElement.getBoundingClientRect();
      return document.activeElement === el && el.getAttribute('aria-pressed') === 'true'
        && rect.left >= bar.left - 1 && rect.right <= bar.right + 1;
    }), engine + ' mobile selection and focus ' + id);
    assert.ok(await page.locator('[data-portal-workbench-panel="' + id + '"]').isVisible());
    assert.deepEqual(await page.locator('iframe').evaluate(el => [
      el.getClientRects().length, !!el.closest('[hidden]'), el.contentDocument === window.originalDoc,
    ]), id === 'preview' ? [1, false, true] : [0, true, true], engine + ' inactive document must leave the focus order');
  }
  await page.setViewportSize({ width: 1100, height: 720 });
  await handle.waitFor({ state: 'visible', timeout: 3000 });
  await settle();
  await checkSize();
  assert.ok(await page.locator('[data-portal-workbench-panel="editor-1"]').isVisible(), 'desktop selection preserved');
  assert.ok(await page.locator('iframe').evaluate(el => el.contentDocument === window.originalDoc
    && el.contentDocument.querySelector('input').value === 'draft'));
  console.log(engine, 'tab navigation, focus, resize, lock, menu and mobile round trip passed', dimensions);
  await page.evaluate(() => wb.destroy());
}
