'use strict';
// The disposable site owns all files and sessions, including the limited reader.
const assert=require('node:assert/strict');
const {startSite,mount,openReport,openTab}=require('./home_dialogue_site_fixture.cjs');
const homeAction=require('./home_dialogue_controls.cjs');
(async()=>{
  const site=await startSite(process.env.HOME_DIALOGUE_EVIDENCE||'/tmp/home-dialogue-resource-live'),errors=[],density=[];
  try{
    const page=await site.newPage(),report=site.register('研究任务');
    page.on('pageerror',e=>errors.push(e.message));await mount(page,site.origin);
    assert.deepEqual(await page.evaluate(async()=>(await PortalIdentity.load()).principal),site.owner);
    const openFile=async(p,address)=>{
      await p.evaluate(resourceAddress=>PortalPreview.request({resourceAddress,mode:'new-tab'}),address);
      await p.locator('.portalFileDocument:visible').waitFor();
    };
    const edit=page.getByRole('button',{name:'编辑当前文件的源码',exact:true});
    const save=page.getByRole('button',{name:'保存当前文件',exact:true});
    await openFile(page,site.design);await homeAction(page,'展开');
    for(const width of [1440,390]){
      await page.setViewportSize({width,height:width===390?844:1000});
      await page.evaluate(()=>document.documentElement.style.fontSize='20px');
      await page.waitForFunction(narrow=>document.querySelector('#root').dataset.narrow===String(narrow),width<760);
      if(width<760)await page.locator('.homeDialogueTabs').getByRole('button',{name:'展示',exact:true}).click();
      const geometry=await edit.evaluate(button=>{
        const bar=button.closest('.portalDocumentToolbar').getBoundingClientRect(), rect=button.getBoundingClientRect();
        const hit=document.elementFromPoint(rect.x+rect.width/2,rect.y+rect.height/2);
        return {barHeight:bar.height,gap:document.querySelector('.homeDialogueEntry:not([hidden]) .portalFileDocument').getBoundingClientRect().top-bar.bottom,
          selects:[...button.closest('.portalDocumentToolbar').querySelectorAll('select')].filter(el=>el.checkVisibility()).length,
          primaryEdit:button.checkVisibility(),hit:hit===button||button.contains(hit),overflow:document.documentElement.scrollWidth>innerWidth,
          panelBottom:document.querySelector('.homeDialogueExpanded').getBoundingClientRect().bottom,height:innerHeight};
      });
      density.push({width,...geometry});assert.ok(geometry.barHeight<=49,JSON.stringify(geometry));assert.ok(Math.abs(geometry.gap)<1,JSON.stringify(geometry));
      assert.equal(geometry.selects,0);assert.equal(geometry.primaryEdit,true);assert.equal(geometry.hit,true);assert.equal(geometry.overflow,false);assert.ok(geometry.panelBottom<=geometry.height);await site.screenshot(page,'resource-preview-'+width);
      assert.ok((await page.locator('.portalDocumentTab.is-active').innerText()).includes(site.title));
      await edit.click();await page.getByLabel('文件草稿').waitFor();assert.equal(await save.isEnabled(),false);
      await page.getByRole('button',{name:'以只读视觉模式查看当前文件',exact:true}).click();
      await page.locator('.portalFileDocument:visible').waitFor();
      const link=page.locator('.homeDialoguePreview a.portalPreviewDownloadButton').first();
      const download=await page.context().request.get(new URL(await link.getAttribute('href'),site.origin).href);
      assert.ok(download.ok());assert.ok((await download.text()).includes(site.title));
    }
    await openFile(page,site.address);await edit.click();
    const editor=page.locator('.homeDialogueEntry:not([hidden])').getByLabel('文件草稿'),before=await editor.inputValue(),saved=before+'\n独占编辑保存\n';
    await editor.fill(saved);await save.click();
    await page.waitForFunction(()=>document.querySelector('.portalDocumentToolbar [aria-label="保存当前文件"]')?.disabled);
    const content=await page.context().request.get(site.origin+'/api/resources/content',{params:{address:site.address}});
    assert.ok(content.ok());assert.equal(await content.text(),saved);
    assert.equal(site.writes.length,1);assert.equal(site.writes[0].address,site.address);
    await page.getByRole('button',{name:'以只读视觉模式查看当前文件',exact:true}).click();
    for(const width of [1440,390]){
      await page.setViewportSize({width,height:900});
      await page.waitForFunction(narrow=>document.querySelector('#root').dataset.narrow===String(narrow),width<760);
      if(width<760)await page.locator('.homeDialogueTabs').getByRole('button',{name:'展示',exact:true}).click();
      await page.locator('[data-portal-preview-path]').click();await page.locator('.portalPreviewPathInput').press('Escape');
      assert.equal(await page.locator('.portalPreviewPathInput:visible').count(),0);
    }
    await openReport(page,report);const generate=page.getByRole('button',{name:'生成讲解视频',exact:true});assert.equal(await generate.isEnabled(),true);
    await generate.evaluate(el=>window.originalReportGenerate=el);const search=page.getByRole('searchbox',{name:'搜索汇报',exact:true});await search.fill('研究');
    await homeAction(page,'返回上一展示');await edit.waitFor();await openTab(page,-1);
    assert.equal(await generate.evaluate(el=>el===window.originalReportGenerate),true);assert.equal(await search.inputValue(),'研究');
    const reader=await site.newPage(site.reader);await mount(reader,site.origin);await openFile(reader,site.address);
    assert.equal(await reader.getByRole('button',{name:'编辑当前文件的源码',exact:true}).isEnabled(),false);
    const refused=await reader.context().request.post(site.origin+'/api/instructions/execute',{data:{
      schema:'tfi.hatg-instruction.v2',instruction:'UpdateWorkspaceFile',arguments:{address:site.address,content:'reader write'},expected_version:{[site.address]:site.writes[0].version}}});
    assert.equal(refused.status(),403);
    assert.equal(await (await reader.context().request.get(site.origin+'/api/resources/content',{params:{address:site.address}})).text(),saved);
    assert.deepEqual(errors,[]);site.result({principal:site.owner,reader:site.reader,density,reads:site.reads,writes:site.writes,errors});
  }finally{await site.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});
