module.exports = async (page, assert, homeAction) => {
  const a='article_0123456789ab', b='article_abcdefabcdef', c='article_111111111111', d='article_222222222222';
  const tabs=page.locator('.homeDialoguePreview [data-portal-document-tab]');
  const address=page.locator('.homeDialoguePreview [data-portal-preview-path]');
  const open=async(resourceAddress,mode)=> {
    await page.evaluate(({resourceAddress,mode})=>PortalPreview.request({resourceAddress,mode}),{resourceAddress,mode});
    await page.waitForFunction(value=>document.querySelector('.homeDialoguePreview [data-portal-preview-path]')?.textContent.includes(value),resourceAddress);
    await page.waitForFunction(()=>document.querySelector('.homeDialogueEntry:not([hidden]) .portalFileDocument')?.textContent.includes('original'));
  };
  await open(a); assert.equal(await tabs.count(),1);
  // Exercise the production file reader, project map and native Back action.
  await page.addStyleTag({url:'/static/portal_workbench.css'});
  await page.evaluate(() => {
    window.workspaceContent = Array.from({length:160}, (_, i) => 'original source line ' + i).join('\n');
    const execute = PortalInstructionClient.execute;
    PortalInstructionClient.execute = (name, args, options) => name === 'GetProject'
      ? Promise.resolve({project:{id:args.project_id},team:{}}) : execute(name,args,options);
    window.PortalToolClient = {execute:async (_tool, name) => {
      if (name !== 'GetResearchMap') throw new Error(name);
      return {directions:[],outputs:{},revision:1,goal:'Map fixture'};
    }};
  });
  const source = 'workspace_0123456789ab/file/notes%20100%25.md';
  const reader = page.locator('.homeDialogueEntry:not([hidden]) .portalFileDocument');
  await open(source);
  assert.equal(await reader.evaluate(el => (el.scrollTop = 660, el.scrollTop)),660);
  const map = page.locator('.homeDialogueEntry:not([hidden]) [data-map-viewport]');
  const openMap = async () => {
    await page.evaluate(() => PortalPreview.request(PortalDisplayProtocol.previewRequest({
      view:'map', target:{kind:'project',id:'fixture-project'},
    })));
    await map.waitFor();
  };
  await openMap();
  await page.evaluate(() => {window.holdPreview = true; window.denyPreview = true;});
  await homeAction(page,'返回上一展示');
  await page.waitForFunction(() => typeof window.finishPreview === 'function');
  assert.equal(await reader.count(),0,'source remains hidden pending authorization');
  await page.evaluate(() => {window.holdPreview = false; finishPreview();});
  await page.getByText('当前来源不可读',{exact:true}).waitFor();
  assert.ok(await map.isVisible(),'denied return retains the current map');
  await page.evaluate(() => {window.denyPreview = false;});
  await homeAction(page,'返回上一展示');
  await reader.waitFor();
  assert.equal(await reader.evaluate(el => el.scrollTop),660,'authorized Back returns to the same line');
  await page.evaluate(() => {
    // A renderer may return its handle before it has laid out the document.
    window.removeDelayedRenderer = PortalPreview.registerRenderer({
      id:'delayed-file-layout', priority:10000, accepts:doc => doc.content.includes('original source line'),
      render(root, doc) {
        return {promise:new Promise(resolve => {
          window.finishLayout = () => {
            const pre = document.createElement('pre');
            pre.textContent = doc.content;
            root.replaceChildren(pre);
            resolve();
          };
        })};
      },
    });
    window.holdPreview = true;
    window.finishPreview = null;
    window.dispatchEvent(new Event('portal:permissions-changed'));
  });
  await page.waitForFunction(() => typeof window.finishPreview === 'function');
  assert.ok(await reader.isHidden(),'source is hidden again while permissions are refreshed');
  await page.evaluate(() => {window.holdPreview = false; finishPreview();});
  await reader.waitFor();
  await page.evaluate(() => {finishLayout(); removeDelayedRenderer();});
  assert.equal(await reader.evaluate(el => el.scrollTop),660,'reauthorization restores position after asynchronous layout');
  await openMap();
  await page.evaluate(() => {window.holdPreview = true; window.finishPreview = null;});
  await homeAction(page,'返回上一展示');
  await page.waitForFunction(() => typeof window.finishPreview === 'function');
  await page.evaluate(() => {window.holdPreview = false;});
  await open(a);
  await page.evaluate(() => finishPreview());
  await page.waitForFunction(() => document.querySelectorAll('.homeDialogueEntry').length === 1);
  assert.ok((await address.textContent()).includes(a),'late Back cannot restore over a newer selection');
  await open(b); assert.equal(await tabs.count(),1,'ordinary open replaces the unlocked tab');
  await homeAction(page,'返回上一展示'); await page.waitForFunction(value=>document.querySelector('.homeDialoguePreview [data-portal-preview-path]').textContent.includes(value),a);
  assert.equal(await tabs.count(),1,'back follows locators without becoming another tab');
  await homeAction(page,'固定展示'); await open(b); assert.equal(await tabs.count(),2);
  const pin = page.locator('.homeDialoguePreview [aria-pressed][data-portal-icon="pin"]');
  assert.equal(await pin.getAttribute('aria-pressed'),'false','ordinary open creates an unlocked preview');
  await open(c);
  assert.equal(await tabs.count(),2,'C replaces the unlocked B while A stays pinned');
  assert.equal(await pin.getAttribute('aria-pressed'),'false');
  await open(b);
  await open(a); assert.equal(await tabs.count(),2,'opening an existing target activates its tab');
  assert.equal(await pin.getAttribute('aria-pressed'),'true','A retains its own pin');
  await homeAction(page,'取消固定'); await open(c); assert.equal(await tabs.count(),2,'unlock replaces only the selected tab');
  await page.getByRole('button',{name:'编辑当前文件的源码',exact:true}).click(); await page.getByRole('textbox',{name:'文件草稿',exact:true}).fill('keep this draft');
  await page.evaluate(()=>{window.confirmCalls=0;PortalUI.confirm=async()=>{confirmCalls++;return false;};});
  await page.evaluate(resourceAddress=>PortalPreview.request({resourceAddress}),d);
  await page.waitForFunction(()=>confirmCalls===1);
  assert.ok((await address.textContent()).includes(c)); assert.equal(await page.getByRole('textbox',{name:'文件草稿',exact:true}).inputValue(),'keep this draft');
  assert.equal(await tabs.count(),2,'cancel keeps identity, tab set and draft');
  await open(d,'new-tab'); assert.equal(await tabs.count(),3);
  assert.equal(await page.evaluate(()=>confirmCalls),1,'explicit new tab preserves draft without discard');
  await open(c); assert.equal(await page.getByRole('textbox',{name:'文件草稿',exact:true}).inputValue(),'keep this draft');
  await homeAction(page,'取消固定');
  await page.evaluate(()=>{PortalUI.confirm=async()=>true;window.denyPreview=true;});
  await page.evaluate(resourceAddress=>PortalPreview.request({resourceAddress}),a);
  await page.getByText('当前来源不可读',{exact:true}).waitFor();
  assert.ok((await address.textContent()).includes(c)); assert.equal(await page.getByRole('textbox',{name:'文件草稿',exact:true}).inputValue(),'keep this draft','failed replacement preserves the draft');
  assert.equal(await tabs.count(),3);
  await page.evaluate(()=>{window.denyPreview=false;window.holdPreview=true;});
  await page.evaluate(resourceAddress=>PortalPreview.request({resourceAddress}),a);
  await page.waitForFunction(()=>typeof finishPreview==='function');
  await homeAction(page,'固定展示');
  await page.evaluate(()=>{window.holdPreview=false;finishPreview();});
  await page.waitForFunction(()=>document.querySelectorAll('.homeDialogueEntry').length===3);
  assert.ok((await address.textContent()).includes(c),'locking during a read protects the current document');
  await homeAction(page,'取消固定');
  await page.evaluate(()=>{window.holdPreview=true;window.finishPreview=null;});
  await page.evaluate(resourceAddress=>PortalPreview.request({resourceAddress}),a);
  await page.waitForFunction(()=>typeof finishPreview==='function');
  await page.evaluate(()=>{window.holdPreview=false;});
  await open(b); await page.evaluate(()=>finishPreview());
  await page.waitForFunction(()=>document.querySelectorAll('.homeDialogueEntry').length===3);
  assert.ok((await address.textContent()).includes(b)); assert.equal(await tabs.count(),3,'late read never replaces the newest selection');
  await checkSlideZoom(page, assert);
  await page.evaluate(()=>controller.destroy());
};

