const {isStaticPath, staticPath} = require("../../support/frontend_fixture_paths.cjs");
const assert = require('node:assert/strict');
const fs = require('node:fs');
const http = require('node:http');
const path = require('node:path');
const {execFileSync} = require('node:child_process');
const {chromium, webkit} = require("../../../management_portal/features/test_framework/tau_runtime/node_modules/playwright");
const portal = path.resolve(__dirname, '../../../management_portal');
const python = source => execFileSync(process.env.TFI_TEST_PYTHON || 'python3', ['-c', source],
  {cwd: path.dirname(portal), encoding: 'utf8'});
const published = process.argv.includes('--published');
const shipped = published ? JSON.parse(fs.readFileSync(path.join(portal, 'web/module_graph.json'), 'utf8')).documents.inline : {};
const html = python([
  'from management_portal.web import frontend_assets, frontend_publication',
  'from management_portal.web import frontend_manifest, http_static_files, page_bootstrap',
  'import sys',
  published ? 'frontend_publication._release = frontend_publication.Publications(frontend_assets.ROOT)' : '',
  'with frontend_publication.request():',
  '    document = frontend_assets.template("lineage.html")',
  '    document = frontend_manifest.expand_feature_pages(document)',
  '    document = frontend_manifest.declare_workbench_entry(document, "/lineage")',
  '    sys.stdout.buffer.write(page_bootstrap.inject_page_bootstrap(frontend_manifest.inject(http_static_files._version_static_asset_urls(document))))',
].join('\n'));
const routes = python('from management_portal.resources.portal import portal_route_script; print(portal_route_script().decode())');
const team = {lineage_id:'lineage_0123456789ab', title:'Browser fixture team', revision:1, nodes:[], edges:[]};
const sidebar = {ready:true, residents:[], lineages:[team], principal_hierarchy:{projects:[], user_residents:[]}};
const server = http.createServer(async (request, response) => {
  const {pathname} = new URL(request.url, 'http://fixture');
  if (pathname === '/lineage') {
    response.setHeader('Content-Type', 'text/html');
    return response.end(html);
  }
  if (pathname === '/hatg-panel.html') {
    response.setHeader('Content-Type', 'text/html');
    return response.end(fs.readFileSync(path.join(portal, 'web/templates/hatg-panel.html')));
  }
  if (pathname === '/static/portal_resource_routes.js') {
    response.setHeader('Content-Type', 'text/javascript');
    return response.end(routes);
  }
  if (pathname.startsWith('/static/')) {
    const asset = shipped[pathname.slice(1)];
    if (typeof asset === 'string') {
      response.setHeader('Content-Type', pathname.endsWith('.css') ? 'text/css' : pathname.endsWith('.json') ? 'application/json' : 'text/javascript');
      return response.end(asset);
    }
    const file = staticPath(pathname);
    if (isStaticPath(file) && fs.existsSync(file) && fs.statSync(file).isFile()) {
      const type = file.endsWith('.json') ? 'application/json' : file.endsWith('.css') ? 'text/css' : file.endsWith('.svg') ? 'image/svg+xml' : 'text/javascript';
      response.setHeader('Content-Type', type);
      return response.end(fs.readFileSync(file));
    }
    response.statusCode = 404;
    return response.end();
  }
  let result = {};
  if (pathname === '/api/instructions/execute') {
    let raw = '';
    for await (const chunk of request) raw += chunk;
    const {instruction} = JSON.parse(raw);
    if (instruction === 'GetResidentSidebar') result = sidebar;
    if (instruction === 'GetLineage') result = {lineage:team};
    if (instruction === 'GetSharedState') result = {value:null};
  }
  const data = pathname === '/api/me' ? {username: 'fixture'}
    : pathname === '/api/users' ? []
    : pathname === '/api/agent-workbench/residents'
      ? sidebar
      : {schema: 'tfi.hatg-instruction-result.v2', status: 'committed', result};
  response.setHeader('Content-Type', 'application/json');
  return response.end(JSON.stringify(data));
});
async function checkTerminalLayout(browser, origin) {
  const page = await browser.newPage();
  try {
    let releaseIdentity;
    const identityReady = new Promise(resolve => { releaseIdentity = resolve; });
    await page.route('**/api/me', async route => {
      await identityReady;
      await route.fulfill({json: {username:'fixture-admin', access:{allows:{CreateTerminal:true}}}});
    });
    const starts = [], closes = [];
    await page.route('**/local-terminal/**', route => {
      const action = new URL(route.request().url()).pathname.split('/').pop();
      const body = route.request().postDataJSON() || {};
      if (action === 'start') starts.push('fixture-shell-' + (starts.length + 1));
      if (body.action === 'close') closes.push(body.session_id);
      return route.fulfill({json:{session_id:body.session_id || starts.at(-1), alive:true, cursor:0}});
    });
    await page.goto(origin + '/lineage');
    releaseIdentity();
    await page.waitForFunction(() => window.PortalWorkbench?.get('lineage')?.getPanel('terminal'));
    const frame = page.locator('[data-portal-workbench-panel-frame] .portalWorkbenchTerminalPanel:visible');
    for (const mode of ['new-tab', 'side']) {
      await page.locator('.portalWorkbenchCustomizeButton:visible').first().click();
      const menu = page.locator('.portalWorkbenchMenu:visible');
      const options = menu.locator('.portalWorkbenchEditorOptions');
      if (!await options.evaluate(el => el.open)) await options.locator('summary').click();
      const add = menu.locator('[data-workbench-create-editor="terminal"][data-open-mode="' + mode + '"]');
      assert.equal(await add.count(), 1, 'terminal creation is offered after identity resolves');
      await Promise.all([page.waitForResponse(response => response.url().endsWith('/local-terminal/start')), add.click()]);
      await frame.waitFor({timeout:5000});
      await page.waitForFunction(() => document.querySelector('.portalWorkbenchTerminalPanel:not([hidden]) .xterm'));
      const stack = page.locator('.portalWorkbenchStack').filter({has:page.locator('.portalWorkbenchTerminalPanel:visible')});
      await stack.hover({position:{x:12, y:5}});
      await stack.locator('.portalWorkbenchTabSlot:has([aria-selected=true]) .portalWorkbenchTabClose').click({timeout:5000});
      await frame.waitFor({state:'hidden',timeout:5000});
    }
    assert.deepEqual(closes, starts);
    assert.equal(starts.length, 2);

    const member = await browser.newPage();
    try {
      await member.goto(origin + '/lineage');
      await member.waitForFunction(() => window.PortalWorkbench?.get('lineage')?.getPanel('chat'));
      await member.locator('.portalWorkbenchCustomizeButton:visible').first().click();
      assert.equal(await member.locator('[data-workbench-create-editor="terminal"]').count(), 0);
      assert.equal(await member.evaluate(() => PortalWorkbench.get('lineage').descriptors.has('terminal')), false);
    } finally { await member.close(); }
  } finally { await page.close(); }
}

