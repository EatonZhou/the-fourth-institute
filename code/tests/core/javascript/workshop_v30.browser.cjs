'use strict';
const assert=require('node:assert/strict'),fs=require('node:fs'),path=require('node:path');
const {chromium}=require("../../../management_portal/features/test_framework/tau_runtime/node_modules/playwright");
const folder=process.env.V30_EVIDENCE || '/tmp/workshop-v30-evidence';
fs.mkdirSync(folder,{recursive:true});

(async()=>{
  const browser=await chromium.launch({headless:true});
  const page=await browser.newPage({viewport:{width:1440,height:960},colorScheme:'light'});
  page.setDefaultTimeout(7500);
  try{
    await page.goto(process.env.WORKSHOP_TEST_ORIGIN);await page.evaluate(() => window.workshopFixtureReady);
    await page.evaluate(async lineageId=>{
      PortalI18n.apply('zh-CN');
      window.PortalIdentity={username:()=>'sample_admin',userId:async()=>'sample_admin',listUIAssociations:async()=>({items:[]})};
      window.PortalAPI={get:url=>fetch(url).then(response=>response.json())};
      window.execute=async(instruction,args={},options={})=>{
        const data=await (await fetch('/rpc',{method:'POST',headers:{'Content-Type':'application/json'},
          body:JSON.stringify({instruction,arguments:args,options})})).json();
        if(data.error)throw Error(data.error.message);
        return data.result;
      };
      await PortalTemplateWorkshopLoader.load();
      window.workshop=LineageTemplateWorkshop.mount({root:document.querySelector('#templateWorkshop'),lineageId,execute});
      await workshop.load();
      window.catalog=(await execute('ListTemplates')).templates;
    },process.env.WORKSHOP_TEST_LINEAGE);
    const root=page.locator('#templateWorkshop'),pathText=root.locator('[data-recipe-breadcrumb]');
    const screenshot=name=>root.screenshot({path:path.join(folder,name+'.png')});
    assert.equal(await root.locator('.templateGraphCanvas .hatgNode,.templateGraphCanvas .hatgPort').count(),0);
    await screenshot('blank-draft');
    const resolve=key=>page.evaluate(key=>catalog.find(row=>row.builtin_key===key).template_id,key);
    const open=async key=>page.evaluate(id=>workshop.openTemplate(id),await resolve(key));
    await open('family_role_steward');
    const info = root.locator('[data-workshop-info]');
    const dialog = root.locator('.workshopInfoOverlay');
    const duties = dialog.locator('li[data-duty]');
    const keys = () => duties.evaluateAll(items => items.map(item => item.dataset.duty));
    await info.click();
    const initial = await keys();
    assert.equal(initial.length, 8);
    for (const action of ['down','remove']) {
      await duties.first().locator(`[data-duty-action="${action}"]`).click();
      const expected = action === 'down' ? [initial[1], initial[0], ...initial.slice(2)] : initial.slice(1);
      assert.deepEqual(await keys(), expected);
      await dialog.locator('[data-close-template-info]').click();
      const undo = root.locator('[data-workshop-history="undo"]');
      await undo.click();
      await info.click();
      assert.deepEqual(await keys(), initial);
    }
    await dialog.locator('[data-close-template-info]').click();

    const library=root.locator('[data-workshop-library]');
    assert.equal(await page.evaluate(()=>catalog.filter(row=>row.builtin_key?.startsWith('family_duty_')).length),0);
    const router=await resolve('family_role_router');
    const tile=root.locator(`[data-workshop-library] [data-template-id="${router}"]`);
    await tile.locator('.templateThumbnailNode').first().waitFor({state:'attached'});
    await tile.hover();
    const hover=page.locator('.templateDutySummary:visible').filter({has:page.locator('[data-shelf-duty="route"]')});
    await hover.waitFor();
    assert.equal(await hover.locator('[data-shelf-duty="route"]').innerText(),'门面收到消息后，将消息路由到最合适的成员处');
    await page.screenshot({path:path.join(folder,'router-shelf-duties.png')});
    await hover.locator('[data-shelf-duty="route"]').click();
    await pathText.waitFor();
    assert.equal(await pathText.innerText(),'Router › 路由');
    assert.equal(await root.locator('[data-recipe-expand]').count(),0);
    const result={};
    async function capture(key){
      const titles=await root.locator('.hatgNode[data-node-id]').evaluateAll(nodes=>nodes.map(node=>node.dataset.nodeId));
      result[key]={path:await pathText.innerText(),titles};
      if(key === 'organization-summary_registration'){
        const duty = await page.evaluate(() => catalog.find(
          row => row.builtin_key === 'family'
        ).body.duties.find(d=>d.key==='summary_registration').body);
        assert.equal(await pathText.innerText(), 'Family › 摘要登记提醒');
        assert.deepEqual(titles, duty.components.map(component => component.key));
      } else assert.ok(titles.length, key);
      for(const width of [1440,600])for(const theme of ['auto','dark']){
        await page.setViewportSize({width,height:960});
        await page.evaluate(mode=>PortalTheme.setMode(mode),theme);
        await root.locator('[data-graph-fit]').click();
        await page.waitForTimeout(250);
        assert.ok(Number(await root.locator('.templateGraphCanvas').getAttribute('data-zoom'))>=.6);
        await screenshot(`${key}-${theme}-${width}`);
        if(key==='router-route'){
          await library.screenshot({path:path.join(folder,`library-${theme}-${width}.png`)});
          const positions=await root.locator('.hatgNode[data-node-id]').evaluateAll(nodes=>Object.fromEntries(nodes.map(node=>{
            const box=node.getBoundingClientRect();
            return [node.dataset.nodeId,{x:box.x+box.width/2,top:box.top,bottom:box.bottom}];
          })));
          const peer=positions.steward_resident,chain=Object.values(positions).filter(point=>point!==peer);
          assert.ok(peer.top>Math.max(...chain.map(point=>point.bottom)));
          const panel=await root.locator('.templateGraphCanvas').boundingBox();
          assert.ok(Object.values(positions).every(point=>point.x>panel.x && point.x<panel.x+panel.width));
          const links=root.locator('button.edgeLabelBtn[data-edge-id^="action:"][data-target-id="steward_resident"]');
          const [left,right]=await Promise.all([links.nth(0).boundingBox(),links.nth(1).boundingBox()]);
          assert.ok(left.x+left.width<=right.x || right.x+right.width<=left.x ||
            left.y+left.height<=right.y || right.y+right.height<=left.y,'handoff labels must not overlap');
        }
      }
      await page.setViewportSize({width:1440,height:960});
      await page.evaluate(()=>PortalTheme.setMode('auto'));
      await root.locator('[data-graph-fit]').click();
      assert.equal(await page.evaluate(()=>workshop.dirty()),false);
    }
    const handoffs=root.locator('.hatgEdge[data-edge-id^="action:"][data-target-id="steward_resident"]');
    assert.equal(await handoffs.count(),2);
    const relayLabel=root.locator('button[data-edge-id^="action:route_relay:"][data-target-id="steward_resident"]');
    assert.equal(await relayLabel.innerText(),'招募承接 · 路由复核');
    await relayLabel.click();
    assert.deepEqual(await root.locator('[data-duty-handoffs] li').allTextContents(),['招募承接','路由复核']);
    await root.locator('[data-close-recipe-inspector]').click();
    await capture('router-route');
    for(const id of ['facade_inbox','router','router_resident','route_relay','member_resident']){
      assert.equal(await root.locator(`.hatgNode[data-node-id="${id}"]`).count(),1,id);
    }
    assert.ok(await root.locator('.hatgEdge[data-source-id="route_relay"][data-target-id="member_resident"]').count());
    await root.locator('[data-duty-edit]').click();
    await page.waitForFunction(async()=> (await execute('ListTemplates')).templates.some(t=>t.body.source_duty?.duty_key==='route'));
    await page.waitForFunction(()=>!document.querySelector('[data-workshop-new]').disabled);
    assert.equal(await page.evaluate(()=>workshop.template().template_id),router);
    await open('family_role_steward');
    const holder=root.locator('.hatgNode[data-node-id="steward_resident"]');
    await holder.hover();
    const list=page.locator('.templateDutySummary:visible');
    await list.locator('[data-summary-duty="queue"]').waitFor();
    await screenshot('steward-resident-duties');
    await list.locator('[data-summary-duty="queue"]').click();
    const steward=['queue','summary','review','organization','info_forward','recruit','route_review','recovery'];
    for(const [index,key] of steward.entries()){
      await capture('steward-'+key);
      if(index<steward.length-1)await root.locator('[data-duty-next]').click();
    }
    assert.equal(await root.locator('[data-duty-next]').isDisabled(),true);
    await root.locator('[data-duty-previous]').click();
    assert.equal(await pathText.innerText(),result['steward-route_review'].path);
    await root.locator('[data-recipe-back]').click();
    assert.equal(await pathText.innerText(),'');
    await open('family');
    await root.locator('[data-organization-menu]').click();
    const organization=root.locator('.templateResidentOverlay:visible');
    await organization.locator('.residentMenuDuty summary').first().click();
    await organization.locator('[data-template-duty-graph="summary_registration"]').click();
    await capture('organization-summary_registration');
    assert.equal(await root.locator('[data-duty-next]').isDisabled(),true);
    await root.locator('[data-recipe-back]').click();
    const familyId=await resolve('family');
    await root.locator('.hatgNode[data-node-id="router_resident"]').hover();
    await root.locator('.templateDutySummary:visible [data-summary-duty="route"]').click();
    await root.locator('[data-duty-edit]').click();
    await page.waitForFunction(async()=> (await execute('ListTemplates')).templates.filter(t=>t.body.source_duty?.duty_key==='route').length===2);
    assert.equal(await page.evaluate(()=>workshop.template().template_id),familyId);
    fs.writeFileSync(path.join(folder,'paths.json'),JSON.stringify(result,null,2));
  }catch(error){
    await page.screenshot({path:path.join(folder,'failure.png')}).catch(()=>{});
    throw error;
  }finally{await browser.close();}
})().catch(error=>{console.error(error);process.exitCode=1;});
