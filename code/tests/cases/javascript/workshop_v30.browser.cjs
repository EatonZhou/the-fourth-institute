'use strict';
const assert=require('node:assert/strict'),fs=require('node:fs'),path=require('node:path');
const {chromium}=require('../../../management_portal/test_framework/tau_runtime/node_modules/playwright');
const folder=process.env.V30_EVIDENCE || '/tmp/workshop-v30-evidence';
fs.mkdirSync(folder,{recursive:true});

(async()=>{
  const browser=await chromium.launch({headless:true});
  const page=await browser.newPage({viewport:{width:1440,height:960},colorScheme:'light'});
  page.setDefaultTimeout(7500);
  try{
    await page.goto(process.env.WORKSHOP_TEST_ORIGIN);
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
    const router=await resolve('family_role_router');
    const tile=root.locator(`[data-workshop-library] [data-template-id="${router}"]`);
    await tile.locator('.templateThumbnailNode').first().waitFor({state:'attached'});
    await tile.hover();
    const hover=page.locator('.templateDutySummary:visible').filter({has:page.locator('[data-shelf-duty="route"]')});
    await hover.waitFor();
    await page.screenshot({path:path.join(folder,'router-shelf-duties.png')});
    await hover.locator('[data-shelf-duty="route"]').click();
    await pathText.waitFor();
    assert.match(await pathText.innerText(),/Router ›/);
    assert.equal(await root.locator('[data-recipe-expand]').count(),0);
    const result={};
    async function capture(key){
      const titles=await root.locator('.hatgNode[data-node-id]').evaluateAll(nodes=>nodes.map(node=>node.dataset.nodeId));
      result[key]={path:await pathText.innerText(),titles};
      assert.ok(titles.length);
      for(const width of [1440,600])for(const theme of ['auto','dark']){
        await page.setViewportSize({width,height:960});
        await page.evaluate(mode=>PortalTheme.setMode(mode),theme);
        await root.locator('[data-graph-fit]').click();
        await page.waitForTimeout(250);
        assert.ok(Number(await root.locator('.templateGraphCanvas').getAttribute('data-zoom'))>=.6);
        await screenshot(`${key}-${theme}-${width}`);
      }
      await page.setViewportSize({width:1440,height:960});
      await page.evaluate(()=>PortalTheme.setMode('auto'));
      await root.locator('[data-graph-fit]').click();
      assert.equal(await page.evaluate(()=>workshop.dirty()),false);
    }
    await capture('router-route');
    for(const id of ['facade_inbox','router','router_resident','route_relay','member_resident']){
      assert.equal(await root.locator(`.hatgNode[data-node-id="${id}"]`).count(),1,id);
    }
    assert.ok(await root.locator('.hatgEdge[data-source-id="route_relay"][data-target-id="member_resident"]').count());
    await root.locator('[data-duty-edit]').click();
    await page.waitForFunction(()=>workshop.template().body.organization?.task==='route');
    assert.equal(await root.locator('[data-replace-duty]').isVisible(),true);
    await root.locator('[data-replace-duty]').click();
    await page.waitForFunction(()=>workshop.template().kind==='role' && !workshop.template().builtin_key);
    const replacement=await page.evaluate(async()=>({
      role:workshop.template().template_id,
      ref:workshop.template().body.duties[0],
      source:(await execute('GetTemplate',{template_id:catalog.find(row=>row.builtin_key==='family_role_router').template_id})).template.body.duties[0],
    }));
    assert.notEqual(replacement.role,router);
    assert.notEqual(replacement.ref,replacement.source);
    await open('family_role_steward');
    const holder=root.locator('.hatgNode[data-node-id="steward_resident"]');
    await holder.hover();
    const list=root.locator('.templateDutySummary:visible');
    await list.locator('[data-summary-duty="queue"]').waitFor();
    await screenshot('steward-resident-duties');
    await list.locator('[data-summary-duty="queue"]').click();
    const steward=['queue','summary','review','organization','info_forward','recruit','route_review','recovery','quota'];
    for(const [index,key] of steward.entries()){
      await capture('steward-'+key);
      if(index<steward.length-1)await root.locator('[data-duty-next]').click();
    }
    assert.equal(await root.locator('[data-duty-next]').isDisabled(),true);
    await root.locator('[data-duty-previous]').click();
    assert.equal(await pathText.innerText(),result['steward-recovery'].path);
    await root.locator('[data-recipe-back]').click();
    assert.equal(await pathText.innerText(),'');
    await open('family');
    await root.locator('[data-organization-menu]').click();
    const organization=root.locator('.templateResidentOverlay:visible');
    await organization.locator('.residentMenuDuty summary').first().click();
    await organization.locator('[data-template-duty-graph="summary_registration"]').click();
    await capture('organization-summary_registration');
    await root.locator('[data-duty-next]').click();
    await capture('organization-role_intake_assurance');
    await root.locator('[data-recipe-back]').click();
    const familyId=await resolve('family');
    await root.locator('.hatgNode[data-node-id="router_resident"]').hover();
    await root.locator('.templateDutySummary:visible [data-summary-duty="route"]').click();
    await root.locator('[data-duty-edit]').click();
    await page.waitForFunction(()=>workshop.template().body.organization?.task==='route');
    await root.locator('[data-replace-duty]').click();
    await page.waitForFunction(id=>workshop.template().kind==='familize'&&workshop.template().template_id!==id,familyId);
    const familyChain=await page.evaluate(async()=>{
      const role=workshop.template().body.role_templates.router;
      const ref=(await execute('GetTemplate',{template_id:role})).template.body.duties[0];
      return {role,ref};
    });
    assert.notEqual(familyChain.role,router);
    assert.notEqual(familyChain.ref,replacement.source);
    fs.writeFileSync(path.join(folder,'paths.json'),JSON.stringify(result,null,2));
  }catch(error){
    await page.screenshot({path:path.join(folder,'failure.png')}).catch(()=>{});
    throw error;
  }finally{await browser.close();}
})().catch(error=>{console.error(error);process.exitCode=1;});