async function checkSharedTerminalTab(browser, origin) {
  const page = await browser.newPage({viewport: {width: 1440, height: 900}, reducedMotion: 'reduce'});
  try {
    await page.route('**/api/me', route => route.fulfill({json: {
      username: 'fixture', access: {allows: {CreateTerminal: true}},
    }}));
    const closedSessions = [];
    await page.route('**/local-terminal/**', route => {
      const data = route.request().postDataJSON() || {};
      if (data.action === 'close') closedSessions.push(data.session_id);
      return route.fulfill({json: {session_id: 'fixture-shell', alive: true, cursor: 0}});
    });
    await page.goto(origin + '/lineage');
    await page.waitForFunction(() => window.PortalWorkbench?.get('lineage')?.getPanel('terminal'));
    await page.evaluate(() => {
      const wb = PortalWorkbench.get('lineage');
      wb.applyWorkspace({name: 'AMA', layout: PortalWorkbench.model.stack(['chat', 'terminal'], 'chat')});
      Object.defineProperty(Element.prototype, 'moveBefore', {value: undefined, configurable: true});
    });
    const chatFrame = await page.evaluateHandle(() => PortalWorkbench.get('lineage').descriptors.get('chat').element.parentElement);
    const chatDocument = await chatFrame.evaluateHandle(frame => {
      const embedded = document.createElement('iframe');
      embedded.hidden = true;
      frame.firstElementChild.append(embedded);
      return embedded.contentDocument;
    });
    const tab = page.locator('[data-portal-workbench-tab="terminal"]');
    const closeTab = async tab => {
      await tab.locator('xpath=ancestor::section[1]').hover({position: {x: 12, y: 3}});
      await tab.locator('..').getByRole('button', {name: /^Close |^关闭/}).click({timeout: 5000});
      await tab.waitFor({state: 'detached', timeout: 5000});
    };
    assert.equal(await tab.getAttribute('aria-selected'), 'false');
    await closeTab(tab);
    await page.locator('[data-workbench-restore-panel="terminal"]').click();
    assert.equal(await tab.getAttribute('aria-selected'), 'true');
    await closeTab(tab);
    const menu = page.locator('.portalWorkbenchMenu:visible');
    await page.locator('.portalWorkbenchCustomizeButton:visible').first().click();
    const options = menu.locator('.portalWorkbenchEditorOptions');
    if (!await options.evaluate(el => el.open)) await options.locator('summary').click();
    await menu.locator('[data-workbench-create-editor="terminal"][data-open-mode="new-tab"]').click();
    const added = page.locator('[data-portal-workbench-tab^="terminal-"]');
    const id = await added.getAttribute('data-portal-workbench-tab');
    await page.locator('.portalWorkbenchTerminalPanel:visible .xterm').waitFor();
    await closeTab(added);
    assert.equal(await page.evaluate(id => PortalWorkbench.get('lineage').descriptors.has(id), id), false);
    assert.ok(closedSessions.includes('fixture-shell'));
    assert.ok(await chatDocument.evaluate(doc => doc.defaultView?.frameElement?.contentDocument === doc));
    assert.ok(await chatFrame.evaluate(frame => frame === PortalWorkbench.get('lineage').descriptors.get('chat').element.parentElement));
    assert.equal(await page.locator('[data-portal-workbench-tab="chat"]').getAttribute('aria-selected'), 'true');
    await page.reload();
    await page.waitForFunction(() => window.PortalWorkbench?.get('lineage')?.getPanel('terminal'));
    assert.equal(await tab.count(), 0);
    assert.equal(await added.count(), 0);
  } finally { await page.close(); }
}

