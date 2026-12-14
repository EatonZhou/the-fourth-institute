const { staticPath: fixtureStaticPath } = require("../../../support/frontend_fixture_paths.cjs");
// A restored research title must not starve the Paper page's event loop.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const root = path.resolve(__dirname, "../../../../management_portal");
const {chromium} = require(path.resolve(__dirname, "../../../../management_portal/features/test_framework/tau_runtime/node_modules/playwright"));
const { paperOperations } = require('./paper_operation_fixture.cjs');
const html = fs.readFileSync(process.env.PAPER_TEST_DOCUMENT, 'utf8');
const paper = {id:'paper_000000000001', title:'Fixture paper', year:'2026', venue:'Fixture', session:'General', authors:[], tags:[], has_pdf:false};

(async () => {
  const browser = await chromium.launch({headless:true});
  try {
    for (const [title, displayed] of [
      ['Chat Workspace - Chat Workspace - Research Chat', 'Chat Workspace - Research Chat'],
      ['Chat Workspace - Research Chat', 'Research Chat'],
      ['Existing research assistant', 'Existing research assistant'],
    ]) {
      const page = await browser.newPage({viewport:{width:1440,height:900},locale:'en-US'});
      page.setDefaultTimeout(5000);
      const errors = [];
      let catalogBarrier;
      const delivered = [];
      page.on('pageerror', error => errors.push(error.message));
      const resident = {resident_id:'resident_111111111111',lineage_id:'lineage_111111111111',title};
      const slot = {slot_id:'slot_111111111111',resident_id:resident.resident_id,title,state:'bound'};
      const snapshot = {resident,controls:{can_send:true},messages:[],queue:{items:[]}};
      const projection = {resident_id:resident.resident_id,resident,chat_workspace:{
        schema:'portal.chat_workspace.v3',title,target:{kind:'resident',id:resident.resident_id},
        composer:{can_send:true,can_edit:true},messages:[],rendering:{empty_text:'Ready'}}};
      await page.addInitScript(() => {window.__heartbeat=0;setInterval(()=>window.__heartbeat++,50);});
      await page.route('**/*', async route => {
        const url = new URL(route.request().url());
        const send = body => route.fulfill({json:body});
        if (url.pathname === '/paper') return route.fulfill({contentType:'text/html',body:html});
        if (url.pathname === '/static/portal_resource_routes.js') return route.fulfill({contentType:'text/javascript',path:process.env.PORTAL_TEST_RESOURCE_ROUTES});
        if (url.pathname.startsWith('/static/')) {
          const file=fixtureStaticPath('.'+url.pathname);
          if (!file.startsWith(root+path.sep) || !fs.existsSync(file)) return route.fulfill({status:404});
          return route.fulfill({path:file,contentType:file.endsWith('.css')?'text/css':file.endsWith('.json')?'application/json':'text/javascript'});
        }
        if (url.pathname === '/api/instructions/execute') {
          const call=route.request().postDataJSON();
          if (call.instruction === 'DeliverMessage') {
            const {resident_id,message}=call.arguments;
            delivered.push(message);
            snapshot.messages.push(message);
            return send({status:'committed',result:{resident_id,message_id:message.message_id,message}});
          }
          const result=call.instruction === 'GetConversation' ? snapshot
            : call.instruction === 'GetResidentChatProjection' ? projection
            : call.instruction === 'ListResidentStates' ? {states:[{resident_id:resident.resident_id,state:{status:'idle'}}]}
            : call.instruction === 'GetResident' ? resident : {};
          return send({status:'committed',result});
        }
        if (url.pathname.includes('/events')) return route.fulfill({contentType:'text/event-stream',body:': fixture\n\n'});
        if (url.pathname.endsWith('/residents/projection')) return send(projection);
        if (url.pathname.endsWith('/me')) return send({username:'fixture',principal:{kind:'user',id:'fixture'},user:{username:'fixture'},authenticated:true});
        if (url.pathname.endsWith('/semantic-searches')) return send({searches:[]});
        if (url.pathname.endsWith('/collector-jobs')) return send({jobs:[]});
        if (url.pathname.includes('navigation')) return send({modules:[]});
        return send({});
      });
      await paperOperations(page, {
        SyncPaperLibrary: () => ({upserts:[paper], removed:[], cursor:{revision:1}, reset:true, more:false, favorite_ids:[]}),
        ListPaperLibrary: () => ({papers:[paper],favorite_ids:[],filters:{},summary:{paper_count:1,visible_count:1},folders:[]}),
        ListPaperResearchChats: async () => (await catalogBarrier) || {principal:'fixture',slots:[slot],legacy:[],selected:slot},
        PreparePaperChatWorkspace: () => ({...projection,lineage_id:resident.lineage_id}),
        GetPaperChatWorkspace: () => ({...projection,lineage_id:resident.lineage_id}),
      });
      try {
        await page.goto('http://portal.fixture/paper', {waitUntil:'domcontentloaded'});
        await page.locator('#paperLibraryTrigger [data-activity-view="library"]').click();
        await page.waitForSelector('.paperRow');
        await page.locator('#paperChatTrigger').hover();
        await page.waitForFunction(expected => document.querySelector('#paperResearchChatTitle')?.textContent === expected, displayed);
        if (displayed === 'Existing research assistant') {
          async function clickDuringCatalog(text, response) {
            await page.locator('#paperResearchChatInput').fill(text);
            const requested=page.waitForRequest(r=>r.url().endsWith('/api/tools/execute') &&
              r.postDataJSON().operation==='ListPaperResearchChats');
            let release;
            catalogBarrier=new Promise(resolve=>{release=resolve});
            try {
              await page.evaluate(()=>window.dispatchEvent(new Event('focus')));
              await requested;
              const count=delivered.length;
              await page.locator('#paperResearchChatSend').click();
              await page.locator('[data-message-delivery="sending"]').waitFor();
              assert.equal(delivered.length,count);
            } finally {release(response);catalogBarrier=null;}
          }
          await clickDuringCatalog('Follow-up fixture');
          await page.waitForFunction(()=>!document.querySelector('[data-message-delivery="sending"]'));
          assert.equal(delivered.length,1);
          await clickDuringCatalog('Recovery fixture',{error:'catalog offline'});
          const failure=page.locator('[data-message-delivery="failed"]');
          await failure.waitFor();
          assert.match(await failure.innerText(),/catalog offline/);
          assert.equal(delivered.length,1);
          const id=await failure.evaluate(el=>el.closest('[data-message-key]').dataset.messageKey);
          await page.locator('[data-research-retry]').click();
          await page.locator('[data-research-retry]').waitFor({state:'hidden'});
          await failure.locator('[data-portal-message-action="submission-retry"]').click();
          await failure.waitFor({state:'detached'});
          await page.locator('[data-message-delivery="sending"]').waitFor({state:'hidden'});
          assert.deepEqual(delivered.map(message=>message.message_id),[delivered[0].message_id,id]);
          assert.notEqual(delivered[0].message_id,id);
          await page.reload({waitUntil:'domcontentloaded'});
          await page.locator('#paperChatTrigger').hover();
          for (const message of delivered) {
            const row=page.locator('[data-message-key="'+message.message_id+'"]');
            await row.waitFor();
            assert.equal(await row.count(),1);
          }
          assert.equal(delivered.length,2);
          console.log(JSON.stringify({browser:browser.version(),reopened_once_each:true,focus_send:delivered[0].message_id,
            failure_visible:true,retry_received:id,fixture_deliveries:delivered.length}));
        }
        const before=await page.evaluate(()=>window.__heartbeat);
        await page.locator('#paperLibraryTrigger [data-activity-view="library"]').hover();
        await page.locator('#newPaperBtn').click();
        await page.getByText('Register Paper & Analysis', {exact:true}).waitFor();
        await page.waitForFunction(count => window.__heartbeat > count+2, before);
        assert.deepEqual(errors,[]);
        console.log(`PASS restored title ${JSON.stringify(title)}: library actions and timers remain responsive`);
      } catch(error) {
        console.error(await page.evaluate(()=>({heartbeat:window.__heartbeat,
          titles:[...document.querySelectorAll('.paneTitle')].map(node=>({id:node.id,text:node.textContent})),
          chat:document.querySelector('.portalChatWorkspaceRoot')?.innerText.slice(0,800)})));
        throw error;
      } finally {await page.close();}
    }
  } finally {await browser.close();}
})().catch(error=>{console.error(error);process.exitCode=1;});
