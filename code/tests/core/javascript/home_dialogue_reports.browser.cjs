'use strict';
// A chat action can display an author's registered report. Only an explicit
// owner operation can produce a revision or a video.
const assert=require('node:assert/strict');
const {startSite,mount,openTab,makeVideo}=require('./home_dialogue_site_fixture.cjs');
const homeAction=require('./home_dialogue_controls.cjs');
(async()=>{
  const site=await startSite(process.env.HOME_REPORT_BINDING_EVIDENCE||'/tmp/home-dialogue-report-bindings'),errors=[],checks=[];
  const first=site.register('已登记快照','low'),second=site.register('独立来源');
  const writes=()=>site.reads.filter(r=>['RefreshReportRevision','StartReportMedia','RegisterExplanationReport'].includes(r.name));
  function check(name,actual,expected){assert.deepEqual(actual,expected,name);checks.push(name);}
  async function history(page,records){
    await page.waitForFunction(()=>!!window.panel);
    await page.evaluate(records=>{
      const snap={messages:[],controls:{can_send:true},queue:{items:[]}};
      panel.protocol={snapshot:()=>snap,destroy(){}};
      const resident=PortalIdentity.peek().assistant_id;
      panel.residentProjection={resident:{resident_id:resident},chat_workspace:{schema:'portal.chat_workspace.v3',target:{kind:'resident',id:resident},header:{title:'个人门面'},messages:[],composer:{can_send:true}}};
      window.renderHistory=(targets,nonce='historical')=>{
        const parts=targets.map(target=>['```portal-home-display',JSON.stringify({protocol:'portal-home-display/v1',request_id:nonce,version:1,action:'open',view:'report',target}),'```'].join('\n'));
        snap.messages=[{message_id:'msg_0123456789abcdef',role:'agent',created_at:'2026-12-03T00:00:00Z',content_parts:[{type:'text',text:parts.join('\n\n')}]}];panel.applySnapshot(snap);
      };
      renderHistory(records.map(r=>r.reference.target));
    },records);
  }
  async function clickFence(page,index){
    const action=page.locator('.chatDisplayAction').nth(index);
    await action.waitFor({state:'attached'}).catch(async error=>{console.error(await page.locator('#root').innerText(),errors,site.reads.map(r=>r.name));throw error;});
    if(!await action.isVisible())await page.locator('.homeDialogueTabs').getByRole('button',{name:'对话',exact:true}).click();
    await action.focus();await action.press('Enter');
  }
  const heading=(page,title)=>page.getByRole('heading',{name:title,exact:true});
  try{
    const a=await site.newPage(site.user);a.on('pageerror',e=>errors.push(e.message));
    await a.goto(site.origin+'/away');site.video=await makeVideo(a,1500);
    await mount(a,site.origin,{chat:true});await history(a,[first,second]);
    check('rendering historical messages has no write',writes(),[]);
    check('semantic key ignores nonce, ordering and quality; distinguishes fences',await a.evaluate(async target=>{
      const p={residentId:PortalIdentity.peek().assistant_id,messageId:'msg_0123456789abcdef',fenceIndex:0};
      const base={view:'report',target};const key=await PortalHomeDialogueState.messageOriginKey(p,base);
      return /^home-message\/v1:[a-f0-9]{64}$/.test(key)&&key===await PortalHomeDialogueState.messageOriginKey(p,{quality:'high',request_id:'nonce',target,view:'report'})&&key!==await PortalHomeDialogueState.messageOriginKey({...p,fenceIndex:1},base);
    },first.reference.target),true);
    await clickFence(a,0);await heading(a,first.title).waitFor();
    check('opening a registered message has no write',writes(),[]);
    await a.getByRole('button',{name:'生成讲解视频',exact:true}).click();
    const video=a.locator('video:visible');await video.waitFor();await a.waitForFunction(()=>document.querySelector('video')?.readyState>=2);
    await video.focus();await video.press('Space');await a.waitForFunction(()=>!document.querySelector('video').paused);
    await video.press('Space');const media=await video.getAttribute('src');await site.screenshot(a,'01-fixed-report-video-1440');
    const b=await site.newPage(site.user,390);b.on('pageerror',e=>errors.push(e.message));
    await mount(b,site.origin,{chat:true});await history(b,[first,second]);
    check('independent browser has no navigation history',await b.locator('.homeDialogueEntry').count(),0);
    await b.evaluate(()=>document.documentElement.style.fontSize='20px');
    await clickFence(b,0);await heading(b,first.title).waitFor();
    check('same fixed resource and media in independent browser',await b.locator('video:visible').getAttribute('src'),media);
    check('no duplicate media generation',writes().map(r=>r.name),['StartReportMedia']);
    await homeAction(b,'固定展示');
    await b.getByRole('button',{name:'刷新为新版本',exact:true}).click();
    await heading(b,first.title+' v2').waitFor();
    check('explicit refresh uses the original expected version',writes().map(r=>r.name),['StartReportMedia','RefreshReportRevision']);
    const prior=site.reads.filter(r=>r.name==='ResolveResource').length;
    await mount(b,site.origin,{chat:true});await history(b,[first,second]);
    await b.locator('[data-portal-document-tab]').nth(1).waitFor({state:'attached'});
    check('navigation descriptors restored without reads',site.reads.filter(r=>r.name==='ResolveResource').length,prior);
    check('nothing selected after reload',await b.locator('.portalDocumentTab.is-active').count(),0);
    const saved=await b.evaluate(()=>PortalPageState.create('home-dialogue-display',{user:()=>PortalIdentity.peek().principal.id}).read());
    check('descriptors fixed to original and refreshed revisions',saved.entries.map(e=>e.intent.target),[first.reference.target,{...first.reference.target,revision:2}]);
    check('descriptors contain no body, session or nonce',saved.entries.every(e=>Object.keys(e).every(k=>['intent','queued','originKey','messageOrigin','pinned'].includes(k)))&&!JSON.stringify(saved).includes('request_id'),true);
    await openTab(b,0);await heading(b,first.title).waitFor();
    check('original media and report quality retained',await b.locator('video:visible').getAttribute('src'),media);
    check('fixed report original quality',await b.locator('.homeDialogueEntry:visible').getByLabel('报告质量').inputValue(),'low');
    await clickFence(b,1);await heading(b,second.title).waitFor();
    if(await b.getByRole('button',{name:'锁定当前文件',exact:true}).isVisible())await homeAction(b,'固定展示');
    check('queued display is locked',await b.getByRole('button',{name:'解除当前文件锁定',exact:true}).getAttribute('aria-pressed'),'true');
    await b.evaluate(async target=>{
      const sent={resident_id:PortalIdentity.peek().assistant_id};
      const context=await chatOptions.submissionContext(sent);
      const request=JSON.parse(context.context_text.split('示例结构：')[1].split('\n')[0]);
      chatOptions.onAcknowledgement({}, {target:sent});renderHistory([target],request.request_id);
    },first.reference.target);
    check('late result preserves pinned display',await heading(b,second.title).isVisible(),true);
    site.denied=true;
    await b.evaluate(()=>window.dispatchEvent(new Event('portal:permissions-changed')));
    await b.getByText(/fixture permission revoked/).first().waitFor();
    check('revocation reveals no cached video',await b.locator('video:visible').count(),0);
    check('all historical and automatic opens are read only',writes().map(r=>r.name),['StartReportMedia','RefreshReportRevision']);
    site.denied=false;
    const c=await site.newPage(site.user);c.on('pageerror',e=>errors.push(e.message));
    await mount(c,site.origin,{chat:true});
    const legacy={view:'report',target:{kind:'project',id:'legacy'}};
    const provenance={residentId:site.owner.id,messageId:'msg_0123456789abcdef',fenceIndex:0};
    const legacyKey=await c.evaluate(([p,intent])=>PortalHomeDialogueState.messageOriginKey(p,intent),[provenance,legacy]);
    site.origins.set(legacyKey,first);
    async function restoreLegacy(descriptor) {
      await c.evaluate(entry=>{
        host.destroy();
        PortalPageState.create('home-dialogue-display',{user:()=>PortalIdentity.peek().principal.id}).write({schemaVersion:2,entries:[entry],active:0,pane:'display'});
      },descriptor);
      const before=site.reads.filter(r=>r.name==='GetReportByOrigin').length;
      await mount(c,site.origin,{chat:true});
      await c.locator('[data-portal-document-tab]').waitFor({state:'attached'});
      check('no implicit lookup before history is selected',site.reads.filter(r=>r.name==='GetReportByOrigin').length,before);
      await openTab(c,0);
    }
    await restoreLegacy({intent:legacy,messageOrigin:provenance});
    await heading(c,first.title).waitFor();await c.locator('video:visible').waitFor();
    check('pre-digest history resolves author binding by exact key',site.reads.filter(r=>r.name==='GetReportByOrigin').at(-1).origin_key,legacyKey);
    await restoreLegacy({intent:legacy,originKey:'home-request/v1:de35409c-a17f-4198-8dc5-f7e42f792641'});
    await c.getByText(/没有已登记汇报/).first().waitFor();
    check('unregistered history cannot mint a report',site.reports.size,2);
    check('all legacy restoration is read only',writes().map(r=>r.name),['StartReportMedia','RefreshReportRevision']);
    check('no script errors',errors,[]);site.result({checks,requests:site.reads});
  }finally{await site.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});
