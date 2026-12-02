'use strict';
const assert=require('node:assert/strict');
const {startSite,mount,openTab,openReport,makeVideo}=require('./home_dialogue_site_fixture.cjs');
const homeAction=require('./home_dialogue_controls.cjs');
(async()=>{
  const site=await startSite(process.env.HOME_DIALOGUE_LIFECYCLE_EVIDENCE||'/tmp/home-dialogue-lifecycle'), reads=site.reads;
  const reportReads=()=>reads.filter(r=>r.name==='ResolveResource'||r.name==='StartReportMedia'||r.name==='ValidateReportSources');
  const evidence={events:[],errors:[]};
  try{
    const page=await site.newPage(site.user);
    await page.goto(site.origin+'/away');site.video=await makeVideo(page,8000);
    page.on('pageerror',e=>evidence.errors.push(e.message));
    await page.exposeFunction('recordLifecycle',record=>evidence.events.push(record));
    await page.addInitScript(()=>{
      for(const name of ['pagehide','pageshow','beforeunload'])window.addEventListener(name,e=>recordLifecycle({name,persisted:e.persisted,trusted:e.isTrusted,timeOrigin:performance.timeOrigin,at:Date.now()}));
    });
    await mount(page,site.origin,{chat:true});
    const first=site.register('lifecycle-first'), second=site.register('lifecycle-second');
    const state=()=>page.evaluate(()=>({timeOrigin:performance.timeOrigin,expanded:!!document.querySelector('.homeDialogueExpanded'),pane:document.querySelector('.homeDialogue').dataset.pane,
      entries:document.querySelectorAll('.homeDialogueEntry').length,title:document.querySelector('.portalDocumentTab.is-active .portalDocumentTabLabel')?.textContent||'',
      pinned:!!document.querySelector('.portalDocumentTab.is-pinned'),videos:document.querySelectorAll('video').length}));
    await openReport(page,first);await homeAction(page,'展开');await openReport(page,second);await homeAction(page,'返回上一展示');
    assert.equal(await page.getByRole('button',{name:'解除当前文件锁定',exact:true}).getAttribute('aria-pressed'),'true');
    await page.getByRole('button',{name:'生成讲解视频',exact:true}).click();
    const video=page.locator('video:visible');await video.waitFor();
    await page.waitForFunction(()=>document.querySelector('video')?.readyState>=2);
    await video.focus();await video.press('Space');await page.waitForFunction(()=>{const v=document.querySelector('video');return !v.paused&&v.currentTime>.3;});
    await video.press('Space');await page.waitForFunction(()=>document.querySelector('video').paused);
    await page.evaluate(()=>window.originalVideo=document.querySelector('video'));
    await video.press('ArrowRight');
    const afterKey=await state();assert.equal(afterKey.expanded,true);assert.equal(afterKey.entries,2);
    assert.equal(await page.evaluate(()=>originalVideo===document.querySelector('video')),true);
    evidence.afterKey=afterKey;
    // Stable or older Web generations cannot trigger navigation.
    await page.evaluate(()=>{for(const stamp of [100,100,99])window.dispatchEvent(new CustomEvent('portal:events-ready',{detail:{server_started_at:stamp}}));});
    assert.equal((await state()).timeOrigin,afterKey.timeOrigin);
    // A new Web process reloads the page but saved history never opens itself.
    const beforeRestartReads=reportReads().length;
    await Promise.all([page.waitForEvent('domcontentloaded'),page.evaluate(()=>window.dispatchEvent(new CustomEvent('portal:events-ready',{detail:{server_started_at:200}})))]);
    await page.locator('[data-portal-document-tab]').first().waitFor({state:'attached'});
    evidence.afterRestart=await state();await site.screenshot(page,'after-restart');
    assert.notEqual(evidence.afterRestart.timeOrigin,afterKey.timeOrigin);
    assert.equal(evidence.afterRestart.entries,2,'new document restores host history');
    assert.equal(evidence.afterRestart.expanded,true);assert.equal(evidence.afterRestart.pinned,true);assert.equal(evidence.afterRestart.pane,'conversation');
    assert.equal(evidence.afterRestart.title,'');assert.equal(reportReads().length,beforeRestartReads,'restoration performs no report reads');
    async function openFirstHistory(){
      await openTab(page,0);
    }
    await openFirstHistory();
    await page.getByRole('heading',{name:'lifecycle-first',exact:true}).waitFor();
    assert.equal(await page.locator('video').count(),1,'fixed report restores its persisted media');
    assert.equal(reads.filter(r=>r.name==='RefreshReportRevision').length,0,'restoring target never replays materialization');
    assert.equal(reads.filter(r=>r.name==='StartReportMedia').length,1,'restoring media never regenerates it');
    // Persisted pagehide is a suspension, not destruction of history instances.
    await video.waitFor();
    await page.evaluate(()=>{window.cachedVideo=document.querySelector('video');window.cachedEntry=document.querySelector('.homeDialogueEntry');window.dispatchEvent(new PageTransitionEvent('pagehide',{persisted:true}));});
    await page.evaluate(()=>window.dispatchEvent(new PageTransitionEvent('pageshow',{persisted:true})));
    await page.getByRole('heading',{name:'lifecycle-first',exact:true}).waitFor();
    assert.equal(await page.evaluate(()=>cachedVideo===document.querySelector('video')&&cachedEntry===document.querySelector('.homeDialogueEntry')),true);
    evidence.cacheRestore=await state();assert.equal(evidence.cacheRestore.expanded,true);
    await page.goto(site.origin+'/away');await page.goBack();
    await page.waitForSelector('[data-portal-document-tab]',{state:'attached'});
    if((await state()).title==='')await openFirstHistory();
    await page.getByRole('heading',{name:'lifecycle-first',exact:true}).waitFor();
    evidence.actualBack={...await state(),pageshow:evidence.events.filter(e=>e.name==='pageshow'&&e.trusted).at(-1)};
    assert.equal(evidence.actualBack.entries,2);assert.equal(evidence.actualBack.expanded,true);
    if(evidence.actualBack.pageshow.persisted)assert.equal(await page.evaluate(()=>cachedVideo===document.querySelector('video')),true);
    site.denied=true;await page.reload();await page.waitForSelector('[data-portal-document-tab]',{state:'attached'});
    assert.equal(await page.getByText(/fixture permission revoked/).count(),0,'revoked history does not surface an unsolicited error');
    await openFirstHistory();await page.getByText(/fixture permission revoked/).first().waitFor();
    evidence.deniedRestore=await state();assert.equal(await page.getByRole('heading',{name:'lifecycle-first',exact:true}).count(),0);
    site.denied=false;await site.switchIdentity(page,site.otherUser);await page.reload();await page.waitForFunction(()=>!!window.host);
    assert.equal((await state()).entries,0,'different identity cannot adopt history');
    evidence.otherIdentity=await state();assert.deepEqual(evidence.errors,[]);evidence.passed=true;
    site.result({...evidence,reads:reportReads()});

  }finally{await site.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});
