'use strict';
const { staticPath: fixtureStaticPath } = require("../../support/frontend_fixture_paths.cjs");

const assert=require('node:assert/strict');
const fs=require('node:fs'),path=require('node:path');
module.exports=async({page})=>{
  const portalRoot=path.resolve(__dirname,'../../../management_portal');
  const frameworkRoot=path.resolve(__dirname, "../../../management_portal/features/test_framework");
  const prompt=fs.readFileSync(path.resolve(__dirname, "../../../management_portal/features/test_framework/config/tau_runner_prompt.md"),'utf8');
  const example=prompt.match(/```js\n(\/\/ tau-workspace-root-read\n[\s\S]*?)\n```/);
  assert.ok(example);
  const install=new Function('require','frameworkRoot','portal','origin','workspaceId','directoryPath','record',
    example[1]+'; return directoryObserver;');
  const workspaceId='workspace_777777777777',directoryPath='/fixture/tau-owned-directory';
  const origin=new URL(page.url()).origin,rows=[],ids=new WeakMap();let sequence=0,loads=0;
  const started=request=>ids.set(request,'native-directory-'+(++sequence));
  page.on('request',started);
  const instructionPath='/api/instructions/execute';
  const address=workspaceId+'/file';
  const fixturePattern='**'+instructionPath;
  const readBody=(target, extra={})=>({instruction:'ReadResource',arguments:{address:target,...extra}});
  await page.route(fixturePattern,route=>{
    const body=route.request().postDataJSON();
    if(body?.instruction!=='ReadResource' || !String(body.arguments?.address).startsWith(address))
      return route.fallback();
    const exact=body.arguments.address===address && !body.arguments.meta_only && !body.arguments.preview;
    if(exact)loads++;
    return route.fulfill({json:{status:'committed',result:{kind:'directory',
      entries:[{name:'sample.txt',path:'sample.txt',kind:'file',size:5}]}}});
  });
  for(const [globalName,file] of [['PortalFileTree','portal_file_tree.js'],['PortalPersonalWorkspaces','portal_personal_workspaces.js']])
    if(!await page.evaluate(name=>!!window[name],globalName))await page.addScriptTag({path:fixtureStaticPath(file)});
  await page.evaluate(()=>{
    const root=document.createElement('section');root.id='sample-native-workspace';
    root.style.cssText='position:fixed;top:10px;left:10px;width:550px;height:350px;background:white;z-index:99999';
    document.body.append(root);
    window.sampleNativeWorkspace=PortalPersonalWorkspaces.mount({root,onOpen(){}});
  });
  const observer=install(require,frameworkRoot,{page,requestId:r=>ids.get(r)},origin,workspaceId,directoryPath,r=>rows.push(r));
  const observedRequest=(request, expected)=>{
    if(new URL(request.url()).pathname!==instructionPath || request.method()!=='POST')return false;
    const body=request.postDataJSON();
    return body?.instruction===expected.instruction && body.arguments?.address===expected.arguments.address
      && Boolean(body.arguments.meta_only)===Boolean(expected.arguments.meta_only);
  };
  const waiting=(expected=readBody(address))=>page.waitForResponse(r=>observedRequest(r.request(),expected));
  try {
    const original=waiting();
    await page.evaluate(args=>sampleNativeWorkspace.openResource(args),{workspaceId,title:'Native shared root',path:directoryPath});
    const response=await original,receipt=await observer.original(response);
    assert.equal(observer.hasOriginalResponse(response),true);
    assert.equal(receipt.request_id,ids.get(response.request()));assert.equal(receipt.body_status,'read');
    assert.equal(receipt.transport,'instruction');
    assert.equal(receipt.body.result.kind,'directory');assert.equal(receipt.body.result.entries[0].name,'sample.txt');
    const root=page.locator('#sample-native-workspace');
    await root.getByRole('treeitem',{name:'sample.txt',exact:true}).waitFor({state:'visible'});
    assert.equal(await root.getAttribute('aria-busy'),'false');
    assert.equal(await root.getAttribute('data-workspace-resident-id'),'','resource entry is not a Resident binding');
    const firstLoads=loads;
    await page.evaluate(args=>sampleNativeWorkspace.openResource(args),{workspaceId,title:'Native shared root',path:directoryPath});
    assert.equal(loads,firstLoads,'reopening the loaded directory uses its existing native listing');
    const refresh=waiting();
    await root.locator('[data-workspace-action="refresh"]').click();
    const refreshed=await observer.original(await refresh);
    assert.equal(refreshed.body.result.kind,'directory');assert.notEqual(refreshed.request_id,receipt.request_id);
    await page.waitForFunction(()=>document.getElementById('sample-native-workspace').getAttribute('aria-busy')==='false');
    assert.equal(loads,firstLoads+1,'native refresh clears the listing cache and reads the actual ISA directory');
    for(const body of [readBody(address,{meta_only:true}),readBody(address+'/child')]) {
      const pending=waiting(body);
      await page.evaluate(({instructionPath,body})=>fetch(instructionPath,{
        method:'POST',headers:{'content-type':'application/json'},body:JSON.stringify(body),
      }).then(r=>r.json()),{instructionPath,body});
      const excluded=await pending;
      assert.equal(observer.hasOriginalResponse(excluded),false);
      assert.equal((await observer.original(excluded)).body_status,'not_recorded');
    }
  }finally{
    await observer.close();page.off('request',started);
    await page.evaluate(()=>{sampleNativeWorkspace.destroy();document.getElementById('sample-native-workspace').remove();});
    await page.unroute(fixturePattern);
  }
};
