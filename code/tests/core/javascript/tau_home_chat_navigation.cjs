'use strict';
const { staticPath: fixtureStaticPath } = require("../../support/frontend_fixture_paths.cjs");

const fs = require('node:fs'), path = require('node:path'), assert = require('node:assert/strict');
const { execFileSync } = require('node:child_process');
const code = path.resolve(__dirname, '../../..'), portal = path.join(code, 'management_portal');
const { chromium } = require(path.resolve(__dirname, "../../../management_portal/features/test_framework/tau_runtime/node_modules/playwright"));
const python = text => execFileSync(process.env.TFI_TEST_PYTHON || 'python3', ['-c', text], { cwd: code, encoding: 'utf8' });
const html = python('from management_portal.web import script_groups; print(script_groups.expand_document(open("management_portal/web/templates/lineage.html").read()))');
const routes = python('from management_portal.resources.portal import portal_route_script; print(portal_route_script().decode())');
const residentId = 'resident_111111111111', lineageId = 'lineage_222222222222';
const origin = 'http://home-navigation.fixture.invalid';
const entryHref = `${origin}/lineage?resident=${residentId}&lineage=${lineageId}&open_chat=1`;
const lineageCreationSamples = process.argv.includes('--lineage-creation-samples');
const readinessSamples = process.argv.includes('--readiness-samples') || lineageCreationSamples;
const cameraSamples = process.argv.includes('--camera-samples');
const lateCameraSamples = process.argv.includes('--late-camera-samples');
const graphReadinessSamples = process.argv.includes('--graph-readiness-samples');
let releaseGraph;
const graphGate = cameraSamples ? new Promise(resolve => { releaseGraph = resolve; }) : Promise.resolve();
let releaseCatalog;
const catalogGate = lateCameraSamples ? new Promise(resolve => { releaseCatalog = resolve; }) : Promise.resolve();
const sessionId = 'opaque.full-session-id-for-native-menu';
const childId = 'resident_333333333333';
let forked = false;
let appearance = {language:'en'};
const residentTitles=new Map();
const deletedResidents = new Set();
const runtimeState = () => ({work_state:'idle', ...(graphReadinessSamples ? {} : {intake_state:'open'})});