async function checkHiddenPanels(browser, origin, width) {
  const page = await browser.newPage({viewport: {width, height: 900}});
  try {
    await page.route('**/api/me', route => route.fulfill({json: {
      username: 'fixture', access: {allows: {CreateTerminal: true}},
    }}));
    await page.route('**/local-terminal/**', route => route.fulfill({json: {
      session_id: 'fixture-shell', alive: true, cursor: 0,
    }}));
    await page.goto(origin + '/lineage');
    await page.waitForFunction(() => window.PortalWorkbench?.get('lineage')?.getPanel('terminal'));
    const menu = page.locator('.portalWorkbenchMenu:visible');
    const button = page.locator('.portalWorkbenchCustomizeButton:visible').first();
    const frame = id => page.locator(`[data-portal-workbench-panel-frame="${id}"]`);
    const setVisible = async (id, visible) => {
      if (!await menu.isVisible()) await button.click();
      await menu.locator(`[data-workbench-panel-toggle="${id}"]`).setChecked(visible);
      if (await menu.isVisible()) await button.click();
    };
    const show = async id => {
      if (width === 620) return setVisible(id, true);
      await page.locator(`[data-workbench-restore-panel="${id}"]`).click();
    };
    await show('workshop');
    // Wait for the real workshop to install its closed popovers before the next layout change.
    await frame('workshop').locator('[data-workshop-view-menu]').first().waitFor({state: 'attached'});
    assert(await frame('workshop').isVisible());
    await button.click();
    const terminalToggle = menu.locator('[data-workbench-panel-toggle="terminal"]');
    await terminalToggle.press('Space');
    await frame('terminal').locator('.xterm').first().waitFor();
    // Rebuilding the menu and starting xterm must leave the checkbox usable.
    await page.waitForFunction(() => document.activeElement?.dataset.workbenchPanelToggle === 'terminal');
    await page.keyboard.press('Escape');
    assert(await button.evaluate(el => el === document.activeElement));
    assert.equal(await menu.count(), 0);
    await setVisible('terminal', false);
    await setVisible('workshop', false);
    await show('terminal');
    await frame('terminal').locator('.xterm').first().waitFor();
    await show('workshop');
    assert(await frame('workshop').isVisible());
    if (width === 620) {
      await button.click();
      await menu.locator('summary').click();
      await menu.locator('[data-workbench-create-editor="terminal"][data-open-mode="new-tab"]').click();
      await page.locator('[data-portal-workbench-panel-frame^="terminal-"]:visible .xterm').waitFor();
    }
  } finally { await page.close(); }
}

async function checkPreviewHistory(page) {
  const residentId = 'resident_0123456789ab';
  let responseStatus = 403;
  const reads = [];
  let waitForRead;
  await page.route('**/api/instructions/execute', async route => {
    const {instruction, arguments: args} = route.request().postDataJSON();
    if (instruction !== 'ReadResource' || !args.address.startsWith(residentId + '/file/')) return route.fallback();
    reads.push(args.address);
    if (waitForRead) await waitForRead();
    await route.fulfill({status: responseStatus, json: responseStatus === 403
      ? {status: 'failed', error: {code: 'instruction.forbidden', message: 'access denied'}}
      : {status: 'committed', result: {kind: 'markdown', text: 'fresh file from authorized read'}}});
  });
  const back = page.locator('#' + await page.evaluate(() => window.PortalWorkbench.get('lineage').getPanel('preview').ids.back));
  const selected = page.locator('#agentPreviewTabs [role="tab"][aria-selected="true"]');
  const openFile = async (name, mode) => {
    await page.evaluate(({residentId, name, mode}) => {
      const path = residentId + '/' + name;
      const document = {source: 'resident', residentId, path, title: name, kind: 'markdown', content: name};
      window.dispatchEvent(new CustomEvent('portal:open-agent-preview-document', {detail: {
        key: 'resident:' + residentId + ':' + residentId + ':' + name, path, title: name,
        residentId, sourceType: 'resident', mode, load: async () => document,
      }}));
    }, {residentId, name, mode});
    await selected.filter({hasText: name}).waitFor();
    await page.waitForFunction(name => document.getElementById('previewPath')?.textContent?.endsWith('/' + name), name);
  };
  await openFile('resident.md');
  await openFile('README.md');
  await back.click();
  await page.waitForFunction(previewId => !document.getElementById(previewId).disabled, await back.getAttribute('id'));
  assert.match(await selected.innerText(), /README\.md/);
  assert.equal(await page.locator('#previewPath').textContent(), residentId + '/README.md');
  responseStatus = 200;
  await back.click();
  await selected.filter({hasText: 'resident.md'}).waitFor();
  await page.locator('#previewBox').getByText('fresh file from authorized read').first().waitFor();
  assert.equal(await page.locator('#previewPath').textContent(), residentId + '/resident.md');
  assert.ok(await back.isDisabled(), 'return consumes one history entry');
  await openFile('README.md', 'new-tab');
  await back.click();
  await selected.filter({hasText: 'resident.md'}).waitFor();
  assert.equal(await page.locator('#agentPreviewTabs [role="tab"]').count(), 2);
  assert.deepEqual(reads, Array(3).fill(residentId + '/file/resident.md'));
  await openFile('README.md');
  let readStarted, releaseRead;
  const started = new Promise(resolve => { readStarted = resolve; });
  const release = new Promise(resolve => { releaseRead = resolve; });
  waitForRead = () => { readStarted(); return release; };
  await back.click();
  await started;
  await openFile('current.md');
  releaseRead();
  await page.waitForFunction(id => !document.getElementById(id).disabled, await back.getAttribute('id'));
  assert.match(await selected.innerText(), /current\.md/);
  assert.ok((await page.locator('#previewPath').textContent()).endsWith('/current.md'));
}

