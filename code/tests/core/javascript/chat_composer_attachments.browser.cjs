'use strict';
const { staticPath: fixtureStaticPath } = require("../../support/frontend_fixture_paths.cjs");

const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const http = require('node:http');
const { chatWorkspaceScripts } = require('./chat_workspace_modules.cjs');
const { pageScript } = require('./chat_workspace_bundle.cjs');
const { portalWorkbenchScripts } = require('./portal_workbench_scripts.cjs');
const repo = path.resolve(__dirname, '../../..');
const { chromium } = require(path.resolve(__dirname, "../../../management_portal/features/test_framework/tau_runtime/node_modules/playwright"));
const { routeScript } = JSON.parse(fs.readFileSync(0, 'utf8'));
const modules = ['portal_state.js', 'portal_page_state.js', 'portal_text.js', 'portal_i18n.js',
  'portal_ui_primitives.js', 'portal_ui.js', 'portal_overlay.js', 'portal_preview_contract.js',
  'portal_resource_chips.js', 'portal_file_links.js', 'portal_image_editor.js', 'portal_editor_open_service.js',
  'portal_command_registry.js', 'portal_workbench_context.js', ...portalWorkbenchScripts(),
  'resident_protocol.js', ...chatWorkspaceScripts()];
const styles = ['portal_themes.css', 'portal_design_system.css', 'lineage_workbench.css', 'portal_components.css',
  'portal_components_markdown.css', 'portal_components_chat_frame.css', 'portal_components_messages.css',
  'portal_components_composer.css', 'portal_components_queue.css', 'portal_components_conversation.css'];
