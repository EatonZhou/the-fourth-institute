'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs'), path = require('node:path'), http = require('node:http');
const {staticPath} = require('../../../support/frontend_fixture_paths.cjs');
const { STATIC } = require("../../../core/javascript/portal_workspace_surface_scripts.cjs");
const { chromium } = require(path.join(STATIC, '../features/test_framework/tau_runtime/node_modules/playwright'));
const html = fs.readFileSync(path.join(STATIC, '../features/article/templates/article_workspace.html'), 'utf8')
  .replace(/<script\b[^>]*>[\s\S]*?<\/script>/gi, '').replace(/<link\b[^>]*>/gi, '')
  .replace('</head>', '<link rel="stylesheet" href="/static/article_workspace.css"><style>body{margin:0} .articleEditorPane{display:flex;flex-direction:column;width:900px;height:700px}.articleCodeEditor{min-height:180px}#articleSourceEditor{height:100%}</style></head>')
  .replace('</body>', '<script src="/static/portal_ui_primitives.js"></script><script src="/static/portal_refresh_coordinator.js"></script><script src="/static/article_workspace_comments.js"></script><script src="/static/vendor/monaco/vs/loader.js"></script></body>');
(async () => {
  let browser;
  const server = http.createServer((req, res) => {
    const rel = decodeURIComponent(req.url.split('?')[0]).replace('/static/', '');
    if (req.url === '/') { res.setHeader('Content-Type','text/html'); return res.end(html); }
    if (rel.includes('..') || !req.url.startsWith('/static/')) { res.writeHead(404); return res.end(); }
    try { res.setHeader('Content-Type', rel.endsWith('.css') ? 'text/css' : 'text/javascript'); res.end(fs.readFileSync(staticPath(rel))); }
    catch { res.writeHead(404); res.end(); }
  });
  await new Promise(r => server.listen(0, '127.0.0.1', r));
  try {
    browser = await chromium.launch({ headless: true });
    const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
    const origin = `http://127.0.0.1:${server.address().port}`;
    await page.route('**/*', r => r.request().url().startsWith(origin + '/') ? r.continue() : r.abort());
    const errors = []; page.on('pageerror', e => errors.push(e.message));
    await page.addInitScript(() => { window.PortalI18n = {t: String}; });
    await page.goto(origin);
    assert.deepEqual(errors, [], 'comment fixture scripts loaded');
    await page.evaluate(() => {
      // Use actual page markup; remove unrelated workspace regions for this owner test.
      const pane = document.getElementById('articleEditorTemplate').content.firstElementChild.cloneNode(true); document.body.replaceChildren(pane);
      const $ = id => document.getElementById(id);
      const text = 'before selected text after';
      const doc = { source: text, editable: true };
      window.state = { selectedId: 'A', openFile: 'main.tex', documents: new Map([['main.tex', doc]]), monacoDisposables: [] };
      window.saved = 0; window.requests = []; window.replyKeys = []; window.threads = []; window.fail = false; window.canWrite = true;
      const editor = $('articleSourceEditor'); editor.disabled = false; editor.value = text;
      window.comments = PortalArticleWorkspaceComments.createComments({ state,
        editorView: () => ({ getEditor: () => state.editor, addDisposables: (...items) => state.monacoDisposables.push(...items) }),
        activeDocument: () => doc, editorValue: () => state.editor?.getValue() || editor.value,
        openArticleFile: async p => { state.openFile = p; }, saveAllDirtyDocuments: async () => { saved++; return true; },
        showToast: text => { window.toast = text; },
        readInstruction: async name => {
          requests.push(name); return { threads: structuredClone(threads), actor: 'alice', can_write: canWrite };
        },
        writeInstruction: async (name, p, options) => {
          if (p.action === 'reply') replyKeys.push(options.idempotencyKey);
          requests.push(name);
          if (fail) throw new Error('offline');
          if (window.pauseReply && p.action === 'reply') await new Promise(resolve => { window.resumeReply = resolve; });
          let t = threads.find(t => t.id === p.thread_id);
          if (p.action === 'create') {
            t = { id: 't1', anchor: { path: p.path, quote: p.quote, start: p.start, end: p.end, prefix: 'before ', suffix: ' after', line: 1 },
              version: 1, resolved: false, created_at: new Date().toISOString(), messages: [] }; threads.push(t);
          }
          if (p.action === 'create' || p.action === 'reply') t.messages.push({ id: String(t.messages.length), text: p.text, author: 'alice', created_at: new Date().toISOString() });
          if (p.action === 'resolve' || p.action === 'reopen') t.resolved = p.action === 'resolve';
          return { thread: structuredClone(t) };
        } });
      comments.selectArticle();
    });
    await page.click('#articleCommentsToggle');
    await page.waitForFunction(() => !document.getElementById('articleCommentNew').disabled);
    const passage = '文'.repeat(7999) + '🧭结尾';
    await page.evaluate(value => {
      const editor = document.getElementById('articleSourceEditor');
      editor.value = value;
      editor.setSelectionRange(0, value.length);
    }, passage);
    await page.click('#articleCommentNew');
    await page.locator('#articleCommentText').waitFor();
    assert.equal(await page.locator('#articleCommentQuote').textContent(), passage);
    await page.fill('#articleCommentText', passage);
    assert.equal(await page.inputValue('#articleCommentText'), passage);
    await page.click('#articleCommentCancel');
    await page.evaluate(() => {
      const editor = document.getElementById('articleSourceEditor');
      editor.value = state.documents.get('main.tex').source;
      editor.setSelectionRange(7, 20);
    });
    await page.click('#articleCommentNew');
    await page.fill('#articleCommentText', '<img src=x onerror=alert(1)> Clarify this');
    await page.click('#articleCommentSubmit');
    await page.waitForFunction(() => document.querySelectorAll('.articleCommentThread').length === 1);
    assert.equal(await page.evaluate(() => saved), 2);
    assert.equal(await page.locator('.articleCommentMessage img').count(), 0);
    await page.getByRole('button', { name: '回复', exact: true }).click();
    await page.fill('#articleCommentText', 'reply draft');
    await page.evaluate(() => { fail = true; });
    await page.click('#articleCommentSubmit');
    await page.waitForFunction(() => document.getElementById('articleCommentStatus').textContent.includes('offline'));
    assert.equal(await page.inputValue('#articleCommentText'), 'reply draft');
    await page.evaluate(() => { fail = false; window.pauseReply = true; });
    await page.click('#articleCommentSubmit');
    await page.waitForFunction(() => window.resumeReply !== undefined);
    await page.fill('#articleCommentText', 'next reply');
    await page.evaluate(() => { window.pauseReply = false; window.resumeReply(); });
    await page.waitForFunction(() => document.querySelectorAll('.articleCommentMessage').length === 2);
    assert.equal(await page.inputValue('#articleCommentText'), 'next reply');
    await page.click('#articleCommentCancel');
    await page.getByRole('button', { name: '解决', exact: true }).click();
    await page.waitForFunction(() => !document.querySelector('.articleCommentThread'));
    await page.selectOption('#articleCommentFilter', 'resolved');
    await page.getByRole('button', { name: '重新打开', exact: true }).click();
    await page.selectOption('#articleCommentFilter', 'open');
    const replyKeys = await page.evaluate(() => window.replyKeys);
    assert.equal(replyKeys.length, 2);
    assert.ok(replyKeys[0]);
    assert.equal(replyKeys[0], replyKeys[1], 'retrying an unconfirmed reply retains its key');

    // Monaco highlight and navigation use the production editor API.
    await page.evaluate(async () => {
      await new Promise((resolve, reject) => {
        require.config({ paths: { vs: '/static/vendor/monaco/vs' } }); require(['vs/editor/editor.main'], resolve, reject);
      });
      document.getElementById('articleCodeEditor').classList.add('monacoReady');
      state.editor = monaco.editor.create(document.getElementById('articleMonacoEditor'), { value: 'new prefix\nbefore selected text after', language: 'plaintext', automaticLayout: true });
      state.documents.get('main.tex').source = state.editor.getValue(); comments.bindEditor();
    });
    await page.click('.articleCommentQuote');
    assert.equal(await page.evaluate(() => state.editor.getModel().getValueInRange(state.editor.getSelection())), 'selected text');
    assert.ok(await page.evaluate(() => state.editor.getModel().getAllDecorations().some(d => d.options.inlineClassName === 'articleCommentAnchor')));
    // First use from the native context menu works without opening the toolbar panel.
    const rightClickComment = async () => {
      const point = await page.evaluate(async () => {
        state.editor.focus();
        await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)));
        const s = state.editor.getSelection();
        const p = state.editor.getScrolledVisiblePosition({ lineNumber: s.startLineNumber, column: s.startColumn + 2 });
        const box = state.editor.getDomNode().getBoundingClientRect();
        return { x: box.left + p.left + 2, y: box.top + p.top + p.height / 2 };
      });
      await page.mouse.click(point.x, point.y, { button: 'right' });
      const item = page.getByRole('menuitem', { name: '添加评论', exact: true });
      // Let the native menu finish opening before a pointer click on its item.
      await page.waitForTimeout(250);
      await item.locator('.action-label').click();
    };
    await page.click('#articleCommentClose');
    await page.evaluate(() => comments.selectArticle());
    await rightClickComment();
    await page.waitForFunction(() => !document.getElementById('articleCommentForm').hidden, null, { timeout: 5000 });
    assert.equal(await page.locator('#articleCommentQuote').innerText(), 'selected text');
    assert.equal(await page.locator('#articleCommentsToggle').getAttribute('aria-expanded'), 'true');
    assert.equal(await page.evaluate(() => saved), 3);
    await page.click('#articleCommentCancel');
    // No selection disables the action, and server read-only permission still applies.
    await page.evaluate(() => state.editor.setPosition({ lineNumber: 1, column: 1 }));
    assert.equal(await page.evaluate(() => state.editor.getAction('article.addComment').isSupported()), false);
    await page.click('.articleCommentQuote');
    await page.click('#articleCommentClose');
    await page.evaluate(() => { canWrite = false; comments.selectArticle(); });
    await rightClickComment();
    await page.waitForFunction(() => document.getElementById('articleCommentStatus').textContent.includes('只读'));
    assert.equal(await page.locator('#articleCommentForm').isVisible(), false);
    assert.equal(await page.evaluate(() => saved), 3);
    await page.evaluate(() => state.editor.setValue('selected text '.repeat(1001) + 'before selected text after'));
    await page.click('.articleCommentQuote');
    assert.equal(await page.evaluate(() => state.editor.getSelection().startColumn), 'selected text '.length * 1001 + 8);
    await page.evaluate(() => { state.editor.setValue('source removed'); state.documents.get('main.tex').source = 'source removed'; });
    await page.click('.articleCommentQuote');
    await page.waitForFunction(() => window.toast?.includes('无法可靠定位'));
    assert.ok(await page.locator('.articleCommentMeta').innerText().then(t => t.includes('原文已变化')));
    await page.evaluate(() => document.getElementById('articleEditorPane').style.width = '420px');
    assert.ok(await page.evaluate(() => { const p=document.getElementById('articleComments'), e=document.getElementById('articleEditorPane'); return p.getBoundingClientRect().right <= e.getBoundingClientRect().right + 1; }));
    await page.evaluate(() => { state.selectedId = 'B'; window.threads = []; comments.selectArticle(); });
    await page.waitForFunction(() => !document.querySelector('.articleCommentThread'));
    assert.ok(await page.evaluate(() => requests.every(name => ['ListArticleComments','ApplyArticleCommentAction'].includes(name))));
    assert.deepEqual(errors, []);
    console.log('Article comments: selection, persistence transport, reply, error draft, resolve/reopen, Monaco navigation, stale anchor, narrow layout, isolation passed');
  } finally { await browser?.close(); await new Promise(r => server.close(r)); }
})().catch(e => { console.error(e); process.exitCode = 1; });