async function checkFavoriteSelection(browser, origin) {
  const residents = ['a', 'b'].map((digit, index) => ({
    resident_id: 'resident_' + digit.repeat(12), lineage_id: 'lineage_' + digit.repeat(12),
    title: index ? 'Franka' : 'franka',
  }));
  const lineages = residents.map(r => ({...team, ...r, leader_resident_id:r.resident_id, lineage_node_ids:[r.resident_id]}));
  const saved = new Set([...residents.map(r => r.lineage_id), residents[1].resident_id]);
  const rootReads = [], residentReads = [];
  const openingReads = [], sent = [];
  let catalogReads = 0;
  let readOnly = false;
  let assistant = null;
  let navigationGate, conversationGate;
  const workspaceId = 'workspace_1234567890ab';
  const page = await browser.newPage({viewport:{width:1600,height:900}});
  let finishRecommendation, recommendationRequested = false;
  const recommendation = new Promise(resolve => { finishRecommendation = resolve; });
  await page.route('**/api/agent-workbench/resident-discovery/recommend/latest', async route => {
    recommendationRequested = true;
    await recommendation;
    await route.fulfill({json:{}});
  });
  try {
    await page.route('**/api/instructions/execute', async route => {
      const {instruction, arguments:args} = route.request().postDataJSON();
      const resident = residents.find(r => r.resident_id === args.resident_id);
      if (instruction === 'GetResidentNavigationTarget' && navigationGate) {
        if (!await navigationGate) return route.fulfill({status:403, json:{error:'access denied'}});
      }
      if (instruction === 'GetConversation' && conversationGate) await conversationGate;
      if (['GetResidentChatProjection', 'GetResidentNavigationTarget', 'GetConversation'].includes(instruction)) {
        openingReads.push([instruction, args.resident_id, args.history_limit]);
      }
      let result;
      switch (instruction) {
        case 'DeliverMessage':
          sent.push(args);
          result = {resident_id:args.resident_id, message_id:args.message.message_id, input_state:{state:'queued'}};
          break;
        case 'ListTemplates': catalogReads++; result = {templates:[]}; break;
        case 'GetResidentSidebar':
          result = {ready:true, residents, lineages, principal_hierarchy:{
            projects:[{project_id:"project_cccccccccccc",title:"Search fixture",lineages:[lineages[1]]}], user_residents:[]}}; break;
        case 'GetNavigationFavoriteStatuses':
          result = {favorites:lineages.filter(l => saved.has(l.lineage_id)).map(l => 'lineage:' + l.lineage_id)}; break;
        case 'ListResourceFavorites':
          result = {items:[...saved].map(address => ({address, status:'available', title:residents.find(r => r.resident_id === address)?.title || address}))}; break;
        case 'SetResourceFavorite':
          if (args.favorite) saved.add(args.address); else saved.delete(args.address);
          result = args; break;
        case 'GetResident':
          residentReads.push(args.resident_id);
          result = {resident:{...resident, workspaces:[{workspace_id:workspaceId, is_owned:true,
            path:'/fixture/residents/' + resident.resident_id + '/workspace'}]}}; break;
        case 'ReadResource':
          if (!/^(resident|lineage|workspace)_/.test(args.address)) return route.fallback();
          rootReads.push(args.address);
          result = {kind:'directory', entries:[{kind:'file', name:'README.md', path:'README.md'}]}; break;
        case 'GetResidentNavigationTarget':
          result = {...resident, resident}; break;
        case 'GetResidentChatProjection':
          result = {resident, resident_id:resident.resident_id, chat_workspace:{schema:'portal.chat_workspace.v3',
            target:{kind:'resident', id:resident.resident_id, lineage_id:resident.lineage_id},
            title:resident.title, messages:[], composer:{can_send:false}}}; break;
        case 'GetConversation':
          result = {resident, cursor:1, state:{work_state:'idle'}, controls:{can_send:!readOnly, input_read_only:readOnly}, queue:{items:[]},
            messages:[{message_id:'msg_' + resident.resident_id, role:'user', content_parts:[{type:'text', text:resident.title}]}]}; break;
        case 'ListUIAssociations':
          if (!assistant || args.namespace !== 'lineage-workbench.personal-assistant') return route.fallback();
          result = {items:[{key:'primary',value:assistant}]}; break;
        case 'GetLineage':
          result = {lineage:lineages.find(l => l.lineage_id === args.lineage_id)};
          if (assistant && args.node_summary && args.lineage_id === assistant.lineage_id) {
            result.lineage = {...result.lineage,nodes:[{id:assistant.resident_id,title:assistant.title}]};
          }
          break;
        default: return route.fallback();
      }
      await route.fulfill({json:{status:'committed', result}});
    });
    // The Chat paints with no Workbench registry, editor shell or page
    // controller. The same node and subscription must survive attachment.
    let releaseShell;
    const blockedShell = new Promise(resolve => { releaseShell = resolve; });
    const shell = '**/static/lineage_page_shell.mjs*';
    await page.route(shell, async route => { await blockedShell; await route.continue(); });
    const workbench = '**/static/portal_workbench.mjs*';
    await page.route(workbench, async route => { await blockedShell; await route.continue(); });
    const target = residents[0].resident_id;
    const direct = origin + '/lineage?resident=' + target + '&open_chat=1';
    const firstRow = page.locator('.lineageOpeningChat [data-message-key="msg_' + target + '"]');
    const waitProjection = () => page.waitForFunction(id =>
      window.PortalResidentProjection?.peek(id)?.resident_id === id, target, {timeout:5000});
    try {
      // No chat may be disclosed by a completed projection alone, even
      // with the conversation available and the editor still downloading.
      let allowNavigation;
      navigationGate = new Promise(resolve => { allowNavigation = resolve; });
      await page.goto(direct, {waitUntil:'commit'});
      await waitProjection();
      await page.waitForFunction(() => document.readyState === 'complete');
      assert.equal(await firstRow.count(), 0);
      const denied = page.waitForResponse(r => r.status() === 403);
      allowNavigation(false);
      await denied;
      await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
      assert.equal(await firstRow.count(), 0);
      navigationGate = null;
      readOnly = true;
      await page.goto(direct, {waitUntil:'commit'});
      await firstRow.waitFor({state:'visible', timeout:5000});
      assert.equal(await page.locator('.lineageOpeningChat .composerInput').isEditable(), false);
      assert.equal(sent.length, 0);
      readOnly = false;
      await page.evaluate(() => window.PortalIdentity.clear());
      assert.equal(await page.locator('.lineageOpeningChat').count(), 0);

      // A slow authorization must still allow independent paint after the
      // head start expires while the shell remains stalled.
      openingReads.length = 0;
      navigationGate = new Promise(resolve => { allowNavigation = resolve; });
      await page.goto(direct, {waitUntil:'commit'});
      await waitProjection();
      await page.waitForFunction(() => document.readyState === 'complete');
      await page.evaluate(() => new Promise(resolve => setTimeout(resolve, 80)));
      assert.equal(await firstRow.count(), 0);
      allowNavigation(true);
      navigationGate = null;
      await firstRow.waitFor({state:'visible', timeout:5000});
      assert.equal(await firstRow.evaluate(node => {
        window.firstChatRow = node;
        window.firstComposer = node.closest('.lineageOpeningChat').querySelector('.composerInput');
        return !window.PortalWorkbench && !node.closest('[inert]');
      }), true);
      const input = page.locator('.lineageOpeningChat .composerInput');
      await input.fill('early submit');
      const delivered = page.waitForResponse(r => r.request().method() === 'POST'
        && r.url().includes('/api/instructions/execute') && r.request().postDataJSON().instruction === 'DeliverMessage');
      await input.press('Control+Enter');
      await delivered;
      assert.equal(sent.length, 1);
      assert.equal(sent[0].resident_id, target);
      assert.equal(sent[0].message.content_parts[0].text, 'early submit');
      await input.fill('draft during opening');
      await input.press('End');
    } finally { releaseShell(); }
    await page.unroute(shell);
    await page.unroute(workbench);
    await page.waitForFunction(() => window.PortalWorkbench?.get('lineage')?.getPanel('chat'));
    await page.locator('[data-message-key="msg_' + target + '"]:visible').waitFor();
    assert(await page.evaluate(() => window.firstChatRow.isConnected
      && document.getElementById('lineageWorkbenchRoot').contains(window.firstChatRow)
      && !window.firstChatRow.closest('[inert]') && !document.querySelector('.lineageOpeningChat')));
    assert.deepEqual(await page.evaluate(() => [
      window.firstComposer === document.activeElement, window.firstComposer.innerText,
    ]), [true, 'draft during opening'], 'preserve the focused editor and draft through host attachment');
    await page.keyboard.type('!');
    assert.equal(await page.evaluate(() => window.firstComposer.innerText), 'draft during opening!');
    assert.equal(sent.length, 1);
    assert.deepEqual(openingReads.sort(), [
      ['GetConversation', target, 16], ['GetResidentChatProjection', target, undefined],
      ['GetResidentNavigationTarget', target, undefined],
    ], 'opening reads must transfer to the selected panel without duplication');
    // Title changes must not trigger workbench-wide layout or replace
    // the active editor. Desktop does not need hidden mobile buttons.
    const titleUpdate = await page.evaluate(() => {
      const root = document.getElementById('lineageWorkbenchRoot'), workbench = PortalWorkbench.get('lineage');
      const tab = root.querySelector('[data-portal-workbench-tab="chat"]');
      const events = [];
      const record = e => events.push(e.detail.reason);
      root.addEventListener('portal:workbench-before-layout', record);
      const changed = workbench.setPanelTitle('chat', 'Active conversation');
      root.removeEventListener('portal:workbench-before-layout', record);
      return [changed, tab.textContent.trim(), events, document.activeElement === window.firstComposer,
        root.querySelectorAll('[data-portal-workbench-mobile-panel]').length];
    });
    assert.deepEqual(titleUpdate, [true, 'Active conversation', [], true, 0]);
    await page.setViewportSize({width: 580, height: 880});
    await page.locator('[data-portal-workbench-mobile-panel="chat"]').waitFor({state:'attached',timeout:4000});
    assert.equal(await page.evaluate(() => {
      PortalWorkbench.get('lineage').setPanelTitle('chat', 'Mobile conversation');
      return document.querySelector('[data-portal-workbench-mobile-panel="chat"]').getAttribute('aria-label');
    }), 'Mobile conversation');
    await page.setViewportSize({width:1600,height:900});
    await page.locator('[data-portal-workbench-mobile-panel="chat"]').waitFor({state:'detached',timeout:4000});

    // A stalled conversation must leave the sidebar usable. Its eventual
    // response belongs to the host, never to a second standalone panel.
    let resolveConversation;
    conversationGate = new Promise(resolve => { resolveConversation = resolve; });
    await page.goto(direct);
    try {
      await page.locator('[data-activity-view="favorites"]').first().waitFor({state:'visible', timeout:5000});
      assert.equal(await page.locator('[data-message-key="msg_' + target + '"]').count(), 0);
    } finally { resolveConversation(); conversationGate = null; }
    await page.locator('#lineageWorkbenchRoot [data-message-key="msg_' + target + '"]:visible').waitFor({timeout:5000});
    assert.equal(await page.locator('.lineageOpeningChat').count(), 0);
    assistant = residents[0];
    await page.goto(origin + '/lineage');
    await page.waitForFunction(() => window.PortalWorkbench?.get('lineage')?.getPanel('chat'));
    await page.evaluate(() => {
      const workbench = PortalWorkbench.get('lineage'), model = PortalWorkbench.model;
      workbench.applyWorkspace({name:'Favorites', layout:model.split('horizontal',
        ['navigation','hatg','chat'].map(id => model.stack([id])), [350,380,800])});
    });
    const list = page.locator('#favoriteAgentList'), tab = page.locator('[data-activity-view="favorites"]');
    await tab.click();
    const showList = async () => { if (!await list.isVisible()) await tab.click(); await list.waitFor(); };
    const headerStar = page.locator('[data-workspace-favorite]:visible button');
    async function check(resident, address, selected) {
      await page.locator(`[data-message-key="msg_${resident.resident_id}"]:visible`).waitFor();
      await page.locator(`[data-workspace-favorite][data-resource-favorite="${address}"] button[aria-pressed="${selected}"]:visible`).waitFor();
      assert.equal(new URL(page.url()).searchParams.get('resident'), resident.resident_id);
      if (published) {
        const paths = await page.evaluate(() => performance.getEntriesByType('resource')
          .map(item => new URL(item.name).pathname));
        assert(paths.includes('/static/portal_chat_workspace.mjs'));
        // The template editor on the canvas shares the memory-level renderer.
        const eager = paths.filter(path => /^\/static\/(?:portal_resident_menu|chat_workspace_)/.test(path));
        assert.deepEqual(eager.filter(path => path !== '/static/portal_resident_menu_memory.mjs'), []);
      }
    }
    const [first, second] = residents;
    async function changeTemplates() {
      const reply = page.waitForResponse(response => response.url().endsWith('/api/instructions/execute')
        && response.request().postDataJSON()?.instruction === 'ListTemplates', {timeout:5000});
      await page.evaluate(() => dispatchEvent(new CustomEvent('portal:templates-changed')));
      await reply;
    }
    await changeTemplates();
    const beforeSwitch = catalogReads;
    for (const resident of [second, first]) {
      await showList();
      await list.locator(`[data-lineage-open="${resident.lineage_id}"]`).click({timeout:5000});
      await check(resident, resident.lineage_id, true);
      if (resident === second) {
        assert(recommendationRequested, 'a slow recommendation must not block opening the selected chat');
        finishRecommendation();
      }
      await list.locator(`[data-lineage-card="${resident.lineage_id}"] .principalLineageCard.is-active`).waitFor({state:'attached'});
    }
    assert.equal(catalogReads, beforeSwitch, 'switching graphs must reuse the same fresh template catalog');
    await changeTemplates();
    assert.equal(catalogReads, beforeSwitch + 1, 'catalog events bypass switch reuse, including empty catalogs');
    await page.reload();
    await check(first, first.lineage_id, true);
    await headerStar.click();
    await check(first, first.lineage_id, false);
    assert(!saved.has(first.lineage_id) && !saved.has(first.resident_id));
    await showList();
    await list.locator(`[data-favorite-resident="${second.resident_id}"] .resourceFavoriteOpen`).click();
    await check(second, second.resident_id, true);
    assert.equal(await list.locator('.principalLineageCard.is-active').count(), 0);
    await list.locator(`[data-favorite-resident="${second.resident_id}"].is-active`).waitFor({state:'attached'});
    await headerStar.click();
    await check(second, second.resident_id, false);
    assert(saved.has(second.lineage_id));
    assert.deepEqual(residentReads, [], 'opening Chat does not assemble a workspace');
    assert.deepEqual(rootReads, [], 'opening Chat does not browse directories');
    await page.locator('[data-activity-view="workspaces"]').first().click();
    const files = page.locator('#personalWorkspaces');
    await files.locator('[data-workspace-source="resident"]:visible').first().waitFor({timeout:5000});
    await page.waitForFunction(() => document.querySelector('#personalWorkspaces')?.getAttribute('aria-busy') === 'false');
    assert.deepEqual(residentReads, [second.resident_id]);
    assert.deepEqual(rootReads, [workspaceId + '/file']);
    await files.locator('[data-platform-files] > summary').click();
    await files.locator('[data-platform-files] [data-workspace-tree]').filter({hasText:'README.md'})
      .nth(1).waitFor({timeout:5000});
    assert.deepEqual(rootReads.sort(), [workspaceId, second.resident_id, second.lineage_id].map(id => id + '/file').sort());

    // Exercise a direct Resident card separately from a favorite Lineage.
    const agents = page.locator('[data-activity-view="agents"]').first();
    await agents.hover();
    const card = page.locator('#agentList [data-resident-select="' + first.resident_id + '"]');
    await card.waitFor({state:'visible', timeout:4000});
    const messages = page.locator('[data-message-key="msg_' + first.resident_id + '"]:visible');
    await card.click({timeout:4000});
    await messages.first().waitFor({timeout:4000});
    const before = await page.evaluate(() => PortalWorkbench.get('lineage').getPanelsByType('chat').length);
    await tab.hover();
    await list.locator(`[data-lineage-open="${second.lineage_id}"]`).click({timeout:4000});
    await page.locator('[data-message-key="msg_' + second.resident_id + '"]:visible').first().waitFor({timeout:4000});
    const shortcut = page.locator('#activityRecentRail [data-activity-item="resident:' + first.resident_id + '"]');
    await shortcut.click({timeout:4000});
    await messages.first().waitFor({timeout:4000});
    assert.equal(await page.locator('.composerInput:visible').first().innerText(), 'draft during opening!');
    await agents.hover();
    const filter = page.locator('#searchInput');
    await filter.fill(second.lineage_id, {timeout:4000});
    await page.locator('#agentList [data-lineage-open="' + second.lineage_id + '"]').first().click({timeout:4000});
    await page.locator('[data-message-key="msg_' + second.resident_id + '"]:visible').first().waitFor({timeout:4000});
    await agents.hover();
    await filter.fill('', {timeout:4000});
    await card.dblclick({timeout:4000});
    await page.waitForFunction(n => PortalWorkbench.get('lineage').getPanelsByType('chat').length === n + 1, before, {timeout:4000});
    await messages.first().waitFor({timeout:4000});
    await page.waitForFunction(id => PortalWorkbench.get('lineage').getPanel('chat').target().resident_id === id,
      second.resident_id, {timeout:4000});
  } finally { await page.close(); }
}