const output = process.env.SCREENSHOT_DIR;
if (output) fs.mkdirSync(output, { recursive: true });
(async () => {
  const server = http.createServer((request, response) => {
    const name = new URL(request.url, 'http://fixture').pathname.slice(1);
    let body, type = 'text/javascript';
    if (!name) {
      type = 'text/html';
      body = '<!doctype html><html lang="zh-CN" data-portal-theme="light"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
        + styles.map(n => `<link rel="stylesheet" href="/${n}">`).join('')
        + '<style>html,body{margin:0;background:var(--panel);color:var(--text)}#chat{height:500px;width:100%;max-width:880px;margin:auto}</style><main id="chat"></main>'
        + '<script src="/routes.js"></script>' + modules.map(n => `<script src="/${n}"></script>`).join('');
    } else if (name === 'routes.js') body = routeScript;
    else if (modules.includes(name) || styles.includes(name)) {
      body = name.endsWith('.css') ? fs.readFileSync(fixtureStaticPath(name)) : pageScript(name);
      if (name.endsWith('.css')) type = 'text/css';
    }
    response.writeHead(body === undefined ? 404 : 200, { 'Content-Type': type });
    response.end(body ?? 'unexpected request');
  });
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
  const origin = 'http://127.0.0.1:' + server.address().port;
  let browser;
  const result = { boundary: 'Native component with fixture uploads and preview callback; no real business data or User TAU.', checks: [], errors: [] };
  try {
    browser = await chromium.launch({ headless: true });
    const context = await browser.newContext({ viewport: { width: 1000, height: 680 }, hasTouch: true });
    const page = await context.newPage();
    page.on('pageerror', error => result.errors.push(error.message));
    await page.route('**/*', route => route.request().url().startsWith(origin + '/') ? route.continue() : route.abort());
    await page.goto(origin);
    await page.evaluate(() => {
      window.PortalIdentity = { username: () => 'attachment-fixture' };
      window.opened = []; window.deleted = []; window.sent = [];
      window.PortalPreview = { request: request => opened.push(request) };
      window.workspace = PortalChatWorkspace.createWorkspace({
        root: document.getElementById('chat'), id: 'attachment-presentation', refs: false,
        contract: { schema: 'portal.chat_workspace.v3', messages: [], composer: { can_send: true, can_attach: true, queue: { items: [] } } },
        uploadAttachment: (file, context) => new Promise((resolve, reject) => { window.upload = { resolve, reject, id: context.item.id }; }),
        deleteAttachment: item => { deleted.push(item.upload_id); return Promise.resolve({ deleted: true }); },
        onSend: payload => sent.push(payload),
      });
      window.adding = workspace.addFiles([new File([new Uint8Array(1536)], 'hdl.zip', { type: 'application/zip' })]);
    });
    const tray = page.locator('.composerImageTray .composerImageChip');
    const inline = page.locator('.composerInput .composerImageRef');
    assert.equal(await tray.count(), 1); assert.equal(await inline.count(), 1);
    await page.evaluate(() => workspace.updateAttachment(upload.id, { progress: 37 }));
    assert.match(await tray.locator('.composerImagePath').textContent(), /37%/);
    await page.evaluate(async () => { upload.reject(new Error('上传失败，请重试')); await adding; });
    await tray.locator('[data-retry-portal-composer-attachment]').click();
    await page.evaluate(async () => {
      upload.resolve({ upload_id: 'upload_aaaaaaaaaaaaaaaaaaaaaaaa', path: '/api/uploads/upload_aaaaaaaaaaaaaaaaaaaaaaaa', filename: 'hdl.zip', content_type: 'application/zip', size: 1536 });
      await new Promise(resolve => setTimeout(resolve, 0));
    });
    assert.equal(await tray.locator('.composerImagePath').textContent(), 'ZIP · 1.5 KB');
    assert.equal((await tray.textContent()).split('hdl.zip').length - 1, 1);
    assert.ok(!(await tray.textContent()).includes('/api/'));
    assert.equal(await tray.locator('[data-portal-icon="file"] svg').count(), 1);
    assert.equal(await inline.locator('[data-portal-icon="file"] svg').count(), 1);
    result.checks.push('two intentional representations; one name per item, native icons, readable status and size');
    await tray.locator('[data-portal-file-path]').click();
    await inline.locator('[data-portal-file-path]').focus();
    await page.keyboard.press('Enter');
    const opened = await page.evaluate(() => opened);
    assert.equal(opened.length, 2);
    assert.ok(opened.every(r => r.file_reference?.upload_id === 'upload_aaaaaaaaaaaaaaaaaaaaaaaa'));
    result.checks.push('both file labels use the same native preview reference; mouse and keyboard open');
    const screenshot = async name => { if (output) await page.locator('#chat').screenshot({ path: path.join(output, name + '.png') }); };
    await screenshot('desktop');
    await page.evaluate(() => workspace.updateAttachment(upload.id, { name: '一个用于检查窄屏省略和图标间距的非常长的附件文件名-hdl.zip' }));
    await page.setViewportSize({ width: 390, height: 700 });
    await page.evaluate(() => document.documentElement.style.fontSize = '20px');
    const geometry = await tray.evaluate(n => {
      const icon = n.querySelector('.composerFileThumb').getBoundingClientRect();
      const title = n.querySelector('.composerImageName').getBoundingClientRect();
      const remove = n.querySelector('[data-remove-portal-composer-attachment]').getBoundingClientRect();
      return { fits: n.scrollWidth <= n.clientWidth + 1, separated: icon.right <= title.left && title.right <= remove.left, removeWidth: remove.width, removeHeight: remove.height };
    });
    assert.ok(geometry.fits && geometry.separated);
    assert.ok(geometry.removeWidth >= 44 && geometry.removeHeight >= 44);
    assert.ok(await inline.evaluate(n => n.scrollWidth <= n.clientWidth + 1));
    await screenshot('narrow-font20');
    await page.evaluate(() => document.documentElement.dataset.portalTheme = 'dark');
    await screenshot('narrow-dark');
    await inline.locator('[data-remove-portal-composer-attachment]').tap();
    assert.equal(await tray.count(), 0); assert.equal(await inline.count(), 0);
    assert.deepEqual(await page.evaluate(() => deleted), ['upload_aaaaaaaaaaaaaaaaaaaaaaaa']);
    result.checks.push('390px/font20/coarse pointer fits, filename ellipsis without overlap, native removal from inline clears both');
    await page.evaluate(() => {
      workspace.setAttachments(['a', 'b', 'c'].map((id, index) => ({
        id, kind: 'file', upload_id: `upload_${String(index + 1).repeat(12)}`,
        name: `${id}.txt`, content_type: 'text/plain',
      })));
      const input = document.querySelector('.composerInput');
      const [a, b, c] = input.querySelectorAll('[data-portal-composer-attachment-token]');
      input.replaceChildren(
        document.createTextNode('  compare '), b, document.createTextNode(' with '), a,
        document.createTextNode('\nthen '), c, document.createTextNode(' [[portal-file:a]]  '),
      );
      input.dispatchEvent(new Event('input', { bubbles: true }));
      input.focus();
    });
    await page.keyboard.press('Control+Enter');
    const messages = await page.evaluate(() => sent);
    assert.equal(messages.length, 1);
    const parts = messages[0].content_parts;
    assert.deepEqual(parts.filter(part => part.type === 'file').map(part => part.name), ['b.txt', 'a.txt', 'c.txt']);
    assert.deepEqual(parts.filter(part => part.type === 'text').map(part => part.text), ['  compare ', ' with ', '\nthen ', ' [[portal-file:a]]  ']);
    assert.equal(messages[0].attachments.length, 3);
    result.checks.push('keyboard send preserves DOM file order and whitespace; literal draft syntax stays text, three files produce exactly three parts');
    // Existing stored drafts can still reconstruct the same ordered nodes.
    const restored = await page.evaluate(() => {
      const attachments = workspace.attachments();
      workspace.setDraftText('before [[portal-file:c]] between [[portal-file:a]] after', attachments.filter(item => item.id !== 'b'));
      return workspace.payload().content_parts;
    });
    assert.deepEqual(restored.filter(part => part.type === 'file').map(part => part.name), ['c.txt', 'a.txt']);
    assert.deepEqual(restored.filter(part => part.type === 'text').map(part => part.text), ['before ', ' between ', ' after']);
    result.checks.push('legacy persisted draft tokens restore at the compatibility boundary and send as ordered parts');
    const deliveries = await page.evaluate(async () => {
      const root = document.body.appendChild(document.createElement('section'));
      const messages = [];
      window.PortalResidentProtocol = {
        ...PortalResidentProtocol,
        sendInput: async ({message}) => {
          messages.push(message.content_parts);
          return {message_id: message.message_id};
        },
      };
      const panel = PortalChatWorkspace.panelPackage.create({
        root, id: 'attachments-only', autoLoad: false, target: {resident_id: 'resident_fixture'},
      });
      panel.workspace.applyContract({
        schema: 'portal.chat_workspace.v3', messages: [],
        composer: { can_send: true, can_attach: true, queue: { items: [] } },
      });
      const files = ['a', 'b', 'c', 'd'].map(id => ({
        id, kind: 'file', name: id + '.pdf', content_type: 'application/pdf', upload_id: 'upload_' + id.repeat(24),
      }));
      panel.workspace.setDraftText(files.map(file => '[[portal-file:' + file.id + ']]').join(''), files);
      await panel.send();
      await panel.send();
      await panel.send({content_parts: [{type: 'image', upload_id: files[0].upload_id, name: 'a.png'}]});
      panel.workspace.setDraftText('文件附件：a.pdf[[portal-file:a]]', files.slice(0, 1));
      await panel.send();
      panel.destroy();
      return messages;
    });
    assert.equal(deliveries.length, 3, 'send attachments alone but reject an empty draft');
    assert.deepEqual(deliveries[0].map(part => part.type), ['file', 'file', 'file', 'file']);
    assert.deepEqual(deliveries[0].map(part => part.name), ['a.pdf', 'b.pdf', 'c.pdf', 'd.pdf']);
    assert.deepEqual(deliveries[1].map(part => part.type), ['image']);
    assert.deepEqual(deliveries[2].filter(part => part.type === 'text'), [{type: 'text', text: '文件附件：a.pdf'}]);
    await page.evaluate(content_parts => {
      workspace.setMessages([PortalChatWorkspace.residentProtocolMessageToWorkspace({
        message_id: 'only-pdfs', role: 'user', author_id: 'attachment-fixture', content_parts,
      })]);
    }, deliveries[0]);
    const bubble = page.locator('#chat .messageContent');
    const cards = bubble.locator('[data-message-attachment-path]');
    assert.deepEqual(await cards.evaluateAll(nodes => nodes.map(node => node.title)), ['a.pdf', 'b.pdf', 'c.pdf', 'd.pdf']);
    assert.equal(await bubble.evaluate(node => {
      const body = node.cloneNode(true);
      body.querySelectorAll('[data-message-attachment-path]').forEach(card => card.remove());
      return body.textContent.trim();
    }), '', 'the PDF cards are the whole message');
    result.checks.push('Resident submissions carry only the ordered attachments and the text the sender entered');
    assert.deepEqual(result.errors, []);
    result.geometry = geometry; result.status = 'passed';
  } catch (error) {
    result.status = 'failed'; result.failure = String(error); process.exitCode = 1;
  } finally {
    if (browser) await browser.close();
    await new Promise(resolve => server.close(resolve));
    if (output) fs.writeFileSync(path.join(output, 'result.json'), JSON.stringify(result, null, 2));
    console.log(JSON.stringify(result));
  }
})();
