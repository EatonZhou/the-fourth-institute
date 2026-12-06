'use strict';

const assert = require('node:assert/strict');
const { chromium } = require('../../../management_portal/features/test_framework/tau_runtime/node_modules/playwright');
const { staticPath } = require('../../support/frontend_fixture_paths.cjs');
const { nativeScript } = require('../../support/native_fixture_modules.cjs');

// Native modules run as one classic bundle each, bound to the window name the case reads.
const NATIVE = {
  portal_document_statistics: '', portal_code_editor: '',
  portal_workspace_surface_panel_document: 'PortalWorkspaceSurfacePanelDocument',
  lineage_workbench_preview_rendering: 'PortalLineageWorkbenchPreviewRendering',
  lineage_workbench_preview_editing: 'PortalLineageWorkbenchPreviewEditing',
};

(async () => {
  const browser = await chromium.launch();
  try {
    const page = await browser.newPage();
    const origin = 'http://preview.test';
    const errors = [];
    page.on('pageerror', error => errors.push(error.message));
    await page.route('**/*', async route => {
      const url = new URL(route.request().url());
      if (url.origin !== origin) return route.abort();
      if (url.pathname === '/') return route.fulfill({contentType: 'text/html', body: '<main id="previewPanel"></main>'});
      if (!url.pathname.startsWith('/static/')) return route.abort();
      return route.fulfill({path: staticPath(url.pathname.slice(8))});
    });
    await page.goto(origin);
    for (const file of ['portal_text', 'portal_ui_primitives', 'portal_preview_contract', 'portal_preview_runtime',
      'portal_pdf_preview', 'portal_preview_renderers', 'portal_document_statistics', 'portal_code_editor',
      'portal_workspace_surface_panel_document', 'lineage_workbench_preview_rendering', 'lineage_workbench_preview_editing',
      'vendor/monaco/vs/loader']) {
      await page.addScriptTag(file in NATIVE ? {content: nativeScript(staticPath(file + '.mjs'), NATIVE[file])}
        : {url: origin + '/static/' + file + '.js'});
    }
    await page.evaluate(() => {
      const noop = () => {};
      const deps = module => Object.fromEntries(module.dependencies.map(key => [key, noop]));
      const root = document.querySelector('main');
      for (const id of ['previewTitle', 'previewPath', 'editPreviewBtn', 'visualPreviewBtn', 'savePreviewBtn',
        'undoPreviewBtn', 'redoPreviewBtn', 'wrapPreviewBtn', 'openPreviewExternalBtn', 'previewBox']) {
        root.appendChild(document.createElement(id.endsWith('Btn') ? 'button' : 'div')).id = id;
      }
      const box = document.getElementById('previewBox');
      window.scrolls = [];
      const scroll = HTMLElement.prototype.scrollIntoView;
      HTMLElement.prototype.scrollIntoView = function (...args) {
        const row = this.closest('[data-preview-line]');
        if (row) scrolls.push(row.dataset.previewLine);
        return scroll.apply(this, args);
      };
      const mod = PortalWorkspaceSurfacePanelDocument;
      window.panel = mod.createPanelDocument({...deps(mod), hasPreviewTarget: Boolean, root, ids: {title:'previewTitle'},
        options: {}, previewPanelState: {requestRevision:0}, surface: {
          element: () => box, setDownload: noop, setDocumentStatistics: noop, setPath: noop, setState: noop,
        }});
      const session = {snapshot: () => ({payload: current, draft: current.content, editing: true})};
      const shared = {
        $id: id => document.getElementById(id), activePreviewPayload: () => current,
        activePreviewSnapshot: session.snapshot, previewState: {previewController:session}, previewIsEditable: () => true,
      };
      const view = PortalLineageWorkbenchPreviewRendering;
      window.rendering = view.createPreviewRendering({...deps(view), ...shared, previewTitleForPayload: p => p.path,
        currentLineageWorkbench: () => ({getPanel: () => ({
          setDocument: (doc, nav) => panel.openResource({document:doc}, nav),
        })})});
      const edit = PortalLineageWorkbenchPreviewEditing;
      window.editing = edit.createPreviewEditing({...deps(edit), ...shared});
      window.doc = (path, reference = {}) => ({path, kind:'text', content:'one\ntwo\nthree', ...reference});
      window.position = () => box.querySelector('[aria-current="location"]')?.dataset.previewLine || null;
      window.current = doc('a.txt');
    });
    for (const [reference, expected] of [
      [{lineStart:2, locator:'file#L1'}, '2'], [{line:'3'}, '3'], [{locator:'file#L2'}, '2'],
      [{locator:'file:1'}, '1'], [{line:-1}, null], [{line:1.5}, null], [{line:'bad'}, null], [{line:true}, null], [{line:4}, null],
    ]) {
      for (const host of ['workspace', 'lineage']) {
        const result = await page.evaluate(async ({reference, host}) => {
          scrolls.length = 0;
          current = doc('a.txt', reference);
          if (host === 'workspace') await panel.openResource({document:doc('a.txt'), request:reference});
          else await rendering.paintPreview(current);
          return [position(), [...scrolls], document.activeElement?.dataset.previewLine || null];
        }, {reference, host});
        assert.deepEqual(result, [expected, expected ? [expected] : [], host === 'lineage' ? expected : null], host);
      }
    }
    assert.equal(await page.evaluate(async () => {
      await panel.openResource({request:{load: async () => doc('loaded.txt', {line:2})}});
      return position();
    }), '2');
    const races = await page.evaluate(async () => {
      let resume;
      const unregister = PortalPreview.registerRenderer({
        id:'fixture-delayed', priority:9999, accepts: doc => doc.path === 'slow.txt',
        render: () => ({promise: new Promise(resolve => { resume = resolve; })}),
      });
      let lateCalls = 0;
      const late = () => rendering.paintPreview(current = doc('slow.txt', {line:1}), {afterRender: () => lateCalls++});
      const replaced = late();
      await rendering.paintPreview(current = doc('b.txt', {line:3}));
      resume();
      await replaced;
      const selected = position();
      scrolls.length = 0;
      await rendering.paintPreview(current, {preserveScroll:true});
      const closed = late();
      panel.clearPreview();
      current = null;
      resume();
      await closed;
      unregister();
      return {selected, closed:position(), scrolls, lateCalls};
    });
    assert.deepEqual(races, {selected:'3', closed:null, scrolls:[], lateCalls:0});
    const editorLines = await page.evaluate(async () => {
      const engine = await PortalCodeEditor.loadMonaco();
      const create = engine.editor.create.bind(engine.editor);
      let instance;
      engine.editor.create = (...args) => (instance = create(...args));
      try {
        const lines = [];
        for (const locator of ['file#L2', 'file#L30', 'invalid']) {
          current = doc('edit.txt', {locator});
          await editing.renderPreviewEditor();
          lines.push(instance.getPosition().lineNumber);
        }
        current = doc('old.txt', {line:2});
        const pending = editing.renderPreviewEditor();
        current = doc('new.txt', {line:3});
        await pending;
        lines.push(engine.editor.getModels().length);
        return lines;
      } finally {
        editing.destroyPreviewCodeEditor();
        engine.editor.create = create;
      }
    });
    assert.deepEqual(editorLines, [2, 1, 1, 0]);
    assert.deepEqual(errors, []);
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
