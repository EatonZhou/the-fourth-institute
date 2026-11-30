'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {chromium} = require('../../../management_portal/features/test_framework/tau_runtime/node_modules/playwright');
const folder = process.env.WORKSHOP_TOOLBAR_EVIDENCE || '/tmp/workshop-toolbar-evidence';
fs.mkdirSync(folder,{recursive:true});

(async()=>{
  const browser = await chromium.launch({headless:true});
  const page = await browser.newPage({viewport:{width:1440,height:960},colorScheme:'light'});
  page.setDefaultTimeout(7500);
  try {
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
      const {LineageTemplateWorkshop}=await PortalTemplateWorkshopLoader.load();
      window.workshop=LineageTemplateWorkshop.mount({root:document.querySelector('#templateWorkshop'),lineageId,execute});
      await workshop.load();
    },process.env.WORKSHOP_TEST_LINEAGE);
    const root=page.locator('#templateWorkshop');
    const view=root.getByRole('button',{name:'视图',exact:true});
    const viewMenu=root.locator('[data-workshop-view-menu]');
    const toolbar=root.locator('.workshopTools');
    const resident=toolbar.getByRole('button',{name:'Resident',exact:true});
    const residentMenu=toolbar.locator('[data-resident-menu]');
    const inspector=root.locator('[data-graph-inspector]');
    const dirty=()=>page.evaluate(()=>workshop.dirty());
    assert.equal(await view.innerText(),'图');
    assert.deepEqual(await viewMenu.locator('[data-choice]').allTextContents(),['图','列表','JSON']);
    await view.focus();
    await view.press('ArrowDown');
    await page.keyboard.press('ArrowDown');
    await page.keyboard.press('Enter');
    assert.equal(await view.innerText(),'列表');
    assert.equal(await toolbar.isVisible(),false);
    assert.equal(await dirty(),false);
    await view.press('ArrowDown');
    await page.keyboard.press('End');
    await page.keyboard.press('Enter');
    assert.equal(await view.innerText(),'JSON');
    assert.equal(await root.locator('[data-code-editor]').isVisible(),true);
    assert.equal(await dirty(),false);
    await view.press('ArrowDown');
    await page.keyboard.press('Home');
    await page.keyboard.press('Enter');
    assert.equal(await view.innerText(),'图');
    assert.equal(await root.locator('[data-workshop-history="undo"]').isDisabled(),true);
    assert.equal(await dirty(),false);

    await page.evaluate(async()=>{
      const list=(await execute('ListTemplates')).templates;
      await workshop.openTemplate(list.find(row=>row.builtin_key==='expand_ideas').template_id);
    });
    assert.equal(await view.count(),0);
    assert.equal(await toolbar.isVisible(),false);

    await page.evaluate(async()=>{
      const {template}=await execute('CreateTemplate',{template:{kind:'structure',title:'已有角色与元素',body:{
        roles:[{key:'target',from:'target'},{key:'leader',from:'lineage_leader'},
          {key:'branch',from:'fork',fork_of:'leader',fork_mode:'full',settings:{}}],
        components:[],wires:[],match:[{key:'existing',kind:'event_source',op:'keep',where:{}},
          {key:'existing_watch',kind:'watch',source:'existing',target:'target',op:'keep',where:{}}],
      }}});
      await workshop.openTemplate(template.template_id);
    });
    for(const [id,source] of [['leader','lineage_leader'],['branch','fork']]){
      await root.locator(`.hatgNode[data-node-id="${id}"]`).click();
      const from=inspector.locator('[data-row-field="from"]');
      assert.equal(await from.inputValue(),source);
      assert.equal(await from.isEnabled(),true);
    }
    await root.locator('.hatgNode[data-node-id="existing"]').click();
    assert.equal(await inspector.locator('[data-element-extra]').isVisible(),true);
    assert.equal(await dirty(),false);
    await page.evaluate(()=>workshop.openTemplate(''));

    assert.equal(await toolbar.getByRole('group',{name:'原语',exact:true}).count(),1);
    assert.equal(await toolbar.getByRole('group',{name:'绑定空位',exact:true}).count(),0);
    const kinds=['event_source','effect','loop','filter','selector','reducer','seed','blackboard'];
    assert.deepEqual(await toolbar.locator('button[data-template-id]').evaluateAll(nodes=>nodes.map(node=>node.dataset.templateId)),
      ['workshop_resident',...kinds.map(kind=>'workshop_'+kind)]);
    const iconSize=await resident.boundingBox();
    const eventSize=await toolbar.locator('[data-template-id="workshop_event_source"]').boundingBox();
    assert.deepEqual([iconSize.width,iconSize.height],[eventSize.width,eventSize.height]);
    assert.equal(await resident.getAttribute('data-portal-tooltip'),'Resident');
    assert.deepEqual(await residentMenu.locator('[data-choice]').allTextContents(),['新建 Resident','目标 Resident（留空，施加时绑定）']);
    await resident.press('Enter');
    assert.equal(await residentMenu.isVisible(),true);
    await page.keyboard.press('Escape');
    assert.equal(await residentMenu.isVisible(),false);
    assert.equal(await resident.evaluate(node=>node===document.activeElement),true);
    assert.equal(await dirty(),false);
    await resident.press('ArrowDown');
    await page.keyboard.press('ArrowDown');
    await page.keyboard.press('Enter');
    const roles=()=>page.evaluate(()=>workshop.template().body.roles.map(({key,from})=>({key,from})));
    assert.deepEqual(await roles(),[{key:'target',from:'target'}]);
    const from=inspector.locator('[data-row-field="from"]');
    await from.selectOption('new');
    assert.deepEqual(await roles(),[{key:'target',from:'new'}]);
    assert.equal(await inspector.locator('[data-role-settings]').isVisible(),true);
    await from.selectOption('target');
    assert.deepEqual(await roles(),[{key:'target',from:'target'}]);
    const canvas=root.locator('.templateGraphCanvas');
    const bounds=await canvas.boundingBox();
    await resident.dragTo(canvas,{targetPosition:{x:bounds.width*.24,y:bounds.height*.73}});
    assert.deepEqual(await roles(),[{key:'target',from:'target'},{key:'new',from:'new'}]);
    assert.equal(await residentMenu.isVisible(),false);
    await from.selectOption('target');
    assert.deepEqual(await roles(),[{key:'target',from:'target'},{key:'new',from:'target'}]);
    await from.selectOption('new');
    await resident.click();
    await residentMenu.locator('[data-choice="new"]').click();
    assert.equal((await roles()).at(-1).from,'new');
    assert.equal(await dirty(),true);
    await root.locator('[data-graph-arrange]').click();
    await root.locator('.hatgNode[data-node-id="target"]').click();
    for(const width of [1440,600])for(const theme of ['auto','dark']){
      await page.setViewportSize({width,height:960});
      await page.evaluate(mode=>PortalTheme.setMode(mode),theme);
      await root.locator('[data-graph-fit]').click();
      await page.waitForTimeout(220);
      assert.equal(await view.isVisible(),true);
      assert.equal(await resident.isVisible(),true);
      assert.equal(await root.locator('[data-workshop-save]').isVisible(),true);
      await resident.click();
      await residentMenu.waitFor();
      await root.screenshot({path:path.join(folder,`toolbar-${theme}-${width}.png`)});
      await page.keyboard.press('Escape');
      await view.click();
      await viewMenu.waitFor();
      await root.screenshot({path:path.join(folder,`view-menu-${theme}-${width}.png`)});
      await page.keyboard.press('Escape');
    }
  } catch(error) {
    await page.screenshot({path:path.join(folder,'failure.png')}).catch(()=>{});
    throw error;
  } finally { await browser.close(); }
})().catch(error=>{console.error(error);process.exitCode=1;});