async function checkWorkbenchPointer(browser, origin) {
  const projectId = 'project_333333333333';
  const child = {...team, project_id:projectId};
  sidebar.principal_hierarchy.projects = [{
    project_id:projectId, lineage_id:'lineage_333333333333', title:'Pointer project',
    accessible:true, lineages:[child],
  }];
  sidebar.lineages = [child];
  const page = await browser.newPage({viewport:{width:1280, height:900}});
  page.setDefaultTimeout(5000);
  const observations = [];
  async function clickCenter(control, label) {
    const point = await control.evaluate(el => {
      const rect = el.getBoundingClientRect();
      const x = rect.left + rect.width / 2, y = rect.top + rect.height / 2;
      const hit = document.elementFromPoint(x, y);
      return {x, y, ownsHit:el.contains(hit), hit:hit?.id || hit?.localName};
    });
    assert.ok(point.ownsHit, label + ' ' + JSON.stringify(point));
    await page.mouse.click(point.x, point.y);
    observations.push({label, ...point});
  }
  try {
    await page.goto(origin + '/lineage');
    await page.waitForFunction(() => window.PortalWorkbench?.get('lineage')?.getPanel('hatg'));
    await page.evaluate(() => {
      const wb = PortalWorkbench.get('lineage'), layout = PortalWorkbench.model;
      wb.setLayoutLocked(false);
      wb.applyWorkspace({name:'Pointer', layout:layout.split('horizontal',
        ['navigation','hatg','chat'].map(id => layout.stack([id])), [300,410,900])});
      wb.collapsePanel('navigation');
    });
    await page.locator('.portalNavShell:visible').waitFor();
    await page.locator('[data-activity-view="agents"]').hover();
    const nav = page.locator('.portalWorkbenchStack[data-flyout-open] #agentList');
    const project = nav.locator('[data-resident-project-toggle]');
    await project.waitFor();
    if (await project.getAttribute('aria-expanded') !== 'true') await project.click();
    await nav.locator('[data-lineage-open="' + team.lineage_id + '"]').click();
    await nav.waitFor({state:'hidden'});
    const add = page.locator('#addNodeBtn:visible:enabled');
    await add.waitFor();
    await clickCenter(add, 'Add node after Agent navigation');
    await page.locator('#nodeModal:visible #nodeTitleInput').waitFor();
    await page.locator('#nodeModal:visible [data-close-modal="nodeModal"]').last().click();
    for (const type of ['chat','hatg']) {
      let tab;
      if (type === 'hatg') {
        await page.locator('[data-activity-view="agents"]').hover();
        const row = nav.locator('[data-lineage-card="' + team.lineage_id + '"]');
        await row.hover();
        await row.locator('[data-agent-menu]').click();
        await page.locator('[data-agent-floating-action="open-new-tab"]:visible').click();
        await nav.waitFor({state:'hidden'});
        tab = page.locator('[data-portal-workbench-tab^="hatg-"]');
      } else {
        await page.evaluate(lineageId => {
          const wb = PortalWorkbench.get('lineage');
          wb.focusPanel('chat');
          return wb.openResource({type:'chat', instanceId:'pointer-chat', mode:'new-tab',
            resource:{kind:'chat', resident_id:'resident_777777777777', lineage_id:lineageId}});
        }, team.lineage_id);
        tab = page.locator('[data-portal-workbench-tab="pointer-chat"]');
      }
      await tab.waitFor({state:'attached'});
      const stack = page.locator('.portalWorkbenchStack').filter({has:tab});
      const close = stack.locator('.portalWorkbenchTabSlot').filter({has:tab}).locator('.portalWorkbenchTabClose');
      const bounds = await stack.boundingBox();
      await page.mouse.move(bounds.x + bounds.width / 2, bounds.y + 100);
      await page.mouse.move(bounds.x + bounds.width / 2, bounds.y + 2);
      // Measure at reveal, before a moving control could cross the site header.
      assert.ok(await stack.evaluate(el => el.classList.contains('is-tab-strip-revealed')));
      await clickCenter(close, 'Close dynamic ' + type);
      await tab.waitFor({state:'detached'});
      assert.equal(await page.locator('[data-portal-workbench-tab="' + type + '"]').count(), 1);
    }
    console.log(JSON.stringify({observations}));
  } finally {
    await page.close();
  }
}

