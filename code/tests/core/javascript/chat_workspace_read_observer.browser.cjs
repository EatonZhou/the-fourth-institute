'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const http = require('node:http');
const { chromium } = require(process.env.PORTAL_PLAYWRIGHT_MODULE || path.resolve(__dirname,
  '../../../management_portal/features/test_framework/tau_runtime/node_modules/playwright'));
const { build } = require(process.env.PORTAL_ESBUILD_MODULE || path.resolve(__dirname,
  '../../../management_portal/workbench_projections/development_app/node_modules/esbuild'));
const repo = path.resolve(__dirname, '../../..');
const staticRoot = path.join(repo, 'management_portal/static');
const evidence = process.env.G4_EVIDENCE_DIR;
const results = [], errors = [];
let browser, server;

(async () => {
  const modulePath = './management_portal/static/chat_workspace_read_observer.mjs';
  const bundle = await build({ stdin: { contents: `import observer from '${modulePath}'; export const ResidentReadObserver = observer.ResidentReadObserver;`,
    resolveDir: repo, sourcefile: 'read-observer-consumer.mjs' }, bundle: true, minify: true,
    treeShaking: true, format: 'esm', platform: 'browser', write: false, metafile: true });
  // Keep pruning metadata as a build audit, separate from browser behavior assertions.
  const unused = await build({ stdin: { contents: `import observer from '${modulePath}'; export const sentinel = 1;`,
    resolveDir: repo, sourcefile: 'unused-observer.mjs' }, bundle: true, minify: true,
    treeShaking: true, format: 'esm', platform: 'browser', write: false, metafile: true });
  server = http.createServer((req, res) => {
    const name = new URL(req.url, 'http://fixture').pathname;
    if (name === '/bundle.mjs') { res.setHeader('Content-Type', 'text/javascript'); res.end(bundle.outputFiles[0].text); return; }
    if (['/chat_workspace_read_observer.js', '/chat_workspace_read_observer.mjs'].includes(name)) {
      res.setHeader('Content-Type', 'text/javascript'); res.end(fs.readFileSync(path.join(staticRoot, name.slice(1)))); return;
    }
    if (name !== '/') { res.writeHead(404).end(); return; }
    res.setHeader('Content-Type', 'text/html');
    res.end('<!doctype html><meta charset="utf-8"><title>Chat read observer</title><style>body{font:18px sans-serif;margin:32px}#messages{padding:24px;background:#e8f1ff;min-height:80px}</style><h1>Chat read observer</h1><section id="host"><div id="messages">Visible conversation</div></section>');
  });
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
  const origin = `http://127.0.0.1:${server.address().port}`;
  browser = await chromium.launch({ headless: true });
  for (const mode of ['module', 'classic', 'bundle']) {
    const page = await browser.newPage({ viewport: { width: 900, height: 650 } });
    page.on('pageerror', e => errors.push({ mode, message: e.message }));
    await page.route('**/*', route => route.request().url().startsWith(origin + '/') ? route.continue() : route.abort());
    await page.goto(origin);
    if (mode === 'classic') await page.addScriptTag({ url: origin + '/chat_workspace_read_observer.js' });
    await page.evaluate(async mode => {
      const api = mode === 'classic' ? window.PortalChatWorkspaceReadObserver
        : mode === 'bundle' ? await import('/bundle.mjs') : (await import('/chat_workspace_read_observer.mjs')).default;
      window.receipts = []; window.listeners = new Set(); window.answer = 'success';
      window.actor = 'reader'; window.resident = 'resident_example'; window.loading = false;
      window.presentReceipt = true; window.entry = undefined;
      window.PortalIdentity = { username: () => actor };
      window.PortalConversationStore = {
        subscribe(fn) { listeners.add(fn); return () => listeners.delete(fn); },
        entry: () => entry,
        observeResidentRead(request) {
          receipts.push({ ...request, at: performance.now() });
          if (answer === 'pending') return new Promise((resolve, reject) => { window.resolveReceipt = resolve; window.rejectReceipt = reject; });
          if (answer === 'reject') { answer = 'success'; return Promise.reject(new Error('offline fixture')); }
          if (answer === 'null') { answer = 'success'; return Promise.resolve(null); }
          return Promise.resolve({ item: { read_revision: 1 } });
        },
      };
      window.panel = { presented: true, target: () => ({ resident_id: resident }), pendingProtocol: null,
        conversationView: () => ({ readReceipt: () => presentReceipt }),
        workspace: { els: { messages: document.querySelector('#messages') }, isLoading: () => loading } };
      window.observer = new api.ResidentReadObserver(panel);
      window.show = cursor => observer.update({ cursor, viewer_state: { unread: true } });
      window.settle = async () => { for (let n = 0; n < 3; n++) await new Promise(requestAnimationFrame); };
    }, mode);
    const count = () => page.evaluate(() => receipts.length);
    const act = async fn => { await page.evaluate(fn); await page.evaluate(() => settle()); };
    const record = async label => results.push({ mode, label, receipts: await count() });

    await act(() => { show(1); show(1); show(1); });
    assert.equal(await count(), 1);
    await act(() => { show(1); listeners.forEach(fn => fn()); });
    assert.equal(await count(), 1);
    await record('visible frame batching and same-presentation deduplication');
    for (const style of ['display:none', 'visibility:hidden', 'opacity:0']) {
      await act(() => { document.querySelector('#host').style.cssText = ''; });
      const before = await count();
      await page.evaluate(style => { document.querySelector('#host').style.cssText = style; show(++window.cursor || (window.cursor = 2)); }, style);
      await page.evaluate(() => settle());
      assert.equal(await count(), before, style);
      assert.equal(await page.evaluate(() => panel.workspace.els.messages.checkVisibility({ checkOpacity: true, checkVisibilityCSS: true })), false);
      await act(() => { document.querySelector('#host').style.cssText = ''; window.dispatchEvent(new Event('focus')); });
      assert.equal(await count(), before + 1);
    }
    await record('native CSS visibility gates receipts; showing resumes');
    for (const gate of ['presented', 'loading', 'view', 'protocol', 'detached', 'target', 'identity']) {
      const before = await count();
      await page.evaluate(gate => {
        if (gate === 'presented') panel.presented = false;
        if (gate === 'loading') loading = true;
        if (gate === 'view') presentReceipt = false;
        if (gate === 'protocol') panel.pendingProtocol = {};
        if (gate === 'detached') panel.workspace.els.messages.remove();
        if (gate === 'identity') actor = '';
        show(++cursor);
        if (gate === 'target') resident = 'resident_other';
      }, gate);
      await page.evaluate(() => settle());
      assert.equal(await count(), before, gate);
      await act(() => {
        panel.presented = true; loading = false; presentReceipt = true; panel.pendingProtocol = null;
        actor = 'reader'; resident = 'resident_example'; document.querySelector('#host').append(panel.workspace.els.messages);
        show(cursor);
      });
      assert.equal(await count(), before + 1);
    }
    await record('panel, loading, view, protocol, disconnected DOM, target and actor gates');
    const beforePending = await count();
    await act(() => { answer = 'pending'; show(++cursor); });
    await act(() => show(++cursor));
    assert.equal(await count(), beforePending + 1);
    await act(() => { answer = 'success'; resolveReceipt({ item: { read_revision: 1 } }); });
    assert.equal(await count(), beforePending + 2);
    await record('new unread presentation waits for in-flight receipt');
    const beforeRetry = await count();
    await act(() => { answer = 'null'; show(++cursor); });
    assert.equal(await count(), beforeRetry + 1);
    await page.waitForFunction(n => receipts.length === n, beforeRetry + 2, { timeout: 8000 });
    const delay = await page.evaluate(() => receipts.at(-1).at - receipts.at(-2).at);
    assert.ok(delay >= 4900, `real retry delay ${delay}`);
    await record('refused receipt retries after real five-second timer');
    const beforeFocus = await count();
    await act(() => { answer = 'reject'; show(++cursor); });
    assert.equal(await count(), beforeFocus + 1);
    await act(() => window.dispatchEvent(new Event('focus')));
    assert.equal(await count(), beforeFocus + 2);
    await record('rejection resumes immediately on focus');
    // Real DOM removals/resize notifications must remain harmless after destruction.
    await act(() => { answer = 'pending'; show(++cursor); });
    const beforeDestroy = await count();
    await act(() => { observer.destroy(); resolveReceipt(null); show(++cursor);
      document.dispatchEvent(new Event('visibilitychange')); window.dispatchEvent(new Event('focus'));
      panel.workspace.els.messages.style.height = '170px'; });
    assert.equal(await count(), beforeDestroy);
    assert.deepEqual(await page.evaluate(() => ({ listeners: listeners.size, timer: observer.retryTimer })), { listeners: 0, timer: 0 });
    await record('destroyed observer releases listeners and ignores late null reply');
    if (evidence) { fs.mkdirSync(evidence, { recursive: true }); await page.screenshot({ path: path.join(evidence, `${mode}.png`) }); }
    await page.close();
  }
  assert.deepEqual(errors, []);
  const report = { status: 'passed', browser: browser.version(), results, errors,
    pruning: { used: bundle.metafile, unused: unused.metafile },
    boundary: 'Local HTTP fixture using actual observer module and generated bridge; native Chromium DOM/RAF/ResizeObserver/CSS visibility, real retry timer; store is isolated, no live Portal writes. Background-tab visibility is covered by the existing jsdom case, not claimed as native tab coverage.' };
  if (evidence) fs.writeFileSync(path.join(evidence, 'report.json'), JSON.stringify(report, null, 2));
  console.log(JSON.stringify(report));
})().catch(error => { console.error(error); process.exitCode = 1; })
  .finally(async () => { if (browser) await browser.close(); if (server) await new Promise(resolve => server.close(resolve)); });
