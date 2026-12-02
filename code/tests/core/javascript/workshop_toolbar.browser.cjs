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
    const separator = root.getByRole('separator', {name:'模板栏宽度'});
    const startWidth = Number(await separator.getAttribute('aria-valuenow'));
    await separator.press('ArrowRight');
    assert.equal(Number(await separator.getAttribute('aria-valuenow')), startWidth + 16);
    await separator.press('Shift+ArrowLeft');
    assert.equal(Number(await separator.getAttribute('aria-valuenow')), startWidth);
    const area = await separator.boundingBox();
    await page.mouse.move(area.x + area.width/2, area.y + 15);
    await page.mouse.down();
    await page.mouse.move(area.x + area.width/2 + 65, area.y + 15);
    await page.mouse.up();
    assert.equal(Number(await separator.getAttribute('aria-valuenow')), startWidth + 65);
    const libraryKey = await root.locator('[data-workshop-library-items]').evaluate(shelf =>
      PortalState.storage.key('portal.workshop.library-width.' + JSON.stringify([PortalIdentity.username(), shelf.id])));
    assert.equal(await page.evaluate(k=>localStorage.getItem(k), libraryKey), String(startWidth + 65));
    await separator.dblclick();
    assert.equal(Number(await separator.getAttribute('aria-valuenow')), startWidth);
    assert.equal(await page.evaluate(k=>localStorage.getItem(k), libraryKey), null);
    assert.equal(await dirty(), false);
    assert.equal(await view.innerText(),'视图');
    assert.deepEqual(await viewMenu.locator('[data-choice]').allTextContents(),['图','列表','JSON']);
    await view.focus();
    await view.press('ArrowDown');
    await page.keyboard.press('ArrowDown');
    await page.keyboard.press('Enter');
    assert.equal(await view.innerText(),'视图');
    assert.equal(await toolbar.isVisible(),true);
    assert.equal(await resident.isDisabled(),true);
    assert.equal(await dirty(),false);
    await view.press('ArrowDown');
    await page.keyboard.press('End');
    await page.keyboard.press('Enter');
    assert.equal(await view.innerText(),'视图');
    assert.equal(await root.locator('[data-code-editor]').isVisible(),true);
    assert.equal(await dirty(),false);
    await view.press('ArrowDown');
    await page.keyboard.press('Home');
    await page.keyboard.press('Enter');
    assert.equal(await view.innerText(),'视图');
    assert.equal(await root.locator('[data-workshop-history="undo"]').isDisabled(),true);
    assert.equal(await dirty(),false);

    await page.evaluate(async()=>{
      const list=(await execute('ListTemplates')).templates;
      await workshop.openTemplate(list.find(row=>row.kind==='prompt').template_id);
    });
    const promptCard=root.getByRole('dialog',{name:'交办'});
    assert.equal(await promptCard.isVisible(),true);
    assert.equal(await promptCard.locator('.workshopTools').count(),0);
    await promptCard.locator('[data-card-close]').click();
    assert.equal(await resident.isEnabled(),true);

    await page.evaluate(async()=>{
      const {template}=await execute('CreateTemplate',{template:{kind:'structure',title:'已有角色与元素',body:{
        roles:[{key:'target',from:'target'},{key:'worker',from:'new',settings:{}}],
        components:[{key:'observed',kind:'event_source',config:{event_type:'resident.message_received'}}],
        wires:[{key:'observed_target',kind:'watch',source:'observed',target:'target'}],
      }}});
      await workshop.openTemplate(template.template_id);
    });
    for(const [id,source] of [['target','target'],['worker','new']]){
      await root.locator(`.hatgNode[data-node-id="${id}"]`).click();
      const from=inspector.locator('[data-row-field="from"]');
      await page.waitForFunction(value=>document.querySelector('[data-graph-inspector] [data-row-field="from"]')?.value===value,source);
      assert.equal(await from.inputValue(),source);
      assert.equal(await from.isEnabled(),true);
    }
    await root.locator('.hatgNode[data-node-id="observed"]').click();
    assert.equal(await inspector.locator('[data-row-field="title"]').isVisible(),true);
    assert.equal(await dirty(),false);
    await page.evaluate(()=>workshop.openTemplate(''));

    assert.equal(await toolbar.getByRole('group',{name:'原语',exact:true}).count(),1);
    assert.equal(await toolbar.getByRole('group',{name:'绑定空位',exact:true}).count(),0);
    const kinds=await page.evaluate(()=>[...PortalLineageProgram.componentKinds,...Object.keys(PortalLineageProgram.controlPresets)]);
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
