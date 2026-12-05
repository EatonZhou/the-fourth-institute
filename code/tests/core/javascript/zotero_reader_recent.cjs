const { [process.argv[3]]:engine}=require("../../../management_portal/features/test_framework/tau_runtime/node_modules/playwright");const assert=require('node:assert/strict');
(async()=>{const b=await engine.launch({headless:true});try{const [url,,name,value]=process.argv.slice(2),ctx=await b.newContext();await ctx.addCookies([{name,value,url}]);const p=await ctx.newPage();p.on('pageerror',e=>console.error(e.stack));await p.goto(url+'/integration');await p.waitForFunction(()=>ready);
await p.evaluate(()=>openPaper('paper_0123456789ab'));await p.waitForFunction(()=>posts===1);
assert.equal(await p.evaluate(()=>renders.length),0,'Paper must never start the public PDF preview');
await p.evaluate(()=>{window.originalFrame=document.querySelector('iframe');window.originalWindow=originalFrame.contentWindow;});
for(let i=0;i<3;i++){
 await p.locator('#paperFullscreenBtn').click();await p.waitForTimeout(40);
 await p.locator('.paperLayoutExit').click();await p.waitForTimeout(40);
 assert(await p.evaluate(()=>originalFrame===document.querySelector('iframe')&&originalWindow===originalFrame.contentWindow));
 assert.equal(await p.evaluate(()=>posts),1);
}
await p.evaluate(()=>openPaper('paper_0123456789ab'));await p.waitForTimeout(100);
assert(await p.evaluate(()=>originalFrame===document.querySelector('iframe')));assert.equal(await p.evaluate(()=>posts),1);
await p.locator('#paperFullscreenBtn').click();
const outer=p.frames()[1];
// Arm the failure before editing; the reader can autosave before navigation.
let rejectedSaves=0;
await p.route('**/api/tools/execute',route=>{
 if(route.request().postDataJSON().operation!=='CommitPaperAnnotations')return route.continue();
 rejectedSaves++;
 return route.fulfill({status:503,contentType:'application/json',body:'{"error":"save unavailable"}'});
});
await outer.locator('button.note').click();
await outer.frameLocator('iframe').first().locator('.page').first().click({position:{x:160,y:160}});
await outer.locator('[contenteditable=true]').last().fill('navigation barrier');
assert.equal(await p.evaluate(()=>detailOwner.loadDetail('paper_abcdef012345')),null);
assert(rejectedSaves>0,'navigation waited for a real rejected save');
assert.equal(await outer.locator('[contenteditable=true]').last().innerText(),'navigation barrier');
assert.equal(await p.evaluate(()=>posts),1,'blocked navigation does not open another recent paper');
assert.equal(await p.evaluate(()=>state.selectedId),'paper_0123456789ab');
assert(await p.evaluate(()=>originalFrame===document.querySelector('iframe')));
await p.unroute('**/api/tools/execute');
const second=await p.evaluate(()=>detailOwner.loadDetail('paper_abcdef012345'));
assert.equal(second.paper.title,'Second');
await p.waitForFunction(()=>posts===2);
assert(await p.evaluate(()=>!originalFrame.isConnected&&originalFrame!==document.querySelector('iframe')));
assert.equal(await p.evaluate(()=>reader.cancelPdfRendering()),true);assert.equal(await p.locator('iframe').count(),0);
await p.evaluate(()=>openPaper('paper_0123456789ab'));await p.waitForFunction(()=>posts===3);
console.log('PASS Paper embedded Zotero/fullscreen same iframe, no preview, recent once, same-paper render, release/reopen');
}finally{await b.close();}})().catch(e=>{console.error(e);process.exitCode=1;});
