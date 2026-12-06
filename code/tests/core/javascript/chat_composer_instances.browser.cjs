'use strict';
// Exercise the native module graph with two simultaneously mounted composers.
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
      window.searches = [];
      window.removed = [];
      window.workspaces = {};
      window.mount = id => workspaces[id] = Workspace.createWorkspace({
        root: document.getElementById(id), id, refs: false,
        historyScope: () => id, draftOwner: 'composer-fixture', draftNamespace: 'two-instances',
        mentionCandidates: query => new Promise(resolve => searches.push({ id, query, resolve })),
        uploadAttachment: file => Promise.resolve({ upload_id: 'upload_111111111111', name: file.name, content_type: file.type }),
        deleteAttachment: item => { removed.push({ id, upload_id: item.upload_id }); return Promise.resolve({ deleted: true }); },
        contract: { schema: 'portal.chat_workspace.v3', messages: [], composer: {
          can_send: true, queue: { items: [] },
          slash_commands: [{ command: '/one', title: 'One' }, { command: '/two', title: 'Two' }],
        } },
      });
      mount('first'); mount('second');
    });
    const first = page.locator('#first .composerInput');
    const second = page.locator('#second .composerInput');
    await first.fill('/');
    await first.press('ArrowDown');
    await first.press('Tab');
    assert.equal(await page.evaluate(() => workspaces.first.payload().text), '/two');
    await second.fill('/');
    await second.press('Tab');
    assert.equal(await page.evaluate(() => workspaces.second.payload().text), '/one');
    console.log('PASS native modules: slash selection is local to each composer');

    await first.fill('first draft');
    await page.evaluate(() => workspaces.first.addFiles([new File(['hello'], 'first.txt', { type: 'text/plain' })]));
    await first.press('Control+z');
    assert.equal(await page.locator('#first [data-portal-composer-attachment-token]').count(), 0);
    assert.equal(await page.evaluate(() => workspaces.second.payload().text), '/one');
    // Native undo may coalesce earlier text edits with insertHTML. Start the
    // saved draft after undo, independently of Chromium's undo granularity.
    await first.fill('first draft');
    await second.fill('second draft');
    await page.evaluate(() => {
      workspaces.first.setAttachments([{ id: 'file-first', kind: 'file', upload_id: 'upload_111111111111', name: 'first.txt', content_type: 'text/plain' }]);
      workspaces.first.destroy();
      document.getElementById('first').replaceChildren();
      mount('first');
    });
    assert.equal(await page.evaluate(() => workspaces.first.payload().plainText), 'first draft');
    assert.equal(await page.locator('#first [data-portal-composer-attachment-token]').count(), 1);
    assert.equal(await page.evaluate(() => workspaces.second.payload().text), 'second draft');
    console.log('PASS undo and draft/attachment restoration leave the other composer untouched');

    await page.evaluate(() => workspaces.first.clear());
    await first.click();
    await first.pressSequentially('@');
    await page.waitForFunction(() => searches.some(s => s.id === 'first'));
    await page.evaluate(() => workspaces.second.clear());
    await second.click();
    await second.pressSequentially('@');
    await page.waitForFunction(() => searches.some(s => s.id === 'second'));
    await page.evaluate(() => {
      workspaces.first.destroy();
      document.getElementById('first').replaceChildren();
      searches.find(s => s.id === 'first').resolve([{ value: 'resident_aaaaaaaaaaaa', title: 'Late first' }]);
      searches.find(s => s.id === 'second').resolve([{ value: 'resident_bbbbbbbbbbbb', title: 'Second candidate' }]);
    });
    await page.locator('#second .composerMentionItem').waitFor();
    assert.equal(await page.locator('#first .composerMentionItem').count(), 0);
    assert.match(await page.locator('#second .composerMentionItem').innerText(), /Second candidate/);
    await second.press('Enter');
    assert.match(await page.evaluate(() => workspaces.second.payload().text), /resident_bbbbbbbbbbbb/);
    assert.equal(await page.locator('#second [data-mention-value]').count(), 1);
    assert.ok(await page.evaluate(() => removed.length > 0 && removed.every(item => item.id === 'first')));
    assert.deepEqual(errors, []);
    console.log('PASS destroying one composer cancels its late results while the other accepts its mention');
    if (process.env.SCREENSHOT_DIR) {
      fs.mkdirSync(process.env.SCREENSHOT_DIR, { recursive: true });
      await page.screenshot({ path: path.join(process.env.SCREENSHOT_DIR, 'composer-instances.png') });
    }
    await page.evaluate(() => workspaces.second.destroy());
  } finally {
    await browser?.close();
    server.closeAllConnections();
    await new Promise(resolve => server.close(resolve));
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
