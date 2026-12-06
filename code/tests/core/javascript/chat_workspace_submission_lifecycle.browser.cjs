'use strict';
// Exercise draft ownership and asynchronous submission lifetimes in the native module graph.
// Upload and directory transports are controlled; editing uses the real DOM.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const http = require('node:http');
const { staticPath, isStaticPath } = require('../../support/frontend_fixture_paths.cjs');
const { portalWorkbenchScripts } = require('./portal_workbench_scripts.cjs');
const { chromium } = require('../../../management_portal/features/test_framework/tau_runtime/node_modules/playwright');
const { routeScript } = JSON.parse(fs.readFileSync(0, 'utf8'));
const globals = ['portal_state.js', 'portal_page_state.js', 'portal_text.js', 'portal_i18n.js',
  'portal_ui_primitives.js', 'portal_ui.js', 'portal_overlay.js', 'portal_resource_chips.js',
  'portal_file_links.js', 'portal_image_editor.js', 'portal_editor_open_service.js',
  'portal_command_registry.js', 'portal_workbench_context.js', ...portalWorkbenchScripts(), 'resident_protocol.js'];
const styles = ['portal_themes.css', 'portal_design_system.css', 'portal_components.css',
  'portal_components_chat_frame.css', 'portal_components_messages.css', 'portal_components_composer.css',
  'portal_components_queue.css', 'portal_components_conversation.css'];

