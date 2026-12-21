'use strict';
const assert = require('node:assert/strict');
const path = require('node:path');
const STATIC = path.resolve(__dirname, '../../../management_portal/static');
const { chromium } = require(path.resolve(__dirname, "../../../management_portal/features/test_framework/tau_runtime/node_modules/playwright"));

(async () => {
  const browser = await chromium.launch({ headless: true });
  try {
    const page = await browser.newPage();
    await page.setContent('<style>.previewPdfPage{position:relative}.textLayer{position:absolute;inset:0}</style><div id="viewport"><div id="pdf"></div></div>');
    await page.evaluate(() => {
      const template = (parts, ...args) => parts.reduce((s, part, i) => s + part + (args[i] ?? ''), '');
      window.PortalI18n = { t: text => text, html: template, text: template, markup: text => text };
      window.PortalUIPrimitives = { escapeHtml: String };
      HTMLCanvasElement.prototype.getContext = () => ({ setTransform() {} });
      window.observers = [];
      window.IntersectionObserver = class {
        constructor(callback, options) { this.callback = callback; this.options = options; window.observers.push(this); }
        observe() {}
        unobserve() {}
        disconnect() { this.disconnected = true; }
      };
      window.rendered = [];
      const pdf = { numPages: 8, getPage: async number => ({
        getViewport: ({ scale }) => ({ width: 500 * scale, height: 700 * scale }),
        render: () => { window.rendered.push(number); return { promise: Promise.resolve(), cancel() {} }; },
        getTextContent: async () => ({ items: [], styles: {} }),
      }) };
      window.pdfjsLib = {
        getDocument: () => ({ promise: Promise.resolve(pdf) }),
        renderTextLayer({container}) {
          container.textContent = 'Selectable text';
          return { promise: Promise.resolve() };
        },
      };
    });
    await page.addScriptTag({ path: path.join(STATIC, 'portal_pdf_preview.js') });
    const result = await page.evaluate(async () => {
      const root = document.getElementById('pdf');
      const viewport = document.getElementById('viewport');
      let controller = window.PortalPdfPreview.render({ root, url: '/default.pdf' });
      await controller.promise;
      const defaultOrder = [...window.rendered];
      const status = root.dataset.pdfStatus;
      controller.cancel();
      window.rendered.length = 0;
      let geometry;
      controller = window.PortalPdfPreview.render({
        root, viewport, url: '/restored.pdf',
        initialPages: ({ root, pageCount }) => {
          geometry = { pageCount, placeholders: root.querySelectorAll('[data-pdf-page]').length };
          return [5, 6];
        },
      });
      await controller.promise;
      const initialOrder = [...window.rendered];
      const observer = window.observers.at(-1);
      const observesViewport = observer.options.root === viewport;
      observer.callback([{ target: root.querySelector('[data-pdf-page="7"]'), isIntersecting: true }]);
      await controller.ensurePage(7);
      controller.cancel();
      return { status, defaultOrder, geometry, initialOrder, observesViewport,
        finalOrder: [...window.rendered], disconnected: observer.disconnected };
    });
    assert.equal(result.status, 'done');
    assert.deepEqual(result.defaultOrder, [1], 'ordinary previews still start with page one');
    assert.deepEqual(result.geometry, { pageCount: 8, placeholders: 8 }, 'geometry precedes viewport selection');
    assert.deepEqual(result.initialOrder, [5, 6], 'only requested pages are painted before readiness');
    assert.equal(result.observesViewport, true);
    assert.deepEqual(result.finalOrder, [5, 6, 7], 'other pages remain lazy');
    assert.equal(result.disconnected, true);
    const memory = await page.evaluate(async () => {
      const root = document.getElementById('pdf');
      const controller = PortalPdfPreview.render({root, url: '/scroll.pdf', outputScale: 2});
      await controller.promise;
      const observer = window.observers.at(-1);
      const pages = [...root.querySelectorAll('[data-pdf-page]')];
      const geometry = pages.map(p => p.getBoundingClientRect().height);
      const original = pages[0].querySelector('canvas');
      getSelection().selectAllChildren(pages[0].querySelector('.textLayer'));
      async function visit(target) {
        observer.callback(pages.map(page => ({target: page, isIntersecting: page === target})));
        await controller.ensurePage(Number(target.dataset.pdfPage));
      }
      for (const page of pages.slice(1)) await visit(page);
      const selected = getSelection().toString();
      getSelection().removeAllRanges();
      await visit(pages[1]);
      const released = !original.width && !original.isConnected && !pages[0].firstChild;
      const canvases = [...root.querySelectorAll('canvas')];
      await visit(pages[0]);
      const restored = pages[0].querySelector('canvas') !== original && !!pages[0].querySelector('.textLayer');
      const after = pages.map(p => p.getBoundingClientRect().height);
      controller.cancel();
      return {selected, released, restored, geometry, after, count: canvases.length,
        remaining: root.querySelectorAll('canvas,.textLayer').length};
    });
    assert.equal(memory.selected, 'Selectable text');
    assert.ok(memory.released && memory.restored);
    assert.ok(memory.count > 0 && memory.count < 6, 'high DPI pages also obey the pixel budget');
    assert.deepEqual(memory.after, memory.geometry);
    assert.equal(memory.remaining, 0);
    const shared = await page.evaluate(async () => {
      let loads = 0, destroyed = 0;
      pdfjsLib.getDocument = () => {
        loads++;
        return {promise: new Promise(() => {}), destroy() { destroyed++; }};
      };
      const root = document.getElementById('pdf');
      const start = root => PortalPdfPreview.render({root, url: '/slow.pdf'});
      const a = start(root), b = start(document.createElement('div'));
      await Promise.resolve();
      a.cancel();
      const whileShared = destroyed;
      b.cancel();
      const replacement = start(root);
      await Promise.resolve();
      a.cancel();
      const whileReopened = destroyed;
      replacement.cancel();
      await Promise.all([a.promise, b.promise, replacement.promise]);
      return {loads, destroyed, whileShared, whileReopened};
    });
    assert.deepEqual(shared, {loads: 2, destroyed: 2, whileShared: 0, whileReopened: 1});
    console.log('PASS: shared PDF default, viewport priority, lazy continuation and cancellation');
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