(async () => {
  const browser = await chromium.launch({ headless: true, args: ['--no-sandbox'] });
  try {
    const page = await browser.newPage({ viewport: { width: 1440, height: 1000 } });
    const errors = [], requests = [];
    page.on('pageerror', error => errors.push(error.message));
    await page.addInitScript(catalog => {
      window.PortalSite = { apply() {} };
      window.__PORTAL_LANGUAGE__ = document.cookie.match(/(?:^|; )portal_language=([^;]+)/)?.[1] || 'en';
      window.__PORTAL_TRANSLATIONS__ = catalog;
    }, JSON.parse(fs.readFileSync(fixtureStaticPath('portal_translations.json'), 'utf8')));
    await page.route('**/*', async route => {
      const req = route.request(), u = new URL(req.url());
      assert.equal(u.origin, origin);
      const body = req.postDataJSON();
      requests.push({ path: u.pathname, method: req.method(), instruction: body?.instruction });
      if (u.pathname === '/lineage') return route.fulfill({ contentType: 'text/html', body: html });
      if (u.pathname === '/static/portal_resource_routes.js') return route.fulfill({ contentType: 'text/javascript', body: routes });
      if (u.pathname === '/hatg-panel.html') return route.fulfill({contentType:'text/html',path:path.join(portal,'web/templates/hatg-panel.html')});
      const file = fixtureStaticPath(u.pathname);
      if (fs.existsSync(file) && fs.statSync(file).isFile()) return route.fulfill({ path: file });
      if (u.pathname === '/api/events') return route.fulfill({ contentType: 'text/event-stream', body: '' });
      const makeResident = id => ({id, resident_id:id, lineage_id:lineageId,
        title:residentTitles.get(id) || (id === childId ? 'Fixture Child' : 'Fixture Resident'), owner:'fixture', backend:'codex', kind:'agent', x:id === childId ? 400 : 0, y:0,
        ...(graphReadinessSamples ? {resident_state:runtimeState()} : {})});
      const targetId = body?.arguments?.resident_id || u.searchParams.get('id') || residentId;
      if (deletedResidents.has(targetId) && (body?.instruction === 'GetResidentChatProjection' || body?.instruction === 'GetConversation'))
        return route.fulfill({status:404,json:{code:'resident.deleted',error:'Resident deleted'}});
      const resident = makeResident(targetId);
      const nodes = [makeResident(residentId), ...(forked || graphReadinessSamples ? [makeResident(childId)] : [])];
      let result = {};
      if (body?.instruction === 'ListResourceFavorites') await catalogGate;
      if (u.pathname === '/api/me') result = { username: 'fixture', preferences:{appearance} };
      if (['GetPortalPreferences','UpdatePortalPreferences'].includes(body?.instruction)) {
        if (body.instruction === 'UpdatePortalPreferences') appearance = {...appearance,...body.arguments.preferences?.appearance};
        result = {preferences:{appearance}};
      }
      if (body?.instruction === 'GetResidentSidebar') result = { ready: true, residents: nodes,
        lineages: [{lineage_id:lineageId, title:'Fixture Lineage', leader_resident_id:residentId, project_id:'sample-project', allows:{CreateResident:true}}],
        principal_hierarchy: { projects: readinessSamples ? [{project_id:'sample-project', title:'Sample Project',
          lineages:[{lineage_id:lineageId,title:'Fixture Lineage',resident_id:residentId}]}] : [], user_residents: [] } };
      if (body?.instruction === 'GetResidentNavigationTarget') result = resident;
      if (body?.instruction === 'GetResidentChatProjection') result = { resident_id: targetId, lineage_id: lineageId, resident, provider_session: {id: sessionId},
        allows: {UpdateResident: readinessSamples && targetId === residentId},
        family_facade: targetId === 'resident_444444444444' ? {family_id:'fbi_sample',title:'Sample Family',nodes:[makeResident(residentId)]} : null, chat_workspace: {
        schema: 'portal.chat_workspace.v3', target: { kind: 'resident', id: targetId, lineage_id: lineageId },
        title: resident.title, header: { title: resident.title, subtitle_parts: [
          { identity: 'resident', text: targetId, copy_value: targetId, copy_label: 'resident_id' },
        ] }, messages: [], composer: { can_send: true, can_edit: true },
      } };
      if (body?.instruction === 'GetConversationIndexPage') result = { ready: true, entries: [] };
      if (u.pathname === '/api/workbenches') result = {workbenches:[]};
      if (u.pathname === '/api/instructions/execute') {
        if (body.instruction === 'WatchConversationEvents' &&
            req.headers().accept === 'text/event-stream') {
          // These samples start with no live messages. Close the real read
          // subscription without manufacturing conversation events.
          return route.fulfill({contentType:'text/event-stream',body:'event: end\ndata: {}\n\n'});
        }
        if (!/^(Get|List|Search|Read)|^UpdateMailboxItem$/.test(body.instruction)
            && !['PutUIAssociation','UpdatePortalPreferences'].includes(body.instruction)
            && !(readinessSamples && ['ForkResident','UpdateResident'].includes(body.instruction))
            && !(lineageCreationSamples && body.instruction === 'CreateLineage')) {
          errors.push(`Unexpected local instruction: ${body.instruction}`);
          return route.fulfill({ status: 400, json: { error: { code: 'fixture.unexpected_instruction' } } });
        }
        if (body.instruction === 'UpdateMailboxItem') result = { item: { resident_id: residentId, unread: false, read_revision: 1 } };
        if (body.instruction === 'GetConversation') result = { resident, messages: [], queue: { items: [] }, controls: { can_send: true }, state: runtimeState() };
        if (body.instruction === 'GetResourceReference' && body.arguments.address === residentId) {
          result = {resource_id:residentId, resource_type:'resident', title:makeResident(residentId).title, address:residentId, url:'/r/'+residentId};
        }
        if (body.instruction === 'GetResident') result = {resident};
        if (body.instruction === 'UpdateResident') {
          residentTitles.set(targetId,body.arguments.title);
          result = {resident:makeResident(targetId)};
        }
        if (body.instruction === 'CreateLineage') result = {lineage_id:'lineage_555555555555'};
        if (body.instruction === 'ListWorkbenches') result = {workbenches:[]};
        if (body.instruction === 'ForkResident') { forked = true; result = {resident_id:childId}; }
        if (body.instruction === 'ListResidentStates') result = { states: [{ resident_id: residentId, state: runtimeState(), cursor: 1, viewer_state: { unread: false } }] };
        if (body.instruction === 'GetLineage') {
          await graphGate;
          const edges=graphReadinessSamples ? [{id:'edge_sample_inheritance',type:'inheritance',source:residentId,target:childId,truth:{verified:true}}] : [];
          result = { lineage: { lineage_id: lineageId, revision:forked ? 2 : 1, title: 'Fixture Lineage', nodes, residents:nodes, edges, seeds: [], function_blocks: [], program: {components: [], wires: []}, components: [], wires: [] } };
          if (body.arguments?.lineage_id === 'lineage_555555555555') result = {lineage:{...result.lineage,
            lineage_id:'lineage_555555555555',title:'New Sample Lineage',project_id:'sample-project',nodes:[],residents:[]}};
        }
        result = { status: 'committed', result };
      }
      return route.fulfill({ contentType: 'application/json', body: JSON.stringify(result) });
    });
    await page.goto(entryHref, {waitUntil: 'commit'});
    await page.waitForURL(url => url.searchParams.get('resident') === residentId && !url.searchParams.has('open_chat'), {waitUntil: 'commit', timeout: 45000});
    const { readResidentChatReady } = require(path.resolve(__dirname, "../../../management_portal/features/test_framework/tau_chat_ready_evidence"));
    const root = page.locator('#lineage-chat-panel');
    await root.locator('.chatHead [data-workspace-resident-id]').waitFor({ timeout: 10000 }).catch(async error => {
      console.error(JSON.stringify({ url: page.url(), errors, requests: requests.filter(r => !r.path.startsWith('/static/')),
        root: (await root.innerText()).slice(0,2000), chat: await readResidentChatReady(root, { residentId }) }));
      throw error;
    });
    const chat = await readResidentChatReady(root, { residentId });
    assert.equal(chat.ready, true, JSON.stringify({ chat, errors, requests }));
    if (lineageCreationSamples) {
      await require('./tau_native_lineage_creation.cjs')({page,requests,errors});
      return;
    }
    if (graphReadinessSamples) {
      await require('./tau_native_graph_readiness.cjs')({page,residentId,childId,lineageId,errors});
      return;
    }
    if (lateCameraSamples) {
      await require('./tau_native_late_camera.cjs')({page, releaseCatalog, errors});
      return;
    }
    if (cameraSamples) {
      await require('./tau_native_camera_samples.cjs')({page, residentId, releaseGraph, errors});
      return;
    }
    if (readinessSamples) {
      await require('./tau_native_readiness_samples.cjs')({page, root, residentId, childId, sessionId, errors, requests,
        deleteFixtureResident:id=>deletedResidents.add(id)});
      return;
    }
    if (process.argv.includes('--probe')) {
      await assert.rejects(page.waitForURL(entryHref, { timeout: 150 }), /Timeout/);
    } else {
      const { readHomeChatNavigation } = require(path.resolve(__dirname, "../../../management_portal/features/test_framework/tau_home_chat_navigation"));
      const options = { sourceUrl: origin + '/', entryHref, residentId, lineageId };
      const read = () => readHomeChatNavigation(page, options);
      const first = await read();
      assert.equal(first.location_matches, true, JSON.stringify(first));
      assert.equal(first.location.one_shot_state, 'consumed');
      assert.equal(Object.hasOwn(first, 'ready'), false, 'location is not business or Chat readiness');
      const stable = `/lineage?lineage=${lineageId}&resident=${residentId}`;
      // Use history only inside this isolated fixture. The helper never alters it.
      const setURL = url => page.evaluate(url => history.replaceState({}, '', url), url);
      for (const url of [stable, stable + '&open_chat=1', stable + '#chat']) {
        await setURL(url);
        assert.equal((await read()).location_matches, true, url);
      }
      for (const url of ['/lineage', `/lineage?resident=${residentId}`, stable.replace(lineageId, 'lineage_wrong'),
        stable.replace(residentId, 'resident_wrong'), stable.replace('/lineage?', '/home?'),
        stable + '&resident=' + residentId, stable + '&lineage=' + lineageId,
        stable + '&open_chat=0', stable + '&open_chat=1&open_chat=1']) {
        await setURL(url);
        const sample = await read();
        assert.equal(sample.location_matches, false, url);
        assert.ok(sample.location, 'rejected values remain available for original-action persistence');
      }
      await setURL(stable);
      for (const bad of [entryHref.replace(origin, 'https://foreign.invalid'),
        entryHref.replace('/lineage?', '/home?'), entryHref.replace('&open_chat=1', ''),
        entryHref + '&resident=' + residentId, entryHref.replace('http://', 'http://secret:password@')]) {
        const sample = await readHomeChatNavigation(page, { ...options, entryHref: bad });
        assert.equal(sample.location_matches, false);
        assert.equal(sample.entry.valid, false);
        assert.ok(!JSON.stringify(sample).includes('password'), 'do not retain URL credentials');
      }
      const broken = await readHomeChatNavigation(page, { ...options, sourceUrl: 'invalid' });
      assert.equal(broken.error.phase, 'original_link');
      await root.evaluate(n => n.hidden = true);
      assert.equal((await read()).location_matches, true);
      assert.equal((await readResidentChatReady(root, { residentId })).ready, false, 'URL cannot substitute for visible Chat');
      await root.evaluate(n => n.hidden = false);
      assert.equal((await readResidentChatReady(root, { residentId: 'resident_other' })).ready, false);
      assert.equal((await readResidentChatReady(root, { residentId })).ready, true);
      const sampledRootId = await root.getAttribute('id');
      const saved = JSON.stringify(first);
      // Background polling can finish between two Node-side observations.
      // Guard only the helper's synchronous browser callback, in its own task.
      const readOnlyPage = {evaluate: async callback => {
        const observed = await page.evaluate(({source, rootId}) => {
          const originalFetch = window.fetch, originalSend = XMLHttpRequest.prototype.send;
          const calls = [];
          const snapshot = () => ({url: location.href, html: document.getElementById(rootId).innerHTML});
          const before = snapshot();
          window.fetch = () => { calls.push('fetch'); throw new Error('unexpected helper fetch'); };
          XMLHttpRequest.prototype.send = () => { calls.push('xhr'); throw new Error('unexpected helper xhr'); };
          try { return {value: new Function('return (' + source + ')()')(), calls, before, after: snapshot()}; }
          finally { window.fetch = originalFetch; XMLHttpRequest.prototype.send = originalSend; }
        }, {source: callback.toString(), rootId: sampledRootId});
        assert.deepEqual(observed.calls, [], 'location sampling sends no request or readmark');
        assert.deepEqual(observed.after, observed.before, 'sampling preserves the native URL and Chat DOM');
        return observed.value;
      }};
      // A real, unrelated request must not be attributed to the helper.
      await page.evaluate(() => fetch('/api/me').then(response => response.json()));
      const isolatedRead = await readHomeChatNavigation(readOnlyPage, options);
      assert.equal(isolatedRead.error, null);
      assert.equal(isolatedRead.location_matches, true);
      assert.equal(JSON.stringify(first), saved);
      await page.close();
      const failed = await read();
      assert.equal(failed.location_matches, false);
      assert.equal(failed.location, null);
      assert.equal(failed.error.phase, 'current_location');
      assert.ok(failed.error.name && failed.error.message && failed.error.stack);
      assert.equal(failed.entry.valid, true, 'original link retained when destination sampling fails');
    }
    assert.deepEqual(errors, []);
    console.log(JSON.stringify({ status: 'passed', scope: 'native lineage.html/scripts/Workbench/Chat; all HTTP and automatic read acknowledgement are local fixtures',
      entry_href: entryHref, chat, errors, formal_acceptance: false, original_caller_rtt: false }));
  } finally { await browser.close(); }
})().catch(error => { console.error(error.stack); process.exitCode = 1; });