(async () => {
  const server = http.createServer((request, response) => {
    const name = new URL(request.url, 'http://fixture').pathname.slice(1);
    let body, type = 'text/javascript';
    if (!name) {
      type = 'text/html';
      body = '<!doctype html><html lang="zh-CN"><meta charset="utf-8">'
        + styles.map(n => `<link rel="stylesheet" href="/${n}">`).join('')
        + '<style>body{display:flex;margin:0}section{width:50vw;height:650px;min-width:0}</style>'
        + '<section id="first"></section><section id="second"></section><script src="/routes.js"></script>'
        + globals.map(n => `<script${n.endsWith('.mjs') ? ' type="module"' : ''} src="/${n}"></script>`).join('')
        + '<script type="module">import Workspace from "/portal_chat_workspace.mjs"; window.Workspace = Workspace;</script>';
    } else if (name === 'routes.js') body = routeScript;
    else {
      const file = staticPath(name);
      if (isStaticPath(file) && fs.statSync(file, { throwIfNoEntry: false })?.isFile()) {
        body = fs.readFileSync(file);
        if (name.endsWith('.css')) type = 'text/css';
      }
    }
    response.writeHead(body === undefined ? 404 : 200, { 'Content-Type': type });
    response.end(body ?? 'not found');
  });
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
  const origin = 'http://127.0.0.1:' + server.address().port;
  let browser;
  try {
    browser = await chromium.launch({ headless: true });
    const page = await browser.newPage({ viewport: { width: 1000, height: 720 } });
    const errors = [];
    page.on('pageerror', error => errors.push(error.message));
    await page.route('**/*', route => route.request().url().startsWith(origin + '/') ? route.continue() : route.abort());
    await page.goto(origin);
    await page.waitForFunction(() => window.Workspace);
    await page.evaluate(() => {
      window.scopes = { first: 'A', second: 'other' };
      window.workspaces = {};
      window.pending = {};
      window.callbacks = [];
      window.mount = id => workspaces[id] = Workspace.createWorkspace({
        root: document.getElementById(id), id, refs: false,
        historyScope: () => scopes[id], draftOwner: 'submission-fixture',
        draftNamespace: 'lifecycle', draftSaveDelay: 600_000,
        contract: { schema: 'portal.chat_workspace.v3', messages: [], composer: { can_send: true, queue: { items: [] } } },
      });
      window.startSend = (key, id = 'first', options = {}) => {
        const item = pending[key] = {};
        item.promise = workspaces[id].submit((payload, context) => {
          item.context = context;
          return new Promise((resolve, reject) => Object.assign(item, { resolve, reject }));
        }, { focus: false, ...options }).then(
          result => ({ ok: true, result }), error => ({ ok: false, error: error.message }),
        );
      };
      window.changeScope = (scope, id = 'first') => {
        scopes[id] = scope;
        workspaces[id].setComposer({ can_send: true, queue: { items: [] } });
      };
      window.readDraft = scope => Workspace.createDraftStore({ owner: 'submission-fixture', namespace: 'lifecycle' }).read(scope);
      mount('first'); mount('second');
    });
    const first = page.locator('#first .composerInput');
    const second = page.locator('#second .composerInput');
    await first.fill('failed draft A');
    await second.fill('independent draft');
    await page.evaluate(() => {
      startSend('away');
      changeScope('B');
    });
    await first.fill('new draft B');
    await page.evaluate(async () => {
      pending.away.reject(new Error('offline A'));
      await pending.away.promise;
    });
    assert.equal(await first.innerText(), 'new draft B');
    assert.equal(await second.innerText(), 'independent draft');
    await page.evaluate(() => changeScope('A'));
    assert.equal(await first.innerText(), 'failed draft A');
    await first.fill('edited recovered A');
    await page.evaluate(() => workspaces.first.confirmSubmittedMessages([pending.away.context.messageIdentity], 'A'));
    assert.equal(await first.innerText(), 'edited recovered A');
    await page.evaluate(() => workspaces.first.saveDraft());
    assert.equal(await page.evaluate(() => readDraft('A').text), 'edited recovered A');
    console.log('PASS scope switch keeps late failed send with A; B and the other instance stay unchanged; confirmation keeps new edits');

    await first.fill('older send');
    await page.evaluate(() => startSend('older'));
    await first.fill('newer send');
    await page.evaluate(() => startSend('newer'));
    await page.evaluate(async () => {
      pending.older.reject(new Error('old failure'));
      await pending.older.promise;
    });
    assert.equal(await first.innerText(), '');
    assert.equal(await page.evaluate(() => workspaces.first.els.send.disabled), true);
    await page.evaluate(async () => {
      pending.newer.reject(new Error('new failure'));
      await pending.newer.promise;
    });
    assert.equal(await first.innerText(), 'newer send');
    assert.equal(await page.evaluate(() => workspaces.first.els.send.disabled), false);
    await page.evaluate(() => workspaces.first.confirmSubmittedMessages([pending.newer.context.messageIdentity], 'A'));
    assert.equal(await first.innerText(), '');
    assert.equal(await page.evaluate(() => readDraft('A').text), '');
    console.log('PASS only the latest unchanged submission rolls back; confirmed unedited recovery is cleared');

    await first.fill('accepted message');
    await page.evaluate(() => startSend('accepted', 'first', {
      onSuccess: () => { throw new Error('render callback failed'); },
      onRollback: () => callbacks.push('rollback'),
      onSuccessError: () => callbacks.push('success-error'),
    }));
    await page.evaluate(async () => {
      pending.accepted.resolve({ accepted: true });
      await pending.accepted.promise;
    });
    assert.equal(await first.innerText(), '');
    assert.deepEqual(await page.evaluate(() => callbacks), ['success-error']);
    console.log('PASS a failing success callback does not restore an already accepted message');

    await first.fill('unmounted send');
    await page.evaluate(() => {
      startSend('unmounted', 'first', { focus: true });
      window.oldWorkspace = workspaces.first;
      oldWorkspace.destroy();
      document.getElementById('first').replaceChildren();
      mount('first');
    });
    await first.fill('replacement draft');
    await second.focus();
    await page.evaluate(async () => {
      pending.unmounted.reject(new Error('late failure'));
      await pending.unmounted.promise;
    });
    assert.equal(await first.innerText(), 'replacement draft');
    assert.equal(await page.evaluate(() => readDraft('A').text), 'replacement draft');
    assert.equal(await page.evaluate(() => document.activeElement.closest('section').id), 'second');
    const rejectedDestroyed = await page.evaluate(async () => {
      let called = false;
      try { await oldWorkspace.submit(() => { called = true; return Promise.resolve({}); }); }
      catch (error) { return { called, error: error.message }; }
    });
    assert.deepEqual(rejectedDestroyed, { called: false, error: 'Cannot submit a destroyed Chat Workspace' });
    console.log('PASS disposed submit cannot mutate or focus a replacement; newer unsaved draft survives the late failure');

    await page.evaluate(() => changeScope('C'));
    await first.fill('recover after disposal');
    await page.evaluate(() => {
      startSend('disposalRecovery');
      workspaces.first.destroy();
      document.getElementById('first').replaceChildren();
    });
    await page.evaluate(async () => {
      pending.disposalRecovery.reject(new Error('late offline'));
      await pending.disposalRecovery.promise;
      mount('first');
    });
    assert.equal(await first.innerText(), 'recover after disposal');
    await page.evaluate(() => {
      workspaces.first.confirmSubmittedMessages([pending.disposalRecovery.context.messageIdentity], 'C');
    });
    assert.equal(await first.innerText(), '');
    console.log('PASS a failed send after disposal is recovered on remount when no newer draft exists');

    await first.fill('optimistic send');
    await page.evaluate(() => startSend('optimistic', 'first', {
      optimistic: true, onRollback: () => callbacks.push('optimistic-rollback'),
    }));
    await page.evaluate(async () => {
      pending.optimistic.reject(new Error('optimistic failure'));
      await pending.optimistic.promise;
    });
    assert.equal(await first.innerText(), '');
    assert.deepEqual(await page.evaluate(() => callbacks), ['success-error', 'optimistic-rollback']);
    await first.fill('visible draft after verification');
    assert.deepEqual(errors, []);
    console.log('PASS optimistic host owns rollback; native graph has no page errors');
    if (process.env.SCREENSHOT_DIR) {
      fs.mkdirSync(process.env.SCREENSHOT_DIR, { recursive: true });
      await page.screenshot({ path: path.join(process.env.SCREENSHOT_DIR, 'submission-lifecycle.png') });
    }
    await page.evaluate(() => { workspaces.first.destroy(); workspaces.second.destroy(); });
  } finally {
    await browser?.close();
    server.closeAllConnections();
    await new Promise(resolve => server.close(resolve));
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
