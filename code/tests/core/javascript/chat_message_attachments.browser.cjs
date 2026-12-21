'use strict';
const { staticPath: fixtureStaticPath } = require("../../support/frontend_fixture_paths.cjs");

const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { chromium } = require("../../../management_portal/features/test_framework/tau_runtime/node_modules/playwright");
const { chatWorkspaceScripts } = require('./chat_workspace_modules.cjs');
const { portalWorkbenchScripts } = require('./portal_workbench_scripts.cjs');
const { pageScript } = require('./chat_workspace_bundle.cjs');
const { routeScript, projectedMessages = [], visual, visualPath } = JSON.parse(fs.readFileSync(0, 'utf8'));
const root = path.resolve(__dirname, '../../../management_portal/static');
(async () => {
  const browser = await chromium.launch({ headless: true });
  try {
    const page = await browser.newPage({ viewport: { width: 1100, height: 850 } });
    const errors = [];
    page.on('pageerror', error => errors.push(error.stack || error.message));
    await page.route('**/*', route => {
      const pathname = new URL(route.request().url()).pathname;
      if (pathname === '/') return route.fulfill({ contentType: 'text/html', body: '<!doctype html><main id="chat"></main>' });
      if (/^\/static\/[\w.-]+\.js$/.test(pathname)) {
        const file = fixtureStaticPath(path.basename(pathname));
        if (fs.existsSync(file)) return route.fulfill({ contentType: 'text/javascript', body: fs.readFileSync(file) });
      }
      return route.fulfill({ status: 404, contentType: 'application/json', body: '{"error":"not in fixture"}' });
    });
    await page.goto('http://attachments.test/');
    await page.addScriptTag({ content: routeScript });
    for (const name of ['portal_state.js', 'portal_page_state.js', 'portal_text.js', 'portal_i18n.js',
      'portal_ui_primitives.js', 'portal_ui.js', 'markdown.js', 'portal_overlay.js', 'portal_preview_contract.js',
      'portal_file_links.js', 'portal_resource_chips.js', 'portal_image_editor.js', 'portal_editor_open_service.js', 'portal_command_registry.js',
      'portal_workbench_context.js', ...portalWorkbenchScripts(), 'resident_protocol.js', ...chatWorkspaceScripts()]) {
      await page.addScriptTag({ content: pageScript(name) });
    }
    for (const name of ['portal_design_system', 'portal_components', 'portal_components_markdown',
      'portal_components_chat_frame', 'portal_components_messages', 'portal_components_composer']) {
      await page.addStyleTag({ path: fixtureStaticPath(name + '.css') });
    }
    await page.addStyleTag({ content: '#chat {height:800px} body {margin:0}' });
    await page.evaluate(() => {
      window.PortalIdentity = { username: () => 'viewer' };
      window.previews = [];
      window.workspace = PortalChatWorkspace.createWorkspace({ root: document.getElementById('chat'), id: 'files',
        refs: false, foldLongMessages: false, historyScope: () => 'attachment-test',
        onLinkPreview: request => previews.push(request),
      });
      window.media = ['paper.tex', 'figures.csv', 'notes.md'].map((name, i) => ({ type: 'file', kind: 'file', name,
        upload_id: 'upload_' + String(i + 1).repeat(24), source: '/uploads/upload_' + String(i + 1).repeat(24) + '/' + name,
        url: '/api/uploads/upload_' + String(i + 1).repeat(24),
      }));
      window.message = { id: 'uploaded', role: 'user', author_id: 'viewer',
        content: 'Here are the updated files.\n\n' + media.map(f => `[file: ${f.source}]`).join('\n\n') +
          '\n<attached_files>\n' + media.map(f => 'file: ' + f.url).join('\n') + '\n</attached_files>',
        input_media: media, context_refs: { attachments: media }, attachments: media,
      };
      workspace.setMessages([message]);
    });
    const chips = page.locator('.messageContent [data-message-attachment-path]');
    assert.equal(await chips.count(), 3, 'all projections describe just three attachments');
    assert.deepEqual(await chips.locator('.composerImageRefLabel').allTextContents(), ['paper.tex', 'figures.csv', 'notes.md']);
    const bounds = await chips.evaluateAll(nodes => nodes.map(n => { const r = n.getBoundingClientRect(); return { x: r.x, y: r.y }; }));
    assert.ok(bounds.every(b => Math.abs(b.y - bounds[0].y) < 2), 'adjacent file cards share a row instead of an L');
    assert.ok(bounds[0].x < bounds[1].x && bounds[1].x < bounds[2].x);
    await chips.first().click();
    assert.equal(await page.evaluate(() => previews.length), 1, 'file remains clickable');
    // Simulate a snapshot reload of exactly the same message.
    await page.evaluate(() => workspace.setMessages([JSON.parse(JSON.stringify(message))]));
    assert.equal(await chips.count(), 3);
    await page.setViewportSize({ width: 330, height: 850 });
    assert.equal(await chips.count(), 3);
    assert.ok(await page.locator('.messageBubble').evaluate(el => el.scrollWidth <= el.clientWidth + 1), 'narrow chat wraps without overflow');
    const narrow = await chips.evaluateAll(nodes => nodes.map(n => n.getBoundingClientRect().y));
    assert.ok(narrow[2] > narrow[0], 'cards wrap in a narrow column');
    await page.evaluate(() => {
      const extra = { ...media[0], upload_id: 'upload_' + '4'.repeat(24), url: '/api/uploads/upload_' + '4'.repeat(24), source: '/uploads/other/paper.tex' };
      workspace.setMessages([{ id: 'ranges', role: 'user', content: 'Before [file: ' + media[0].url + '] After\n\n' +
        '[引用: /repo/main.tex#L1-L2] [引用: /repo/main.tex#L4-L6]', input_media: [media[0], extra] }]);
    });
    assert.equal(await page.locator('[data-message-key="ranges"] [data-message-attachment-path]').count(), 4,
      'two same-named uploads and two distinct selections are not merged');
    assert.match(await page.locator('.messageContent').textContent(), /Before.*paper.tex.*After/s);
    // An attachment supplied only as metadata still gets one named card.
    await page.evaluate(() => workspace.setMessages([{ id: 'only', role: 'user', content: 'Metadata only', input_media: media }]));
    assert.equal(await page.locator('.messageAttachmentTray [data-message-attachment-path]').count(), 3);
    assert.deepEqual(await page.locator('.messageAttachmentTray .composerImageRefLabel').allTextContents(), ['paper.tex', 'figures.csv', 'notes.md']);
    await page.setViewportSize({ width: 1100, height: 850 });
    await page.evaluate(() => {
      const first = { type: 'file', upload_id: 'upload_' + '5'.repeat(24), name: '中文 稿件.tex',
        source: '/uploads/upload_' + '5'.repeat(24) + '/files/中文 稿件.tex' };
      const second = { type: 'file', upload_id: 'upload_' + '6'.repeat(24), name: '中文 稿件.tex',
        source: '/uploads/upload_' + '6'.repeat(24) + '/files/中文 稿件.tex' };
      const picture = { type: 'image', name: '图像.png', upload_id: 'upload_' + '7'.repeat(24),
        source: '/uploads/upload_' + '7'.repeat(24) + '/files/图像.png' };
      window.ordered = { message_id: 'ordered', role: 'user', content_parts: [
        { type: 'text', text: '**原位 ' }, first, { type: 'text', text: ' 再次 ' }, first,
        { type: 'text', text: ' 同名 ' }, second, { type: 'text', text: '**\n\n图片 ' }, picture,
        { type: 'text', text: '\n\n[file: ' + first.source + '] [[portal-file:literal]]\n\n[引用: /repo/main.tex#L1-L2]' },
      ] };
      workspace.setMessages([PortalChatWorkspace.residentProtocolMessageToWorkspace(ordered)]);
    });
    assert.equal(await chips.count(), 5, 'three file occurrences, image and selection; literal file marker is ordinary text');
    assert.equal(await page.locator('.messageContent strong [data-message-attachment-path]').count(), 3,
      'Markdown formatting remains continuous across attachment boundaries');
    assert.deepEqual(await chips.evaluateAll(nodes => nodes.slice(0, 3).map(node => node.dataset.messageAttachmentPath)),
      ['5', '5', '6'].map(value => '/api/uploads/upload_' + value.repeat(24)),
      'repeated identity stays repeated; distinct same-name uploads keep their own identity');
    assert.equal(await page.locator('.messageContent strong').evaluate(node => {
      const copy = node.cloneNode(true);
      copy.querySelectorAll('[data-message-attachment-path]').forEach(ref => ref.replaceWith(ref.title));
      return copy.textContent;
    }), '原位 中文 稿件.tex 再次 中文 稿件.tex 同名 中文 稿件.tex');
    assert.match(await page.locator('.messageContent').textContent(), /\[file: \/uploads\/.*?\] \[\[portal-file:literal\]\]/);
    assert.equal(await page.locator('.messageAttachmentTray').count(), 0, 'ordered body has no secondary attachment tray');
    const originalHtml = await page.locator('.messageContent').innerHTML();
    await page.evaluate(() => workspace.setMessages([PortalChatWorkspace.residentProtocolMessageToWorkspace(JSON.parse(JSON.stringify(ordered)))]));
    assert.equal(await page.locator('.messageContent').innerHTML(), originalHtml, 'refresh preserves the ordered rendering');
    const navigation = await page.evaluate(() => {
      const renderer = PortalChatWorkspaceMessageContent.createMessageContent({
        escapeHtml: PortalUIPrimitives.escapeHtml, resourceChips: PortalResourceChips,
      });
      const preview = renderer.messagePreviewContent(ordered);
      return { text: preview.text, count: preview.references.children.length };
    });
    assert.equal(navigation.count, 5, 'navigation preview retains authored repeats too');
    assert.match(navigation.text, /\[file:.*\] \[\[portal-file:literal\]\]/);
    await chips.nth(1).click();
    assert.equal(await page.evaluate(() => previews.at(-1).path), '/api/uploads/upload_' + '5'.repeat(24), 'repeated attachment still opens its exact upload');
    await page.evaluate(() => workspace.setMessages([PortalChatWorkspace.residentProtocolMessageToWorkspace({
      message_id: 'literal', role: 'user', content_parts: [{ type: 'text', text: '[file: /tmp/literal.tex] [[portal-file:x]]' }],
      input_media: media,
    })]));
    assert.equal(await chips.count(), 0, 'a current text-only projection does not resurrect stale attachment metadata');
    assert.equal(await page.locator('.messageContent').textContent(), '[file: /tmp/literal.tex] [[portal-file:x]]');
    if (visual) {
      for (const wire of [visual, {...visual, chat_text_projection: undefined}]) {
        await page.evaluate(message => {
          workspace.setMessages([]);
          previews.length = 0;
          workspace.setMessages([PortalChatWorkspace.residentProtocolMessageToWorkspace(message)]);
        }, wire);
        const body = page.locator('.messageContent');
        const link = body.getByRole('button', {name: /article-library\.html/});
        assert.match(await body.innerText(), /🌐 交互示意/);
        assert.doesNotMatch(await body.innerText(), /visualize|\/share\/|resident_|wide|[\uE000-\uF8FF]/);
        assert.equal(await page.evaluate(() => previews.length), 0, 'do not open a file on render');
        await link.click({timeout: 3000});
        assert.deepEqual(await page.evaluate(() => previews.map(request => request.path || request.href)), [visualPath]);
      }
    }
    await page.evaluate(() => {
      workspace.destroy();
      document.getElementById('chat').replaceChildren();
      window.workspace = PortalChatWorkspace.createWorkspace({ root: document.getElementById('chat'), id: 'ordered-history',
        refs: false, foldLongMessages: false, historyScope: () => 'ordered-history',
        onLoadInputHistory: async () => ({ messages: [PortalChatWorkspace.residentProtocolMessageToWorkspace({ ...ordered, author_id: 'viewer' })], next_page_token: '' }),
        contract: { schema: 'portal.chat_workspace.v3', messages: [], composer: { can_send: true } },
      });
      workspace.setMessages([]);
    });
    await page.locator('.composerInput').focus();
    await page.keyboard.press('ArrowUp');
    await page.waitForFunction(() => workspace.payload().content_parts.filter(part => part.type === 'file').length === 3);
    const restored = await page.evaluate(() => workspace.payload().content_parts);
    assert.deepEqual(restored.filter(part => part.type === 'file').map(part => part.upload_id), ['5', '5', '6'].map(value => 'upload_' + value.repeat(24)),
      'Arrow history preserves both occurrences instead of consolidating by upload id');
    assert.deepEqual(restored.filter(part => part.type === 'text').map(part => part.text), await page.evaluate(() => ordered.content_parts.filter(part => part.type === 'text').map(part => part.text)),
      'history restoration preserves text boundaries, whitespace and literal markers');
    for (const projected of projectedMessages) {
      await page.evaluate(message => workspace.setMessages([PortalChatWorkspace.residentProtocolMessageToWorkspace(message)]), projected);
      const expected = projected.content_parts.filter(part => part.type === 'file' || part.type === 'image');
      assert.equal(await chips.count(), expected.length, 'actual upload projection renders exactly its authored media nodes');
      assert.deepEqual(await chips.evaluateAll(nodes => nodes.map(node => node.title)), expected.map(part => part.name));
      assert.deepEqual(await chips.evaluateAll(nodes => nodes.map(node => node.dataset.messageAttachmentPath)),
        expected.map(part => '/api/uploads/' + part.upload_id), 'actual upload identities remain exact without path aliases');
      const shown = await page.locator('.messageContent').textContent();
      for (const part of projected.content_parts.filter(part => part.type === 'text')) {
        assert.ok(shown.includes(part.text.replaceAll('**', '').trim()), 'actual projected text remains present around the files');
      }
      const rendered = await page.locator('.messageContent').innerHTML();
      await page.evaluate(message => {
        workspace.setMessages([]);
        workspace.setMessages([PortalChatWorkspace.residentProtocolMessageToWorkspace(JSON.parse(JSON.stringify(message)))]);
      }, projected);
      assert.equal(await page.locator('.messageContent').innerHTML(), rendered, 'actual upload snapshot reload reproduces the same body');
    }
    await page.evaluate(() => workspace.destroy());
    assert.deepEqual(errors, []);
    console.log('PASS ordered nodes, repeated identity, literal markers, Markdown, reload, preview and legacy layout');
  } finally { await browser.close(); }
})();
