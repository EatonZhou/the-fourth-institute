'use strict';
// Exercise the reading fold owner through real layout and the native module graph.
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
        + '<style>body{display:flex;margin:0}section{height:650px;min-width:0}#first{width:65vw}#second{width:35vw}</style>'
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
      window.workspaces = {};
      window.message = (id, n) => ({ id, role: 'assistant', content: 'reader '.repeat(85), created_at: `2026-11-30T12:00:0${n}Z` });
      window.messages = [message('shared-old', 1), { id: 'human', role: 'user', content: 'next', created_at: '2026-11-30T12:00:02Z' }, message('shared-new', 3)];
      window.mount = id => workspaces[id] = Workspace.createWorkspace({
        root: document.getElementById(id), id, historyScope: () => id,
        refs: false, can_attach: false, renderMarkdown: text => '<p>' + text + '</p>',
        contract: { schema: 'portal.chat_workspace.v3', messages: [], composer: { can_send: true } },
      });
      mount('first'); mount('second');
      workspaces.first.setMessages(messages);
      workspaces.second.setMessages(messages);
    });
    const body = (id, key) => page.locator(`#${id} [data-message-key="${key}"] .messageContent[data-message-fold]`);
    const toggle = (id, key) => page.locator(`#${id} [data-message-fold-toggle="${key}"]`);
    await page.waitForFunction(() => [...document.querySelectorAll('[data-message-fold]')].every(node => node.dataset.messageFoldSize));
    assert.equal(await body('first', 'shared-old').getAttribute('data-message-fold-size'), 'short');
    assert.equal(await body('second', 'shared-old').getAttribute('data-message-fold-size'), 'long');
    assert.equal(await body('first', 'shared-old').getAttribute('data-message-fold'), 'collapsed');
    assert.equal(await body('second', 'shared-new').getAttribute('data-message-fold'), 'expanded');
    await toggle('second', 'shared-old').click();
    assert.equal(await body('first', 'shared-old').getAttribute('data-message-fold'), 'expanded');
    assert.equal(await body('second', 'shared-old').getAttribute('data-message-fold'), 'expanded');
    assert.equal(await body('first', 'shared-old').getAttribute('data-message-fold-size'), 'short');
    console.log('PASS native folding shares choices by identity while actual wide/narrow measurements stay independent');

    await page.evaluate(() => workspaces.second.setMessages([...messages], { force: true }));
    assert.equal(await body('second', 'shared-old').getAttribute('data-message-fold'), 'expanded');
    const standalone = await page.evaluate(() => {
      const template = document.createElement('template');
      template.innerHTML = Workspace.messageListHtml(messages, { renderMarkdown: text => '<p>'+text+'</p>' });
      return template.content.querySelector('[data-message-key="shared-old"] [data-message-fold]').dataset.messageFold;
    });
    assert.equal(standalone, 'expanded');
    await page.evaluate(() => {
      workspaces.first.destroy();
      document.getElementById('first').replaceChildren();
      mount('first'); workspaces.first.setMessages(messages);
    });
    assert.equal(await body('first', 'shared-old').getAttribute('data-message-fold'), 'expanded');
    assert.equal(await body('first', 'shared-old').getAttribute('data-message-fold-size'), 'short');
    console.log('PASS force rendering, public messageListHtml and remount preserve the same page choice');

    await page.evaluate(() => {
      window.runtimeMessages = [message('runtime-a', 4), message('runtime-b', 5)];
      workspaces.first.setMessages(runtimeMessages, { runtimeLive: true });
      workspaces.second.setMessages(runtimeMessages, { runtimeLive: false });
    });
    assert.equal(await body('first', 'runtime-a').getAttribute('data-message-fold'), 'expanded');
    assert.equal(await body('second', 'runtime-a').getAttribute('data-message-fold'), 'collapsed');
    await page.evaluate(() => workspaces.first.setRuntime([], false));
    assert.equal(await body('first', 'runtime-a').getAttribute('data-message-fold'), 'collapsed');
    assert.equal(await body('first', 'runtime-b').getAttribute('data-message-fold'), 'expanded');
    console.log('PASS runtime defaults are view-local and settle through the fold owner when the turn ends');

    await page.evaluate(() => {
      workspaces.first.setMessages(messages);
      document.getElementById('first').style.width = '310px';
    });
    await page.waitForFunction(() => document.querySelector('#first [data-message-key="shared-old"] [data-message-fold]').dataset.messageFoldSize === 'long');
    assert.equal(await body('first', 'shared-old').getAttribute('data-message-fold'), 'expanded');
    if (process.env.SCREENSHOT_DIR) {
      fs.mkdirSync(process.env.SCREENSHOT_DIR, { recursive: true });
      await page.screenshot({ path: path.join(process.env.SCREENSHOT_DIR, 'reading-folds-native.png') });
    }
    await page.evaluate(() => {
      for (const [id, view] of Object.entries(workspaces)) {
        view.setMessages([message('same', 1), message(id, 2)]);
      }
    });
    const group = id => page.locator('#' + id + ' [data-portal-agent-group-toggle]').first();
    await group('first').click();
    assert.equal(await group('first').getAttribute('aria-expanded'), 'false');
    assert.equal(await group('second').getAttribute('aria-expanded'), 'true');
    await page.evaluate(() => {
      workspaces.second.followLatest();
      workspaces.first.restoreReadingPosition({ followTail: false, scrollTop: 0 });
    });
    assert.deepEqual(await page.evaluate(() => Object.values(workspaces).map(view => ({
      follows: view.els.messages.classList.contains('is-following-tail'),
      keys: view.messages().map(item => item.id),
    }))), [{ follows: false, keys: ['same', 'first'] }, { follows: true, keys: ['same', 'second'] }]);
    await page.evaluate(() => {
      mount('first');
      workspaces.first.setMessages([message('same', 1), message('fresh', 2)]);
    });
    assert.equal(await group('first').getAttribute('aria-expanded'), 'true');
    assert.equal(await page.locator('#first .is-following-tail').count(), 1);
    assert.deepEqual(await page.evaluate(() => workspaces.second.messages().map(item => item.id)), ['same', 'second']);
    await page.evaluate(() => {
      for (const view of Object.values(workspaces)) {
        view.setMessages(['head','tail'].map((id, n) => ({
          ...message(id, n), family_reply: {request_message_id:'work',resident_id:'reader'}
        })));
      }
    });
    const work = id => page.locator('#' + id + ' [data-portal-work-group-toggle="work"]');
    await work('first').click();
    assert.equal(await work('first').getAttribute('aria-expanded'), 'false');
    assert.equal(await work('second').getAttribute('aria-expanded'), 'true');
    assert.equal(await page.evaluate(() => workspaces.first.revealMessage('tail')), true);
    assert.equal(await work('first').getAttribute('aria-expanded'), 'true');
    console.log('PASS independent message lists, group choices and tail intent across panels and remount');
    assert.deepEqual(errors, []);
    await page.evaluate(() => { workspaces.first.destroy(); workspaces.second.destroy(); });
    console.log('PASS real ResizeObserver remeasures the view without discarding the reader choice; no page errors');
  } finally {
    await browser?.close();
    server.closeAllConnections();
    await new Promise(resolve => server.close(resolve));
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