async function checkSlideZoom(page, assert) {
  // A wide slide at 20% is still wider than the AMA side panel.
  const slides = await page.context().browser().newPage();
  await slides.setContent('<div style="break-after:page">Wide slide</div>'.repeat(4));
  const pdf = await slides.pdf({width:'54.59in',height:'30.71in'});
  await slides.close();
  // Let the document arrive while the AMA preview pane has no layout.
  const pane = page.locator('.homeDialoguePreview');
  await page.route('**/slides.pdf*', async route => {
    await pane.evaluate(el => { el.style.display = 'none'; });
    await route.fulfill({contentType:'application/pdf',body:pdf});
  });
  await page.addStyleTag({url:'/static/portal_themes.css'});
  await page.evaluate(() => {
    document.documentElement.dataset.portalTheme='liquid-glass';
    const resourceAddress='workspace_0123456789ab/file/slides.pptx';
    PortalResourceChips.loadPreview=async () => ({
      source:'resource', resource_address:resourceAddress, resource_id:resourceAddress.split('/')[0],
      title:'slides.pptx', path:resourceAddress, kind:'binary', version:1,
      content_url:'/slides.pptx', preview_url:'/slides.pdf',
    });
    PortalPreview.request({resourceAddress});
  });
  const viewer=page.locator('.homeDialoguePreview [data-portal-pdf-viewer][data-pdf-status="done"]');
  await viewer.waitFor({state:'attached'});
  const cover=viewer.locator('.previewPdfPage').first().locator('canvas');
  assert.ok(await cover.evaluate(c=>c.width>1 && c.height>1), 'hidden pane must not collapse the cover bitmap');
  await pane.evaluate(el => { el.style.display = ''; });
  await page.waitForFunction(()=>{
    const el=document.querySelector('.homeDialoguePreview [data-portal-pdf-viewer]');
    const canvas=el.querySelector('canvas');
    return el.clientWidth>0 && el.scrollWidth<=el.clientWidth &&
      Math.abs(canvas.width - canvas.clientWidth * devicePixelRatio)<=2;
  });
  const slide=viewer.locator('.previewPdfPage').first();
  const controls=page.locator('.homeDialoguePreview [data-preview-zoom-controls]');
  const width=async () => (await slide.boundingBox()).width;
  const fit=await width();
  const bounds=await page.locator('.homeDialoguePreview .portalFileDocument:visible').boundingBox();
  const buttons=await controls.boundingBox();
  assert.ok(buttons.y+buttons.height<=bounds.y+bounds.height+1, JSON.stringify({bounds,buttons,fit}));
  assert.ok(await viewer.evaluate(el=>el.scrollWidth<=el.clientWidth && el.scrollHeight>el.clientHeight));
  await controls.locator('[data-preview-zoom-out]').click();
  assert.ok(await width()<fit-1);
  await controls.locator('[data-preview-zoom-reset]').click();
  assert.equal(await width(),fit);
  await controls.locator('[data-preview-zoom-in]').click();
  assert.ok(await width()>fit+1);
  await viewer.evaluate(el=>{el.scrollTop=el.scrollHeight;});
  assert.equal((await controls.boundingBox()).y,buttons.y);
  await controls.locator('[data-preview-zoom-reset]').click();
  await page.setViewportSize({width:960,height:860});
  await page.waitForFunction(()=> {
    const el=document.querySelector('.homeDialoguePreview [data-portal-pdf-viewer]');
    return el.scrollWidth<=el.clientWidth;
  });
  assert.ok(await width()<fit-1);
}
