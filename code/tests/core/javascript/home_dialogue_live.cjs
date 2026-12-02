'use strict';
// Native Home and Preview under a dedicated Resident session on a private HTTP site.
const assert=require('node:assert/strict');
const {startSite,mount,openReport,openTab}=require('./home_dialogue_site_fixture.cjs');
const homeAction=require('./home_dialogue_controls.cjs');
(async()=>{
  const site=await startSite(process.env.HOME_DIALOGUE_EVIDENCE||'/tmp/home-dialogue-live'),errors=[];
  try{
    const page=await site.newPage(),report=site.register('研究任务');
    page.on('pageerror',e=>errors.push(e.message));
    await mount(page,site.origin);
    assert.deepEqual(await page.evaluate(async()=>(await PortalIdentity.load()).principal),site.owner);
    await page.evaluate(address=>PortalPreview.request({resourceAddress:address}),site.design);
    const document=page.locator('.portalFileDocument:visible');await document.waitFor();
    assert.ok((await document.innerText()).includes(site.title));
    assert.ok((await page.locator('.homeDialogueConversation').innerText()).includes('Resident'));
    await openReport(page,report);await homeAction(page,'展开');
    assert.equal(await page.locator('.homeDialogue > header').count(),0);
    const density=await page.evaluate(()=>{
      const display=document.querySelector('.homeDialogueDisplay').getBoundingClientRect();
      const body=document.querySelector('.home-report').getBoundingClientRect();
      return {height:body.top-display.top,notice:document.querySelector('.homeDialogueEntry:not([hidden]) .homeDialogueEntryNotice').textContent,
        pathEditor:!!document.querySelector('.portalPreviewPathInput:not([hidden])')};
    });
    assert.ok(density.height<65,JSON.stringify(density));assert.equal(density.notice,'');assert.equal(density.pathEditor,false);await site.screenshot(page,'report-expanded-1440');
    const search=page.getByRole('searchbox',{name:'搜索汇报',exact:true});await search.fill('研究');
    if(await page.getByRole('button',{name:'锁定当前文件',exact:true}).isVisible())await homeAction(page,'固定展示');assert.equal(await page.getByRole('button',{name:'解除当前文件锁定'}).getAttribute('aria-pressed'),'true');
    await homeAction(page,'返回上一展示');await document.waitFor();assert.equal(await document.count(),1);
    await openTab(page,1);assert.equal(await search.inputValue(),'研究');
    await homeAction(page,'取消固定');await homeAction(page,'返回原布局');assert.equal(await search.inputValue(),'研究');
    for(const width of [390,720]){
      await page.setViewportSize({width,height:844});await homeAction(page,'展开');
      if(await page.locator('.homeDialogueTabs').isVisible())await page.locator('.homeDialogueTabs').getByRole('button',{name:'展示',exact:true}).click();
      assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),true);await site.screenshot(page,'report-expanded-'+width);
      await homeAction(page,'固定展示');await homeAction(page,'取消固定');await homeAction(page,'返回原布局');
    }
    assert.deepEqual(errors,[]);assert.deepEqual(site.writes,[]);
    site.result({principal:site.owner,density,readOnly:true,filterRetained:true,reads:site.reads,errors});
  }finally{await site.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});
