'use strict';

// Production Article host, Chat panel and runtime controller; isolated transport.
// One Chromium. No live Resident, message, settings or model task is created.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const http = require('node:http');
const { chatWorkspaceScripts } = require("../../../core/javascript/chat_workspace_modules.cjs");
const { portalWorkbenchScripts } = require("../../../core/javascript/portal_workbench_scripts.cjs");
const { pageScript } = require("../../../core/javascript/chat_workspace_bundle.cjs");
const repo = path.resolve(__dirname, "../../../..");
const { chromium } = require(path.resolve(__dirname, "../../../../management_portal/features/test_framework/tau_runtime/node_modules/playwright"));
const modules = ['portal_state.js', 'portal_page_state.js', 'portal_text.js', 'portal_i18n.js',
  'portal_ui_primitives.js', 'portal_ui.js', 'portal_overlay.js', 'portal_resource_chips.js',
  'portal_image_editor.js', 'portal_editor_open_service.js', 'portal_command_registry.js',
  'portal_workbench_context.js', ...portalWorkbenchScripts(), 'portal_resident_service.mjs',
  'portal_resident_runtime_controller.js', 'resident_protocol.js', ...chatWorkspaceScripts(), 'article_workspace_chat.js'];
const routes = JSON.parse(fs.readFileSync(0, 'utf8')).routeScript;