(async () => {
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
  const hiddenPanels = process.argv.includes('--hidden-panels');
  const browser = await (hiddenPanels ? webkit : chromium).launch();
  try {
    if (process.argv.includes('--favorites') || process.argv.includes('--pointer')) {
      await checkFavoriteSelection(browser, `http://127.0.0.1:${server.address().port}`);
      if (process.argv.includes('--favorites')) return;
      await checkWorkbenchPointer(browser, `http://127.0.0.1:${server.address().port}`);
      return;
    }
    if (hiddenPanels || process.argv.includes('--terminal')) {
      await checkSharedTerminalTab(browser, `http://127.0.0.1:${server.address().port}`);
    }
    if (hiddenPanels) {
      for (const width of [1440, 620]) await checkHiddenPanels(browser, `http://127.0.0.1:${server.address().port}`, width);
      return;
    }
    if (process.argv.includes('--terminal')) {
      await checkTerminalLayout(browser, `http://127.0.0.1:${server.address().port}`);
      return;
    }
    const page = await browser.newPage();
    const errors = [], modules = [];
    page.on('pageerror', error => errors.push(error.message));
    page.on('request', request => {
      const url = new URL(request.url());
      if (url.pathname.startsWith('/static/lineage_workbench') && url.pathname.endsWith('.mjs')) {
        modules.push({name:url.pathname, version:url.searchParams.get('portal_v')});
      }
    });
    await page.goto(`http://127.0.0.1:${server.address().port}/lineage?view=frontier&lineage=${team.lineage_id}`);
    await page.waitForFunction(() => window.PortalWorkbench?.get('lineage')?.getPanel('chat'));
    assert.equal(await page.locator('script[src*="lineage_workbench_chatrooms.mjs"]').count(), 0);
    assert.ok(modules.some(item => item.name.endsWith('/lineage_workbench.mjs')));
    assert.equal(modules.some(item => item.name.endsWith('/lineage_workbench_chatrooms.mjs')), !published);
    assert.ok(modules.every(item => item.version?.startsWith('sha256-')));
    const frontier = page.locator('#hatgFrontier');
    // Monaco and the graph share this document on the standalone team route.
    assert.equal(await page.evaluate(() => Boolean(window.define?.amd)), true);
    await frontier.locator('#new:enabled').waitFor();
    await page.reload();
    await frontier.locator('#new').click();
    await frontier.locator('#editor[open]').waitFor();
    assert.equal(await page.evaluate(() => Boolean(window.define?.amd)), true);
    await page.goto(`http://127.0.0.1:${server.address().port}/lineage?lineage=${team.lineage_id}`);
    await page.waitForFunction(() => window.PortalLineageWorkbenchPreviewOpenHandler
      && window.PortalWorkbench?.get('lineage')?.getPanel('preview'));
    await checkPreviewHistory(page);
    assert.deepEqual(errors, []);
    console.log(JSON.stringify({ready:true, amd:true, openedEditorAfterReload:true, previewHistory:true, versionedModuleRequests:modules.length}));
  } finally {
    await browser.close();
    server.close();
  }
})().catch(error => {console.error(error); process.exitCode = 1;});
