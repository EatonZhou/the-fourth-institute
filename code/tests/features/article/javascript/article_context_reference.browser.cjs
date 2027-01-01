'use strict';
const { articleFixtureScripts } = require('../../../support/article_fixture_scripts.cjs');
const { staticPath: fixtureStaticPath } = require("../../../support/frontend_fixture_paths.cjs");
const { moduleFiles } = require("../../../support/native_fixture_modules.cjs");

// Use the real Article layout, event handler, Chat panel and composer.
// Only transport is isolated; no real Resident or message is created.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const http = require('node:http');
const { chatWorkspaceScripts } = require("../../../core/javascript/chat_workspace_modules.cjs");
const { portalWorkbenchScripts } = require("../../../core/javascript/portal_workbench_scripts.cjs");
const { portalWorkspaceSurfaceScripts } = require("../../../core/javascript/portal_workspace_surface_scripts.cjs");
const repo = path.resolve(__dirname, "../../../..");
const staticRoot = path.resolve(__dirname, "../../../../management_portal/static");
const playwright = require(path.resolve(__dirname, "../../../../management_portal/features/test_framework/tau_runtime/node_modules/playwright"));
const routes = JSON.parse(fs.readFileSync(0, 'utf8')).routeScript;
const modules = ['portal_state.js', 'portal_page_state.js', 'portal_text.js', 'portal_i18n.js',
  'portal_ui_primitives.js', 'portal_ui.js', 'portal_overlay.js', 'portal_resource_chips.js',
  'portal_image_editor.js', 'portal_editor_open_service.js', 'portal_command_registry.js', 'portal_code_editor.mjs',
  'portal_workbench_context.js', ...portalWorkbenchScripts(), ...portalWorkspaceSurfaceScripts(), 'portal_resident_service.mjs',
  'portal_resident_runtime_controller.js', 'resident_protocol.js', ...chatWorkspaceScripts(),
  'article_workspace_monaco.js', 'article_workspace_pdf.js', 'article_workspace_tools.js', 'article_workspace_layout.js', 'portal_collection_board.js', 'article_workspace_catalog.js', 'article_workspace_chat.js', 'article_workspace_events.js'];
const html = fs.readFileSync(path.resolve(__dirname, "../../../../management_portal/features/article/templates/article_workspace.html"), 'utf8')
  .replace(/<script\b[^>]*>[\s\S]*?<\/script>/gi, '')
  .replace('</body>', () => '<script src="/routes.js"></script>' + articleFixtureScripts(modules) + '</body>');
// Native entries import their parts by URL; serve each entry's whole module graph
// and the native modules the Chat loads on demand.
const served = new Set(modules.flatMap(name => name.endsWith('.mjs') ? moduleFiles(staticRoot, name) : [name]));