(async () => {
  const server = http.createServer((req, res) => {
    const name = new URL(req.url, 'http://fixture').pathname.slice(1);
    let body, type = 'text/javascript';
    if (!name) {
      type = 'text/html';
      body = '<!doctype html><meta charset="utf-8"><span id="portalUsername">alice</span><main id="articleChatWorkspace"></main>' +
        '<script src="/routes.js"></script>' + modules.map(n => `<script src="/${n}"></script>`).join('');
    } else if (name === 'routes.js') body = routes;
    else if (name === 'static/chat_workspace_forward_dialog.mjs') body = fs.readFileSync(path.join(repo, 'management_portal', name));
    else if (modules.includes(name)) body = pageScript(name);
    res.writeHead(body === undefined ? 404 : 200, { 'Content-Type': type }); res.end(body ?? 'unexpected request');
  });
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
  let browser;
  try {
    browser = await chromium.launch({ headless: true });
    const page = await browser.newPage();
    const errors = [];
    page.on('pageerror', error => errors.push(error.message));
    const origin = `http://127.0.0.1:${server.address().port}`;
    await page.route('**/*', route => route.request().url().startsWith(origin + '/') ? route.continue() : route.abort());
    await page.goto(origin);
    await page.evaluate(async () => {
      window.PortalIdentity = { username: () => 'alice' };
      window.calls = []; window.menus = []; window.sent = []; window.notices = [];
      window.bindings = {}; window.model = 'fixture-model'; window.failPrepare = false; window.holdPrepare = false;
      window.prepareFault = ''; window.loadFailures = 0; window.holdConfirmation = false;
      window.snapshot = { messages: [], controls: { can_send: true }, queue: { items: [] } };
      window.detail = id => ({ resident: { resident_id: id, lineage_id: 'lineage_fixture', backend: 'codex' },
        backend_capabilities: { runtime_capabilities: { settings: ['model'] } },
        allows: { UpdateResidentSettings: true }, runtime_settings: { model },
        chat_workspace: { schema: 'portal.chat_workspace.v3', messages: [],
          target: { kind: 'resident', id }, header: { title: 'Article discussion' },
          capabilities: ['runtime_settings'], actions: { runtime_settings: {} },
          composer: { can_send: true, runtime_backend: 'codex', runtime_settings: { model } } } });
      window.PortalUI.toast = (message, tone) => notices.push({ message: String(message), tone });
      window.PortalNav = { openResidentMenu: async options => menus.push(options.residentId) };
      window.PortalInstructionClient = { execute: async (instruction, body, options) => {
        if (instruction === 'ListResidentInputHistory') return { entries: [] };
        if (instruction === 'GetKnowledgeChat') {
          const kb = body.kb_id;
          calls.push({ read: kb });
          if (holdConfirmation) await new Promise(resolve => { window.releaseConfirmation = resolve; });
          return bindings[kb] || { binding_state: 'unbound', initial_context: { context_text: kb },
            chat_workspace: { schema: 'portal.chat_workspace.v3', target: { kind: 'knowledge_item', id: kb },
              header: { title: 'Article discussion' }, messages: [],
              composer: { can_send: true, history_scope: 'article:' + kb, meta: '模型：尚未创建对话，可先点击设置选择' } } };
        }
        if (instruction === 'PrepareKnowledgeChat') {
          if (!options.idempotencyKey) throw new Error('Missing prepare key');
          calls.push({ prepare: body });
          if (holdPrepare) await new Promise(resolve => { window.releasePrepare = resolve; });
          if (failPrepare) throw new Error('Settings preparation failed');
          if (prepareFault === 'forbidden') throw Object.assign(new Error('Forbidden'), { status: 403 });
          if (prepareFault === 'before-commit') throw new TypeError('Load failed');
          const identity = bindings[body.kb_id] ||= { resident_id: 'resident_' + body.kb_id, initial_context: { context_text: body.kb_id } };
          if (prepareFault === 'after-commit') throw new TypeError('Load failed');
          return identity;
        }
        throw new Error('Unexpected instruction: ' + instruction);
      } };
      window.PortalResidentProjection = { load: async id => detail(id), subscribe: () => () => {} };
      window.PortalResidentRuntimeController = PortalResidentRuntimeController.create({ service: {
        projection: async ({ residentId }) => detail(residentId),
        runtimeSettings: async residentId => ({ settings: { model },
          runtime_settings_access: 'available', runtime_settings_resident_id: residentId,
          runtime_settings_revision: { fixture: 1 } }),
        runtimeCatalog: async () => ({ runtime_capabilities: { settings: ['model'] } }),
        observeSessionRestart: () => () => {}, sessionRestartOptions: async () => ({}),
      } });
      window.PortalResidentProtocol = { ...PortalResidentProtocol,
        acquire: id => ({
          // Only fail the initial chat load. Other consumers also read the Resident projection.
          load: async options => {
            if (options?.resume) {
              calls.push({ load: id });
              if (loadFailures > 0) { loadFailures--; throw new TypeError('Load failed'); }
            }
            return snapshot;
          },
          snapshot: () => snapshot, destroy() {},
        }),
        sendInput: async (body, options) => {
          await options.prepare(body, snapshot); sent.push(body);
          return { message_id: body.message.message_id };
        },
      };
      window.state = { selectedId: 'article_a' };
      const deps = Object.fromEntries(PortalArticleWorkspaceChat.dependencies.map(key => [key, () => null]));
      window.host = PortalArticleWorkspaceChat.createChat({ ...deps, state,
        $: id => document.getElementById(id), selectedArticle: () => ({ title: 'Article', canonical_root: '/fixture' }),
        showToast: PortalUI.toast,
      });
      await host.loadArticleChat();
      window.panel = state.chatPanel;
    });
    const menu = () => page.locator('#articleWorkspaceChatMenu');
    assert.equal(await page.evaluate(() => calls.filter(c => c.prepare).length), 0, 'reading must not create a Resident');
    assert.match(await page.locator('#articleChatWorkspace').innerText(), /模型：尚未创建对话/);
    await page.evaluate(() => {
      panel.workspace.setDraftText('unsent draft', [{ name: 'note.txt', mime: 'text/plain', data_url: 'data:text/plain;base64,WA==' }]);
      panel.workspace.setRefs({ skills: ['shared/plan'] }); holdPrepare = true;
      window.expectedDraft = panel.workspace.draftText();
    });
    await menu().click(); await menu().click();
    assert.equal(await page.evaluate(() => calls.filter(c => c.prepare).length), 1, 'double click prepares once');
    await page.evaluate(() => { holdPrepare = false; releasePrepare(); });
    await page.waitForFunction(() => menus.length === 1 || notices.length > 0);
    assert.deepEqual(await page.evaluate(() => notices), [], 'settings preparation succeeds');
    assert.deepEqual(await page.evaluate(() => menus), ['resident_article_a']);
    assert.deepEqual(await page.evaluate(() => calls.find(c => c.prepare).prepare), { kb_id: 'article_a', purpose: 'settings' });
    assert.equal(await page.evaluate(() => sent.length), 0, 'opening settings sends no message');
    assert.equal(await page.evaluate(() => panel.workspace.draftText()), await page.evaluate(() => expectedDraft));
    assert.equal(await page.evaluate(() => panel.workspace.attachments()[0].name), 'note.txt');
    assert.deepEqual(await page.evaluate(() => [...panel.workspace.refs().skills]), ['shared/plan']);
    await page.waitForFunction(() => document.querySelector('.composerRuntimeLabel')?.textContent === 'fixture-model');
    await menu().click();
    assert.equal(await page.evaluate(() => calls.filter(c => c.prepare).length), 1, 'bound settings reuses Resident');
    await page.evaluate(async () => { state.selectedId = 'article_b'; await host.loadArticleChat(); failPrepare = true; panel.workspace.setDraftText('keep on error'); });
    await menu().click();
    await page.waitForFunction(() => notices.some(n => n.message.includes('Settings preparation failed')));
    assert.equal(await page.evaluate(() => panel.workspace.draftText()), 'keep on error');
    await page.evaluate(() => { failPrepare = false; holdPrepare = true; });
    await menu().click();
    await page.waitForFunction(() => panel.preparingResident);
    // A new article can prepare immediately, even while the previous POST is
    // still in flight. Its acknowledgement must survive the old completion.
    await page.evaluate(async () => {
      state.selectedId = 'article_c';
      await host.loadArticleChat();
      panel.workspace.setDraftText('other article draft');
      window.releasePrevious = releasePrepare;
      holdPrepare = false;
    });
    await menu().click();
    await page.waitForFunction(() => menus.at(-1) === 'resident_article_c');
    await page.evaluate(() => releasePrevious());
    await page.waitForFunction(() => !panel.preparingResident);
    assert.equal(await page.evaluate(() => menus.includes('resident_article_b')), false, 'late settings cannot open the previous Article');
    assert.equal(await page.evaluate(() => panel.workspace.draftText()), 'other article draft');
    await menu().click();
    await page.waitForFunction(() => menus.at(-1) === 'resident_article_c');
    assert.equal(await page.evaluate(() => panel.workspace.draftText()), 'other article draft');
    await page.evaluate(async () => { state.selectedId = 'article_d'; await host.loadArticleChat(); panel.workspace.setDraftText('first real question'); await panel.send(); });
    assert.equal(await page.evaluate(() => sent.length), 1, 'first send still delivers exactly once');
    assert.equal(await page.evaluate(() => sent[0].resident_id), 'resident_article_d');
    assert.match(await page.evaluate(() => sent[0].message.content_parts.find(p => p.type === 'context_reference').context.context_text), /Article: article_d/);
    assert.equal(await page.evaluate(() => panel.workspace.draftText()), '', 'successful send clears migrated draft');

    // The server commits preparation but the browser loses the response.
    await page.evaluate(async () => {
      state.selectedId = 'article_lost'; await host.loadArticleChat();
      panel.workspace.setDraftText('lost response draft', [{ name: 'keep.txt', mime: 'text/plain', data_url: 'data:text/plain;base64,WA==' }]);
      panel.workspace.setRefs({ skills: ['shared/recovery'] }); window.recoveryDraft = panel.workspace.draftText();
      prepareFault = 'after-commit'; loadFailures = 1;
    });
    await menu().click();
    await page.waitForFunction(() => menus.at(-1) === 'resident_article_lost');
    assert.equal(await page.evaluate(() => calls.filter(c => c.prepare?.kb_id === 'article_lost').length), 1, 'lost response never repeats POST');
    assert.equal(await page.evaluate(() => calls.filter(c => c.read === 'article_lost').length), 2, 'confirms committed binding by read');
    assert.equal(await page.evaluate(() => calls.filter(c => c.load === 'resident_article_lost').length), 2, 'transient initial load retries once');
    assert.equal(await page.evaluate(() => panel.workspace.draftText()), await page.evaluate(() => recoveryDraft));
    assert.equal(await page.evaluate(() => panel.workspace.attachments()[0].name), 'keep.txt');
    assert.deepEqual(await page.evaluate(() => [...panel.workspace.refs().skills]), ['shared/recovery']);
    assert.equal(await page.evaluate(() => sent.length), 1, 'recovery does not send');

    await page.evaluate(async () => {
      prepareFault = ''; state.selectedId = 'article_load'; await host.loadArticleChat();
      panel.workspace.setDraftText('retry loading'); loadFailures = 2;
    });
    await menu().click();
    await page.waitForFunction(() => notices.some(n => n.message.includes('Resident 已准备，但对话加载失败')));
    assert.equal(await page.evaluate(() => calls.filter(c => c.load === 'resident_article_load').length), 2, 'persistent disconnect has bounded retry');
    assert.equal(await page.evaluate(() => panel.workspace.draftText()), 'retry loading');
    assert.equal(await page.evaluate(() => panel.protocol), null);
    await menu().click();
    await page.waitForFunction(() => menus.at(-1) === 'resident_article_load').catch(async error => {
      console.error('Retry state:', JSON.stringify(await page.evaluate(() => ({
        target: panel.target(), protocolInstalled: Boolean(panel.protocol),
        preparing: panel.preparingResident, pendingSurface: Boolean(panel.pendingSurfaceBinding),
        menus, notices, calls: calls.filter(call => call.read === 'article_load'
          || call.load === 'resident_article_load' || call.prepare?.kb_id === 'article_load'),
      }))));
      throw error;
    });
    assert.equal(await page.evaluate(() => calls.filter(c => c.prepare?.kb_id === 'article_load').length), 1, 'manual retry loads existing Resident');
    assert.equal(await page.evaluate(() => Boolean(panel.protocol)), true);
    assert.equal(await page.evaluate(() => panel.workspace.draftText()), 'retry loading');
    await page.evaluate(() => panel.send());
    assert.equal(await page.evaluate(() => sent.length), 2, 'retry then send delivers exactly once');
    assert.match(await page.evaluate(() => sent.at(-1).message.content_parts.find(p => p.type === 'context_reference').context.context_text), /Article: article_load/);

    // No confirmed binding: retain the unbound draft and require explicit retry.
    await page.evaluate(async () => {
      state.selectedId = 'article_unconfirmed'; await host.loadArticleChat();
      panel.workspace.setDraftText('not confirmed'); prepareFault = 'before-commit';
    });
    await menu().click();
    await page.waitForFunction(() => !panel.preparingResident && notices.some(n => n.message.includes('结果未确认')));
    assert.equal(await page.evaluate(() => panel.target().resident_id || ''), '');
    assert.equal(await page.evaluate(() => panel.workspace.draftText()), 'not confirmed');
    assert.equal(await page.evaluate(() => calls.filter(c => c.prepare?.kb_id === 'article_unconfirmed').length), 1);
    await page.evaluate(() => { prepareFault = ''; });
    await menu().click();
    await page.waitForFunction(() => menus.at(-1) === 'resident_article_unconfirmed');

    // A server refusal is authoritative even when a concurrent binding exists.
    await page.evaluate(async () => {
      state.selectedId = 'article_denied'; await host.loadArticleChat();
      bindings.article_denied = { resident_id: 'resident_article_denied' }; prepareFault = 'forbidden';
    });
    await menu().click();
    await page.waitForFunction(() => notices.some(n => n.message.includes('Forbidden')));
    assert.equal(await page.evaluate(() => calls.filter(c => c.read === 'article_denied').length), 1, '403 cannot be recovered through a binding read');
    assert.equal(await page.evaluate(() => menus.includes('resident_article_denied')), false);

    // Navigation while confirming a lost response cannot bind the old article.
    await page.evaluate(async () => {
      prepareFault = ''; state.selectedId = 'article_stale'; await host.loadArticleChat();
      prepareFault = 'after-commit'; holdConfirmation = true;
    });
    await menu().click();
    await page.waitForFunction(() => Boolean(window.releaseConfirmation));
    await page.evaluate(async () => {
      holdConfirmation = false; prepareFault = ''; state.selectedId = 'article_final';
      await host.loadArticleChat(); panel.workspace.setDraftText('current article'); releaseConfirmation();
    });
    await page.waitForFunction(() => !panel.preparingResident);
    assert.equal(await page.evaluate(() => menus.includes('resident_article_stale')), false);
    assert.equal(await page.evaluate(() => panel.target().resident_id || ''), '');
    assert.equal(await page.evaluate(() => panel.workspace.draftText()), 'current article');
    // Open the returned child through the ordinary message-fork action.
    await page.evaluate(async () => {
      state.selectedId = 'article_d'; await host.loadArticleChat();
      panel.workspace.setDraftText('parent draft');
      window.PortalSocietyService = { createClient: () => ({
        loadLineage: async () => ({nodes: [{id: panel.target().resident_id}]}),
        branchNode: async body => { window.forkRequest = body; return {resident_id: 'resident_child'}; },
      }) };
      panel.workspace.setMessages([{id:'cutoff',role:'human',content:'fork here'}]);
      await panel.messageAction('fork-current', 'cutoff');
    });
    const paneRoots = page.locator('#articleChatWorkspace .portalChatWorkspaceRoot');
    assert.equal(await paneRoots.count(), 2);
    await page.addStyleTag({path: path.join(repo, 'management_portal/features/article/static/article_workspace.css')});
    await page.evaluate(() => {
      const root = document.getElementById('articleChatWorkspace');
      root.className = 'articleChatPanel';
      root.style.cssText = 'width:860px;height:700px';
    });
    const boxes = () => paneRoots.evaluateAll(roots => roots.map(node => node.getBoundingClientRect().toJSON()));
    let [first, second] = await boxes();
    assert.ok(second.left >= first.right && first.height > 250, 'wide chat shows both panels side by side');
    await page.locator('#articleChatWorkspace').evaluate(root => root.style.width = '480px');
    [first, second] = await boxes();
    assert.ok(second.top >= first.bottom && first.height > 250, 'narrow chat keeps both panels stacked');
    assert.equal(await page.evaluate(() => forkRequest.message.message_id), 'cutoff');
    await page.evaluate(async () => {
      const child = await host.loadArticleChat();
      child.setDraftText('child draft');
      host.addArticleChatReference({article_id:'article_d',file:{path:'main.tex'}});
      if (child.target().resident_id !== 'resident_child' || !child.attachments().length || panel.workspace.attachments().length)
        throw Error('Reference did not stay in the active branch');
      child.element('send').click();
    });
    await page.waitForFunction(() => sent.at(-1)?.resident_id === 'resident_child');
    assert.equal(await page.evaluate(() => panel.workspace.draftText()), 'parent draft');
    await page.evaluate(async () => {
      panel.workspace.focusComposer();
      if ((await host.loadArticleChat()).target().resident_id !== panel.target().resident_id)
        throw Error('Parent focus did not select its own workspace');
      await panel.send();
    });
    assert.equal(await page.evaluate(() => sent.at(-1).resident_id), 'resident_article_d');
    await page.evaluate(async () => {
      state.selectedId = 'article_a'; await host.loadArticleChat();
    });
    assert.equal(await paneRoots.count(), 1);
    await page.evaluate(async () => { state.selectedId = 'article_d'; await host.loadArticleChat(); });
    await page.waitForFunction(() => document.querySelectorAll('.articleChatPanes > section').length === 2);
    await page.getByRole('button', {name:'关闭此对话面板'}).click();
    assert.equal(await paneRoots.count(), 1);
    // Choosing an existing Resident must only open it, without a fork or a send.
    await page.evaluate(() => {
      window.PortalResidentService = {...PortalResidentService, forwardTargets: async query =>
        query.lineageId ? {targets:[{resident_id:'resident_child',title:'Child'}]}
        : query.scopeId ? {lineages:[{id:'lineage_fixture'}]} : {scopes:[{id:'project'}]}};
      window.sentBeforePicker = sent.length;
    });
    await page.getByRole('button', {name:'打开 Resident 对话'}).click();
    await page.locator('[data-resident-forward-submit]').click();
    await page.waitForFunction(() => !document.querySelector('.residentForwardOverlay:not([hidden])'));
    assert.equal(await paneRoots.count(), 2);
    assert.equal(await page.evaluate(() => sent.length === sentBeforePicker), true);
    assert.deepEqual(errors, []);
    console.log('PASS: Article settings, lost-response reconciliation, bounded load recovery, draft/context preservation, refusal and navigation');
  } finally {
    await browser?.close();
    await new Promise(resolve => server.close(resolve));
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
