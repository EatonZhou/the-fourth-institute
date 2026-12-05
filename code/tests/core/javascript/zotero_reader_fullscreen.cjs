const engine=require("../../../management_portal/features/test_framework/tau_runtime/node_modules/playwright")[process.argv[3]];
const assert=require('node:assert/strict');
(async()=>{const browser=await engine.launch({headless:true});try{
const [url,,cookie,one,two]=process.argv.slice(2);const context=await browser.newContext();
await context.addCookies([{name:cookie,value:one,url}]);const page=await context.newPage();page.on('pageerror',e=>console.error('PAGE',e.message));page.on('response',r=>{if(r.status()>=400)console.error('HTTP',r.status(),r.url());});
const open=async()=>{await page.goto(url);await page.waitForFunction(()=>window.ready);await page.evaluate(()=>openDocument());await page.waitForFunction(()=>signals.length===1);assert(await page.evaluate(()=>!!signals[0].fingerprint));return page.frames()[1];};
let outer=await open();
// The annotation editor can autosave as soon as it changes. Register the
// failure route before creating the draft, so no successful write can race it.
let rejectedSaves=0;
await page.route('**/api/tools/execute',route=>{
  if(route.request().postDataJSON().operation!=='CommitPaperAnnotations')return route.continue();
  rejectedSaves++;
  return route.fulfill({status:503,contentType:'application/json',body:'{"error":"injected unavailable"}'});
});
await outer.locator('button.note').click();await outer.frameLocator('iframe').first().locator('.page').first().click({position:{x:160,y:160}});await outer.locator('[contenteditable=true]').last().fill('formal fullscreen');
assert.equal(await page.evaluate(()=>host.close()),false);
assert(rejectedSaves>0,'the actual annotation POST was rejected');
assert(await page.locator('dialog').count());assert(!await page.evaluate(()=>window.readerClosed===true));
assert.equal(await outer.locator('[contenteditable=true]').last().innerText(),'formal fullscreen');
await page.unroute('**/api/tools/execute');await page.evaluate(()=>host.close());assert.equal(await page.locator('dialog').count(),0);
outer=await open();await outer.getByText('formal fullscreen',{exact:true}).waitFor();
const csrf=await context.request.post(url+'/api/tools/execute',{headers:{Origin:'https://foreign.invalid','X-Reader-Principal':'reader_one'},data:{tool:'builtin:paper',operation:'OpenPaperReader',arguments:{expected_principal:'reader_one',paper_id:'paper_0123456789ab'}}});assert.equal(csrf.status(),403);
await context.addCookies([{name:cookie,value:two,url}]);
await outer.locator('button.note').click();await outer.frameLocator('iframe').first().locator('.page').first().click({position:{x:240,y:220}});await outer.locator('[contenteditable=true]').last().fill('must stay pending');await page.evaluate(()=>host.close());assert(await page.locator('dialog').count());
console.log('PASS formal fullscreen ready/save/reopen/failure barrier/cookie switch');
}finally{await browser.close();}})().catch(e=>{console.error(e);process.exitCode=1;});