(async () => {
  const server = http.createServer((req, res) => {
    const url = new URL(req.url, 'http://fixture');
    if (url.pathname === '/') { res.setHeader('Content-Type', 'text/html; charset=utf-8'); return res.end(html); }
    if (url.pathname === '/routes.js') { res.setHeader('Content-Type', 'text/javascript'); return res.end(routes); }
    const rel = url.pathname.slice('/static/'.length);
    if (!url.pathname.startsWith('/static/') || (!served.has(rel) && !rel.endsWith('.mjs') && !rel.startsWith('vendor/monaco/') && !rel.endsWith('.css')) || rel.includes('..')) {
      res.writeHead(404); return res.end();
    }
    try {
      res.setHeader('Content-Type', rel.endsWith('.css') ? 'text/css' : 'text/javascript');
      res.end(fs.readFileSync(fixtureStaticPath(rel)));
    } catch { res.writeHead(404); res.end(); }
  });
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
  let browser;
  try {
    browser = await playwright[process.env.PORTAL_TEST_BROWSER || 'chromium'].launch({ headless: true });
    const page = await browser.newPage({ viewport: { width: 1920, height: 1080 } });
    page.setDefaultTimeout(6000);
    const errors = [];
    page.on('console', message => { if(message.type()==='error') console.error(message.text()); });
    page.on('pageerror', error => errors.push(error.message));
    const origin = `http://127.0.0.1:${server.address().port}`;
    await page.route('**/*', route => route.request().url().startsWith(origin + '/') ? route.continue() : route.abort());
    await page.goto(origin);
    const setup = async ({ prepareContext = false, boundChat = false, sideView } = {}) => {
      const $ = id => document.getElementById(id);
      window.notices = []; window.writes = [];
      window.bound = boundChat;
      window.PortalPreview = {createFrameCoalescer: () => ({cancel() {}, schedule() {}})};
      window.PortalIdentity = { username: () => 'article-context-fixture' };
      window.PortalInstructionClient = {execute: async (name, args) => {
        if (name === 'ListResidentInputHistory') return {entries: []};
        if (name !== 'GetKnowledgeChat') {
          writes.push([name, args]);
          throw new Error('Unexpected instruction: ' + name);
        }
        if (bound) return {resident_id: 'resident_' + args.kb_id};
        const id = args.kb_id;
        return {binding_state: 'unbound', chat_workspace: {schema: 'portal.chat_workspace.v3',
          target: {kind: 'knowledge_item', id}, header: {title: 'Article discussion'}, messages: [],
          composer: {can_send: true, history_scope: 'article:' + id}}};
      }};
      const snapshot = { messages: [], controls: { can_send: true }, queue: { items: [] } };
      window.PortalResidentProjection = { load: async id => ({
        resident: { resident_id: id, backend: 'codex' },
        chat_workspace: { schema: 'portal.chat_workspace.v3', messages: [],
          target: { kind: 'resident', id }, header: { title: 'Article discussion' },
          composer: { can_send: true } },
      }), subscribe: () => () => {} };
      window.PortalResidentProtocol = { ...PortalResidentProtocol,
        acquire: () => ({ load: async () => snapshot, snapshot: () => snapshot, destroy() {} }),
      };
      window.state = { selectedId: 'article_fixture', openFile: 'main.tex', editorPreferences: { tabSize: 2, fontSize:14 }, monacoDisposables: [] };
      const deps = module => Object.fromEntries(module.dependencies.map(key => [key, () => {}]));
      const doc = {revision:'r1', source:'', editable:true, textDocument:true};
      state.documents = new Map([['main.tex',doc]]);
      let editor;
      const editorOptions = { ...deps(PortalArticleWorkspaceMonaco),
        getSession: () => ({articleId:state.selectedId,path:state.openFile,documents:state.documents,preferences:state.editorPreferences}),
        activeDocument: () => doc, handleEditorPairing: () => false, syncEditorScroll() {},
        captureActiveDocument: () => { if(editor) doc.source = editor.editorValue(); },
        activateDocument: () => { doc.model = monaco.editor.createModel(doc.source,'latex'); editor.getEditor().setModel(doc.model); },
        bringCurrentFileToChat: () => host.bringCurrentFileToChat(),
        onSelectionCommitted: () => host.bringSelectionToChat(),
      };
      const outputOptions = { ...deps(PortalArticleWorkspacePdf),
        getContext: () => ({articleId:state.selectedId,path:state.openFile,settings:{},view:'pdf'}),scheduleReadingPosition() {} };
      let host;
      const layout = window.layout = PortalArticleWorkspaceLayout.createLayout({ ...deps(PortalArticleWorkspaceLayout), $, state,
        panelOptions: () => ({editor:editorOptions,output:outputOptions}),
        normalizedEditorPreferences: () => ({tabSize:2,fontSize:14}),
        articleLayoutStore: PortalWorkbench.layout.createStore({ storageKey: 'portal.articleWorkspace.layout' }),
        loadArticleChat: (...args) => host.loadArticleChat(...args), showToast: text => notices.push(String(text)),
      });
      host = PortalArticleWorkspaceChat.createChat({ ...deps(PortalArticleWorkspaceChat), $, state,
        selectedArticle: () => ({ title: 'Fixture', canonical_root: '/fixture' }), articleProjects: () => [],
        outputView: () => layout.currentArticleWorkbench().getPanel('output'),
        activeDocument: () => doc, editorPosition: () => editor.editorPosition(),
        editorSelectionContext: (...args) => editor.editorSelectionContext(...args), editorValue: () => editor.editorValue(), languageForPath: () => 'latex',
        setSideView: layout.setSideView, showToast: text => notices.push(String(text)),
      });
      window.host = host;
      layout.initArticleWorkbench();
      editor = window.editorOwner = layout.currentArticleWorkbench().getPanel('editor');
      PortalArticleWorkspaceEvents.createEvents({ ...deps(PortalArticleWorkspaceEvents), $, state,
        articleGitRefresh: { stop() {} }, articleContentRefresh: { stop() {} },
        bringCurrentFileToChat: host.bringCurrentFileToChat, bringSelectionToChat: host.bringSelectionToChat, showToast: text => notices.push(String(text)),
        setSideView: layout.setSideView, currentArticleWorkbench: layout.currentArticleWorkbench,
        setToolVisible: layout.setToolVisible,
        canToggleArticleSidebar: layout.canToggleArticleSidebar, toggleArticleSidebar: layout.toggleArticleSidebar,
      });
      await layout.restoreLayout({ sideView });
      if (!prepareContext) return;
      await layout.setSideView('chat');
      state.chatController.setDraftText('Keep my question');
      $('articleSendContext').disabled = false;
      $('articleSourceEditor').disabled = false;
      $('articleSourceEditor').style.display = 'block';
      $('articleSourceEditor').value = 'first\nselected words\nlast';
      $('articleSourceEditor').setSelectionRange(6, 20);
      $('articleSourceEditor').focus();
    };
    await page.evaluate(setup, { prepareContext: true });
    // In a narrow writing layout, an inactive Chat tab must not reserve its
    // larger minimum width for Git. Reusing the split handle after changing
    // tabs must use the new visible panel's limits, for mouse and keyboard.
    const originalLayout = await page.evaluate(() => layout.currentArticleWorkbench().getLayout());
    await page.setViewportSize({ width: 900, height: 1080 });
    await page.locator('[data-article-view="git"]').click();
    const gitSplitter = page.locator('#articleWorkspaceGrid .portalWorkbenchCanvas > .portalWorkbenchSplit > .portalWorkbenchSplitHandle').first();
    const gitWidth = () => gitSplitter.evaluate(el => el.previousElementSibling.getBoundingClientRect().width);
    const dragGitWidth = async delta => {
      const box = await gitSplitter.boundingBox();
      await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2);
      await page.mouse.down();
      await page.mouse.move(box.x + box.width / 2 + delta, box.y + box.height / 2, { steps: 6 });
      await page.mouse.up();
    };
    const gitBefore = await gitWidth();
    await dragGitWidth(80);
    assert.ok(await gitWidth() > gitBefore + 35, 'Git widens even with a hidden Chat tab in a narrow window');
    await dragGitWidth(-80);
    assert.ok(await gitWidth() < 200, 'Git can shrink below the inactive Chat minimum');
    const gitBeforeKeyboard = await gitWidth();
    await gitSplitter.focus(); await page.keyboard.press('ArrowRight');
    assert.ok(await gitWidth() > gitBeforeKeyboard + 20, 'keyboard resize also uses the active Git minimum');
    const resizedGitLayout = await page.evaluate(() => layout.currentArticleWorkbench().getLayout());
    const resizedGitWidth = await gitWidth();
    await page.locator('[data-article-view="git"]').click();
    await page.locator('[data-article-view="git"]').click();
    assert.ok(Math.abs(await gitWidth() - resizedGitWidth) < 2, 'collapse and reopen retain the resized Git width');
    await page.evaluate(saved => layout.currentArticleWorkbench().applyWorkspace({ layout: saved }), resizedGitLayout);
    assert.ok(Math.abs(await gitWidth() - resizedGitWidth) < 2, 'restored layout retains the resized Git width');
    await page.evaluate(() => layout.currentArticleWorkbench().hidePanel('git'));
    const restoreGit = page.locator('[data-workbench-restore-panel="git"]');
    assert.equal(await restoreGit.locator('svg').count(), 1, 'Git restore button paints its registered branch icon');
    await restoreGit.click();
    assert.equal(await page.locator('[data-article-panel="git"]').isVisible(), true);
    assert.equal(await page.locator('[data-portal-workbench-tab="git"] svg').count(), 1, 'Git tab also paints its branch icon');
    await page.setViewportSize({ width: 1920, height: 1080 });
    await page.evaluate(saved => layout.currentArticleWorkbench().applyWorkspace({ layout: saved }), originalLayout);
    await page.locator('#articleSourceEditor').focus();
    // The sidebar command also works in the plain-text fallback editor.
    const sidebarLayout = await page.evaluate(() => layout.currentArticleWorkbench().getLayout());
    const sidebarWidth = await page.locator('[data-article-panel="chat"]').evaluate(el => el.getBoundingClientRect().width);
    const fallbackDraft = await page.locator('#articleSourceEditor').inputValue();
    await page.keyboard.press('Control+b');
    await page.waitForFunction(() => layout.currentArticleWorkbench().isPanelCollapsed('chat'));
    assert.equal(await page.locator('[data-article-panel="chat"]').isVisible(), false);
    await page.keyboard.press('Meta+b');
    await page.waitForFunction(() => !layout.currentArticleWorkbench().isPanelCollapsed('chat'));
    assert.equal(await page.locator('#articleSourceEditor').inputValue(), fallbackDraft);
    assert.equal(await page.evaluate(() => document.activeElement.id), 'articleSourceEditor');
    assert.deepEqual(await page.evaluate(() => layout.currentArticleWorkbench().getLayout()), sidebarLayout);
    assert.ok(Math.abs(await page.locator('[data-article-panel="chat"]').evaluate(el => el.getBoundingClientRect().width) - sidebarWidth) < 2);
    await page.evaluate(() => state.chatController.focusComposer());
    await page.keyboard.press('Control+b');
    assert.equal(await page.evaluate(() => layout.currentArticleWorkbench().isPanelCollapsed('chat')), false, 'chat retains B formatting');
    await page.locator('#articleResourceQuery').focus();
    await page.keyboard.press('Control+b');
    assert.equal(await page.evaluate(() => layout.currentArticleWorkbench().isPanelCollapsed('chat')), false, 'search retains its shortcut');
    await page.locator('#articleSourceEditor').focus();
    await page.keyboard.press('Control+Alt+Enter');
    await page.waitForFunction(() => !PortalCommandRegistry.root.list().find(c => c.id === 'article.fileToChat').busy);
    const result = await page.evaluate(() => ({
      attachments: state.chatController.attachments(), payload: state.chatController.payload(),
      tokens: state.chatController.els.input.querySelectorAll('[data-portal-composer-attachment-token]').length, notices,
    }));
    assert.deepEqual(errors, [], 'page errors');
    assert.deepEqual(result.notices, [], 'action errors');
    assert.equal(result.attachments.length, 1, JSON.stringify(result));
    assert.equal(result.tokens, 1, 'reference is visible inside the real composer');
    assert.equal(JSON.parse(result.attachments[0].reference_text).file.content, 'first\nselected words\nlast');
    assert.equal(JSON.parse(result.attachments[0].reference_text).file.selection, null);
    assert.doesNotMatch(result.payload.text, /#L1/);
    assert.match(result.payload.text, /Keep my question/, 'existing text survives');

    // Already-bound Article and real Monaco, matching the normal editor.
    await page.evaluate(async () => { bound = true; await host.loadArticleChat({ force: true }); state.chatController.setDraftText(''); });
    await page.addScriptTag({ url: origin + '/static/vendor/monaco/vs/loader.js' });
    await page.evaluate(async () => {
      require.config({ paths: { vs: '/static/vendor/monaco/vs' } });
      window.PortalCodeEditor = { ...window.PortalCodeEditor,
        loadMonaco: () => new Promise(resolve => require(['vs/editor/editor.main'],resolve)) };
      document.getElementById('articleMonacoEditor').style.cssText = 'display:block;width:600px;height:200px';
      document.getElementById('articleSourceEditor').value = 'alpha\nMonaco selection\nomega';
      if (!await editorOwner.initializeMonacoEditor()) throw Error('Monaco did not initialize');
      state.editor = editorOwner.getEditor();
      state.editor.setSelection(new monaco.Selection(2,1,2,17)); state.editor.focus();
    });
    const monacoBeforeToggle = await page.evaluate(() => ({ value: state.editor.getValue(), selection: state.editor.getSelection() }));
    await page.keyboard.press('Control+b');
    await page.waitForFunction(() => layout.currentArticleWorkbench().isPanelCollapsed('chat'));
    await page.keyboard.press('Control+b');
    await page.waitForFunction(() => !layout.currentArticleWorkbench().isPanelCollapsed('chat'));
    assert.deepEqual(await page.evaluate(() => ({ value: state.editor.getValue(), selection: state.editor.getSelection() })), monacoBeforeToggle);
    assert.equal(await page.evaluate(() => state.editor.hasTextFocus()), true, 'Monaco keeps its caret after sidebar toggle');
    await page.keyboard.press('Meta+Alt+Enter');
    await page.waitForFunction(() => state.chatController.attachments().length === 1);
    const boundResult = await page.evaluate(() => ({
      reference: state.chatController.attachments()[0],
      tokens: state.chatController.els.input.querySelectorAll('[data-portal-composer-attachment-token]').length,
    }));
    assert.equal(JSON.parse(boundResult.reference.reference_text).file.content, 'alpha\nMonaco selection\nomega');
    assert.equal(boundResult.tokens, 1);
    assert.deepEqual(await page.evaluate(() => writes), []);

    // Mouse references use the same gesture owner as Repo. They replace only
    // the previous automatic attachment, leave the draft and editor focus alone.
    await page.evaluate(() => {
      state.chatController.setDraftText('Keep automatic context', state.chatController.attachments());
      state.editor.setPosition({ lineNumber: 3, column: 1 });
      state.editor.focus();
    });
    const dragSelection = async (start, end) => {
      const points = await page.evaluate(([start, end]) => {
        const box = state.editor.getDomNode().getBoundingClientRect();
        return [start, end].map(column => {
          const p = state.editor.getScrolledVisiblePosition({lineNumber: 2, column});
          return {x: box.left + p.left + 1, y: box.top + p.top + p.height / 2};
        });
      }, [start, end]);
      const target = await page.evaluate(p => document.elementFromPoint(p.x, p.y)?.closest('.monaco-editor') !== null, points[0]);
      assert.equal(target, true, 'mouse drag targets the visible Monaco editor');
      await page.mouse.move(points[0].x, points[0].y); await page.mouse.down();
      await page.mouse.move(points[1].x, points[1].y, {steps: 6});
      await page.mouse.up();
    };
    // A sidebar gesture can lose capture while the user switches the layout.
    // Exercise native pointer capture, then verify a new resize and real Monaco
    // text selection with the sidebar still open.
    const splitter = page.locator('#articleWorkspaceGrid .portalWorkbenchSplitHandle[data-orientation="horizontal"]:visible').first();
    const beginResize = async () => {
      const box = await splitter.boundingBox();
      await splitter.evaluate(el => el.addEventListener('pointerdown', event => {
        window.resizePointer = { handle: el, id: event.pointerId };
      }, { once: true }));
      await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2);
      await page.mouse.down();
      await page.mouse.move(box.x + box.width / 2 + 45, box.y + box.height / 2, { steps: 4 });
      assert.equal(await page.evaluate(() => document.body.classList.contains('resizingWorkbenchPane')), true);
      return box;
    };
    const box = await beginResize();
    await page.evaluate(() => resizePointer.handle.releasePointerCapture(resizePointer.id));
    await page.mouse.move(box.x + box.width / 2 + 46, box.y + box.height / 2);
    await page.waitForFunction(() => !document.body.classList.contains('resizingWorkbenchPane'));
    await page.mouse.up();
    await beginResize();
    await page.keyboard.press('Control+b');
    await page.mouse.up();
    await page.keyboard.press('Control+b');
    await page.waitForFunction(() => !document.body.classList.contains('resizingWorkbenchPane'));
    const widthBefore = await splitter.evaluate(el => el.previousElementSibling.getBoundingClientRect().width);
    await beginResize(); await page.mouse.up();
    const widthAfter = await splitter.evaluate(el => el.previousElementSibling.getBoundingClientRect().width);
    assert.ok(widthAfter > widthBefore + 20, 'sidebar can resize again after capture loss and collapse');
    assert.equal(await page.evaluate(() => document.body.classList.contains('resizingWorkbenchPane')), false);
    await dragSelection(1, 7);
    await page.waitForFunction(() => state.chatController.attachments().length === 2).catch(async error => {
      console.error(await page.evaluate(() => ({notices, selection: state.editor.getSelection(),
        references: state.chatController.attachments().map(a => JSON.parse(a.reference_text).file),
        focus: document.activeElement?.className})));
      throw error;
    });
    assert.equal(await page.evaluate(() => JSON.parse(state.chatController.attachments().at(-1).reference_text).file.selection.text), 'Monaco');
    assert.equal(await page.evaluate(() => state.editor.hasTextFocus()), true);
    await dragSelection(8, 17);
    await page.waitForFunction(() => JSON.parse(state.chatController.attachments().at(-1).reference_text).file.selection.text === 'selection');
    assert.equal(await page.evaluate(() => state.chatController.attachments().length), 2);
    assert.equal(await page.evaluate(() => state.editor.hasTextFocus()), true);
    assert.match(await page.evaluate(() => state.chatController.payload().text), /Keep automatic context/);
    await page.evaluate(() => state.editor.setSelection(new monaco.Selection(1, 1, 1, 3)));
    await page.waitForTimeout(50);
    assert.equal(await page.evaluate(() => JSON.parse(state.chatController.attachments().at(-1).reference_text).file.selection.text), 'selection', 'programmatic selection adds no reference');

    // Use the real Workbench tab drag/drop with the real Chat composer and
    // Monaco model. Moving a tool must not mount a second conversation.
    const stackFor = id => page.locator(`[data-portal-workbench-panel="${id}"]`).locator('xpath=ancestor::*[@data-portal-workbench-stack][1]');
    const dragTool = async (id, target, zone) => {
      const tab = page.locator(`[data-portal-workbench-tab="${id}"]`);
      await tab.focus(); // Shared Workbench reveals its tab strip on focus.
      const destination = stackFor(target);
      const box = await destination.boundingBox();
      assert.ok(box, `${target} stack has geometry`);
      const source = await tab.boundingBox();
      assert.ok(source, `${id} tab has geometry`);
      const x = source.x + 5;
      const y = source.y + source.height / 2;
      await page.mouse.move(x, y);
      await page.mouse.down();
      await page.mouse.move(x + 10, y, { steps: 5 });
      const targetX = box.x + box.width - (zone === 'right' ? Math.min(20, box.width / 10) : box.width / 2);
      const targetY = box.y + box.height - (zone === 'bottom' ? Math.min(20, box.height / 10) : box.height / 2);
      await page.mouse.move(targetX - 2, targetY, { steps: 10 });
      await page.mouse.move(targetX, targetY);
      assert.equal(await destination.getAttribute('data-portal-workbench-drop-zone'), zone);
      await page.mouse.up();
    };
    await page.evaluate(() => {
      layout.currentArticleWorkbench().setLayoutLocked(false);
      state.chatController.setDraftText('Draft survives every move');
      window.originalChat = state.chatController;
      window.originalPayload = state.chatController.payload();
      window.originalModel = state.editor.getModel();
      window.originalSelection = state.editor.getSelection();
      document.getElementById('articleGlobalSearchInput').value = 'keep search';
    });
    await dragTool('chat', 'output', 'right');
    await page.evaluate(() => layout.setSideView('files'));
    assert.equal(await page.locator('[data-article-panel="files"]').isVisible(), true);
    assert.equal(await page.locator('#articleChatWorkspace').isVisible(), true, 'detached Chat remains visible next to Files');
    const detachedLayout = await page.evaluate(() => layout.currentArticleWorkbench().getLayout());
    await page.evaluate(() => layout.setSideView('chat'));
    assert.deepEqual(await page.evaluate(() => layout.currentArticleWorkbench().getLayout()), detachedLayout, 'explicit navigation focuses Chat without relocating it');
    await page.locator('[data-article-view="git"]').click();
    assert.deepEqual(await page.evaluate(() => [...state.visibleTools].sort()), ['chat', 'git'], 'Git and Chat have independent visibility');
    assert.deepEqual(await page.evaluate(() => ({
      chat: originalChat === state.chatController, model: originalModel === state.editor.getModel(),
      selection: state.editor.getSelection().equalsSelection(originalSelection),
      search: document.getElementById('articleGlobalSearchInput').value,
      draft: JSON.stringify(state.chatController.payload()) === JSON.stringify(originalPayload),
    })), { chat: true, model: true, selection: true, search: 'keep search', draft: true });
    const savedDetachedLayout = await page.evaluate(() => layout.currentArticleWorkbench().getLayout());
    if (process.env.ARTICLE_TOOLS_ARTIFACT_DIR) {
      fs.mkdirSync(process.env.ARTICLE_TOOLS_ARTIFACT_DIR, {recursive: true});
      await page.screenshot({path: path.join(process.env.ARTICLE_TOOLS_ARTIFACT_DIR, 'detached-chat.png')});
    }
    await page.reload(); await page.evaluate(setup, { boundChat: true });
    assert.deepEqual(await page.evaluate(() => [...state.visibleTools].sort()), ['chat', 'git'], 'reload restores the detached group and each active tab');
    assert.deepEqual(await page.evaluate(() => layout.currentArticleWorkbench().getLayout()), savedDetachedLayout, 'reload retains split geometry');
    // Re-establish editor state after the intentional reload, then test moves.
    await page.evaluate(() => {
      state.chatController.setDraftText('Draft survives every move');
      window.originalChat = state.chatController;
      window.chatRoot = document.getElementById('articleChatWorkspace');
    });
    await dragTool('chat', 'output', 'bottom');
    assert.equal(await page.locator('#articleChatWorkspace').isVisible(), true);
    // A detached Chat stays visible when the left tool group folds away.
    await page.evaluate(() => { const source = document.getElementById('articleSourceEditor'); source.disabled = false; source.value = 'Unsaved source'; source.focus(); });
    const leftActive = await page.evaluate(() => layout.currentArticleWorkbench().getLayout().children[0].activePanelId);
    const sourceBeforeToggle = await page.locator('#articleSourceEditor').inputValue();
    const layoutBeforeToggle = await page.evaluate(() => layout.currentArticleWorkbench().getLayout());
    await page.keyboard.press('Control+b');
    await page.waitForFunction(id => layout.currentArticleWorkbench().isPanelCollapsed(id), leftActive);
    assert.equal(await page.locator('#articleChatWorkspace').isVisible(), true, 'independent right-side Chat is not a sidebar');
    assert.match(await page.evaluate(() => state.chatController.payload().text), /Draft survives every move/);
    await page.keyboard.press('Control+b');
    await page.waitForFunction(id => !layout.currentArticleWorkbench().isPanelCollapsed(id), leftActive);
    assert.deepEqual(await page.evaluate(() => layout.currentArticleWorkbench().getLayout()), layoutBeforeToggle);
    assert.equal(await page.locator('#articleSourceEditor').inputValue(), sourceBeforeToggle);
    assert.equal(await page.evaluate(() => document.activeElement.id), 'articleSourceEditor');
    await page.evaluate(() => layout.currentArticleWorkbench().setLayoutLocked(true));
    await page.keyboard.press('Control+b');
    assert.equal(await page.evaluate(id => layout.currentArticleWorkbench().isPanelCollapsed(id), leftActive), false, 'locked layout is respected');
    await page.evaluate(() => { layout.currentArticleWorkbench().setLayoutLocked(false); document.getElementById('articleWorkspaceGrid').hidden = true; });
    await page.keyboard.press('Control+b');
    assert.equal(await page.evaluate(id => layout.currentArticleWorkbench().isPanelCollapsed(id), leftActive), false, 'invisible workspace does not claim the shortcut');
    await page.evaluate(() => { document.getElementById('articleWorkspaceGrid').hidden = false; });
    await dragTool('chat', 'git', 'center');
    assert.equal(await page.evaluate(() => originalChat === state.chatController && chatRoot === document.getElementById('articleChatWorkspace')), true);
    assert.match(await page.evaluate(() => state.chatController.payload().text), /Draft survives every move/);
    await page.locator('[data-article-view="files"]').click();
    assert.equal(await page.locator('#articleChatWorkspace').isVisible(), false, 'Chat becomes a sibling tab again');
    await page.locator('[data-article-view="chat"]').click();
    assert.match(await page.evaluate(() => state.chatController.payload().text), /Draft survives every move/);

    await page.locator('[data-article-view="chat"]').focus();
    await page.keyboard.press('Control+b');
    await page.waitForFunction(() => layout.currentArticleWorkbench().isPanelCollapsed('chat'));
    await page.reload();
    await page.evaluate(setup, { boundChat: true });
    assert.equal(await page.evaluate(() => layout.currentArticleWorkbench().isPanelCollapsed('chat')), true, 'reload retains folded sidebar');
    await page.locator('[data-article-view="chat"]').focus();
    await page.keyboard.press('Control+b');
    await page.waitForFunction(() => !layout.currentArticleWorkbench().isPanelCollapsed('chat'));
    assert.equal(await page.locator('#articleChatWorkspace').isVisible(), true, 'same tool restored after reload');
    // Recreate the page with the same browser storage, as a user reload does.
    await page.reload();
    await page.evaluate(setup, { boundChat: true });
    assert.equal(await page.evaluate(() => state.sideView), 'chat');
    assert.equal(await page.locator('[data-article-panel="chat"]').evaluate(panel => panel.classList.contains('active')), true);
    // The catalog resets the old document and chat while selecting the Article.
    // Exercise that lifecycle with the real restored panel, including its asynchronous binding.
    const restoredTargets = await page.evaluate(async () => {
      Object.assign(state, {articles: [], compilingArticles: new Set(), filesByPath: new Map()});
      PortalIdentity.savePreferences = async () => {};
      window.PortalSite = {setTitle() {}};
      const noop = () => {};
      let pending;
      const catalog = PortalArticleWorkspaceCatalog.createCatalog({
        ...Object.fromEntries(PortalArticleWorkspaceCatalog.dependencies.map(name => [name, noop])),
        $: id => document.getElementById(id), state,
        queryState: () => new URLSearchParams(location.search),
        selectArticleChat: host.selectArticleChat,
        loadArticleChat: () => (pending = host.loadArticleChat()),
        readingPosition: {persist: noop, prepare: noop, restoreDocuments: noop},
        detailResourceGuest: {setResource: noop, ready: noop},
        loadBuild: async () => {}, loadArticleGit: async () => {},
      });
      const targets = [];
      for (const id of ['article_fixture', 'article_other', 'article_fixture']) {
        pending = null;
        await catalog.selectArticle(id, {initial: true, updateHistory: false});
        await pending;
        targets.push(state.chatPanel.target().resident_id);
      }
      return targets;
    });
    assert.deepEqual(restoredTargets, ['resident_article_fixture', 'resident_article_other', 'resident_article_fixture'],
      'initial selection, switching Articles and returning must resolve their default Residents');
    assert.deepEqual(await page.evaluate(() => writes), [], 'restoring a default discussion only reads its binding');
    // A background snapshot can extend a reply that already fills the viewport.
    // The paragraph under the reader's eyes must stay put while its tail grows.
    await page.evaluate(() => {
      window.showReply = count => state.chatPanel.applySnapshot({
        ...state.chatPanel.snapshot(),
        messages: [{ message_id: 'long-reply', role: 'agent', content_parts: [{
          type: 'text', text: Array.from({length: count}, (_, i) => 'Paragraph ' + i).join('\n\n'),
        }] }],
      });
      showReply(120);
    });
    const messageViewport = page.locator('#articleChatWorkspace .chatRoundViewport > .paneBody');
    await messageViewport.hover();
    const atBottom = () => {
      const el = state.chatController.els.messages;
      return el.scrollHeight - el.clientHeight - el.scrollTop <= 1;
    };
    await page.mouse.wheel(0, 15000);
    await page.waitForFunction(atBottom);
    await page.mouse.wheel(0, -800);
    await page.waitForFunction(() => { const el = state.chatController.els.messages; return el.scrollHeight - el.clientHeight - el.scrollTop > 100; });
    const place = await page.evaluate(async () => {
      const viewport = state.chatController.els.messages;
      const offset = () => viewport.querySelector('[data-message-key="long-reply"]').getBoundingClientRect().top
        - viewport.getBoundingClientRect().top;
      const before = offset();
      showReply(200);
      await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
      return {before, after: offset()};
    });
    assert.ok(place.before < 0 && Math.abs(place.after - place.before) <= 1,
      'extending a reply must preserve its reading offset: ' + JSON.stringify(place));
    await page.mouse.wheel(0, 15000);
    await page.waitForFunction(atBottom);
    const idleTop = await messageViewport.evaluate(el => el.scrollTop);
    await page.evaluate(() => showReply(230));
    const afterSnapshot = await messageViewport.evaluate(el => ({top: el.scrollTop, gap: el.scrollHeight - el.clientHeight - el.scrollTop}));
    assert.ok(Math.abs(afterSnapshot.top - idleTop) <= 1 && afterSnapshot.gap > 100,
      'a reader at the bottom stays put as the reply grows');
    await page.mouse.wheel(0, 15000);
    await page.waitForFunction(atBottom);
    const streamTop = await messageViewport.evaluate(el => el.scrollTop);
    await page.evaluate(async () => {
      const text = Array.from({length: 120}, (_, i) => 'Streaming line ' + i).join('\n');
      state.chatController.setRuntime([{kind: 'assistant_preview', content: text}], true);
      await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
    });
    assert.ok(await messageViewport.evaluate((el, top) => Math.abs(el.scrollTop - top) <= 1 &&
      el.scrollHeight - el.clientHeight - el.scrollTop > 0, streamTop), 'a live reply must not move an idle reader');
    await page.evaluate(() => layout.setToolVisible(false, 'chat'));
    await page.reload();
    await page.evaluate(setup, { boundChat: true });
    assert.equal(await page.evaluate(() => layout.currentArticleWorkbench().isPanelVisible('chat')), false, 'restore keeps a hidden tool hidden');
    await page.evaluate(() => layout.setSideView('files'));
    await page.reload();
    await page.evaluate(setup);
    assert.equal(await page.evaluate(() => state.sideView), 'files', 'switching away from Chat is also remembered');
    assert.equal(await page.evaluate(() => layout.currentArticleWorkbench().getPanel('files').isVisible()), true);
    await page.evaluate(() => layout.setToolVisible(false, 'files'));
    await page.reload();
    await page.evaluate(setup, { boundChat: true, sideView: 'chat' });
    assert.equal(await page.evaluate(() => state.sideView), 'chat', 'an explicit Chat link overrides the saved view');
    assert.equal(await page.evaluate(() => layout.currentArticleWorkbench().getPanel('chat').isVisible()), true, 'explicit Chat opens its panel');
    await page.evaluate(() => PortalState.storage.writeJson('portal.articleWorkspace.layout', { sideView: 'obsolete', fileTreeHeight: 180 }));
    await page.reload();
    await page.evaluate(setup);
    assert.equal(await page.evaluate(() => state.sideView), 'files', 'unknown saved views fall back to the file tree');
    assert.equal(await page.evaluate(() => PortalState.storage.readJson('portal.articleWorkspace.layout').fileTreeHeight), 180, 'view persistence preserves other layout settings');

    // Restore a user's writing layout and named proof preset with current panel IDs.
    const proofHidden = ['files', 'favorites', 'search', 'git', 'chat', 'settings', 'library'];
    await page.evaluate(proofHidden => {
      const {split, stack} = PortalWorkbench.model;
      const saved = layout.currentArticleWorkbench().getState();
      saved.layout = split('horizontal', [stack(proofHidden, 'search'), stack(['editor']), stack(['output'])], [320, 840, 600]);
      saved.hidden = []; saved.collapsed = [];
      saved.savedWorkspaces = {proof: {name: 'Proof view', layout: split('horizontal', [stack(['editor']), stack(['output'])]), hidden: proofHidden}};
      layout.currentArticleWorkbench().destroy();
      PortalWorkbench.storage.createUserStore({kind: 'workbench', id: 'article-workspace', user: 'article-context-fixture'}).replace(saved);
      PortalState.storage.writeJson('portal.articleWorkspace.layout', {sideView: 'search'});
    }, proofHidden);
    await page.reload(); await page.evaluate(setup);
    assert.deepEqual(await page.evaluate(() => layout.currentArticleWorkbench().getLayout().weights), [320, 840, 600]);
    assert.deepEqual(await page.evaluate(() => [...state.visibleTools]), ['search']);
    assert.deepEqual(await page.evaluate(() => layout.currentArticleWorkbench().getState().savedWorkspaces.proof.hidden), proofHidden);
    assert.equal(await page.locator('[data-portal-workbench-tab="navigation"]').count(), 0);

    // The left column may hold multiple groups. Ctrl+B controls the column,
    // including the active tool in each group, while a right-hand Chat stays put.
    await page.evaluate(async () => {
      const wb = layout.currentArticleWorkbench(), {split, stack} = PortalWorkbench.model;
      wb.applyWorkspace({layout: split('horizontal', [
        split('vertical', [stack(['files', 'favorites', 'library'], 'files'), stack(['search', 'git', 'settings'], 'git')], [420, 360]),
        stack(['editor']), split('vertical', [stack(['output']), stack(['chat'])]),
      ], [320, 840, 600])});
      await layout.setSideView('chat');
      state.chatController.setDraftText('Independent chat draft');
      document.getElementById('articleGitMessage').value = 'Keep my commit message';
      window.sidebarRoots = ['files', 'git'].map(id => wb.getPanel(id).root);
    });
    const columnLayout = await page.evaluate(() => layout.currentArticleWorkbench().getLayout());
    const columnWidth = await page.locator('[data-article-panel="files"]').evaluate(el => el.getBoundingClientRect().width);
    assert.deepEqual(await page.evaluate(() => [...state.visibleTools].sort()), ['chat', 'files', 'git']);
    await page.locator('[data-article-view="files"]').focus();
    await page.keyboard.press('Control+b');
    assert.deepEqual(await page.evaluate(() => [...state.visibleTools]), ['chat'], 'both left groups retract together');
    assert.match(await page.evaluate(() => state.chatController.payload().text), /Independent chat draft/);
    await page.keyboard.press('Meta+b');
    assert.deepEqual(await page.evaluate(() => [...state.visibleTools].sort()), ['chat', 'files', 'git']);
    assert.equal(await page.locator('#articleGitMessage').inputValue(), 'Keep my commit message');
    assert.equal(await page.evaluate(() => sidebarRoots.every((root, index) => root === layout.currentArticleWorkbench().getPanel(['files', 'git'][index]).root)), true);
    assert.deepEqual(await page.evaluate(() => layout.currentArticleWorkbench().getLayout()), columnLayout);
    assert.ok(Math.abs(await page.locator('[data-article-panel="files"]').evaluate(el => el.getBoundingClientRect().width) - columnWidth) < 2);
    await page.locator('[data-article-view="search"]').click();
    await page.locator('#articleGlobalSearchInput').fill('keep this search');
    await page.locator('[data-article-view="search"]').focus();
    await page.keyboard.press('Control+b');
    assert.deepEqual(await page.evaluate(() => [...state.visibleTools]), ['chat']);
    await page.keyboard.press('Control+b');
    assert.deepEqual(await page.evaluate(() => [...state.visibleTools].sort()), ['chat', 'files', 'search'], 'each group restores its active tool');
    assert.equal(await page.locator('#articleGlobalSearchInput').inputValue(), 'keep this search');
    await page.keyboard.press('Control+b');
    await page.reload(); await page.evaluate(setup, {boundChat: true});
    assert.deepEqual(await page.evaluate(() => [...state.visibleTools]), ['chat'], 'every collapsed left group persists across reload');
    await page.locator('[data-article-view="search"]').focus();
    await page.keyboard.press('Meta+b');
    assert.deepEqual(await page.evaluate(() => [...state.visibleTools].sort()), ['chat', 'files', 'search']);
    // Follow the visible sidebar past an older collapsed tool column. A new
    // rail choice replaces Ctrl+B's previous restore target.
    await page.evaluate(() => {
      const {split, stack} = PortalWorkbench.model;
      layout.currentArticleWorkbench().applyWorkspace({layout: split('horizontal', [
        stack(['files', 'search']), stack(['favorites', 'git'], 'git'), stack(['editor']), stack(['chat']),
      ], [260, 260, 700, 320]), collapsed: ['git'], hidden: ['output', 'library', 'settings']});
    });
    await page.locator('[data-article-view="files"]').focus();
    await page.keyboard.press('Control+b');
    assert.deepEqual(await page.evaluate(() => [...state.visibleTools]), ['chat']);
    await page.locator('[data-article-view="git"]').click();
    assert.deepEqual(await page.evaluate(() => [...state.visibleTools].sort()), ['chat', 'git']);
    await page.keyboard.press('Control+b');
    assert.deepEqual(await page.evaluate(() => [...state.visibleTools]), ['chat'],
      'Ctrl+B closes the visible Git group instead of reopening the old file tree');
    await page.keyboard.press('Control+b');
    assert.deepEqual(await page.evaluate(() => [...state.visibleTools].sort()), ['chat', 'git'],
      'only the group just closed by Ctrl+B is restored');
    await page.keyboard.press('Control+b');
    await page.reload(); await page.evaluate(setup, {boundChat: true});
    await page.locator('[data-article-view="git"]').focus();
    await page.keyboard.press('Meta+b');
    assert.deepEqual(await page.evaluate(() => [...state.visibleTools].sort()), ['chat', 'git'],
      'reload retains the subset to restore, without opening previously collapsed Files');
    // Closing another tool using its rail button must not resurrect an old
    // shortcut target either.
    await page.locator('[data-article-view="git"]').click();
    await page.locator('[data-article-view="search"]').click();
    await page.locator('[data-article-view="search"]').click();
    await page.keyboard.press('Control+b');
    assert.deepEqual(await page.evaluate(() => [...state.visibleTools].sort()), ['chat', 'search']);
    await page.keyboard.press('Control+b');
    await page.locator('[data-article-view="favorites"]').click();
    await page.keyboard.press('Control+b');
    assert.deepEqual(await page.evaluate(() => [...state.visibleTools]), ['chat']);
    await page.keyboard.press('Control+b');
    assert.deepEqual(await page.evaluate(() => [...state.visibleTools].sort()), ['chat', 'favorites']);
    await page.evaluate(() => {
      const {split, stack} = PortalWorkbench.model;
      layout.currentArticleWorkbench().applyWorkspace({layout: split('horizontal', [stack(['editor', 'git'], 'git'), stack(['files']), stack(['output'])]),
        hidden: ['favorites', 'search', 'settings', 'chat', 'library']});
    });
    await page.locator('[data-article-view="git"]').focus();
    await page.keyboard.press('Control+b');
    assert.equal(await page.evaluate(() => layout.canToggleArticleSidebar()), false, 'content groups and right-side tools are not the left sidebar');
    assert.deepEqual(await page.evaluate(() => [...state.visibleTools].sort()), ['files', 'git']);
    assert.deepEqual(errors, [], 'no page errors after reloads');
    assert.deepEqual(await page.evaluate(() => writes), [], 'restoring Chat sends no message');
    console.log('PASS: Article tools detach right/bottom, regroup and persist with real Chat drafts, references and independent visibility');
  } finally {
    await browser?.close();
    await new Promise(resolve => server.close(resolve));
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
