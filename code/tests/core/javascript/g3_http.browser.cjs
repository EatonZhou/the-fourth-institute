'use strict';
const fs=require('node:fs'),path=require('node:path'),assert=require('node:assert/strict');
const {chromium}=require('../../../management_portal/features/test_framework/tau_runtime/node_modules/playwright');
const input=JSON.parse(fs.readFileSync(0,'utf8'));
(async()=>{
 const browser=await chromium.launch({headless:true});const results=[];
 try {
  const context=await browser.newContext();const page=await context.newPage();
  for(const name of ['sync','asgi']) {
   const base=input[name];await context.clearCookies();
   let r=await context.request.get(base+'/api/g3/check');assert.equal(r.status(),401);
   await context.addCookies([{name:input.cookie,value:'fixture',url:base,httpOnly:true,sameSite:'Lax'}]);
   await page.goto(base+'/g3');
   const normal=await page.evaluate(async()=>{
    const a=await fetch('/api/g3/check');const b=await fetch('/api/g3/check',{method:'POST'});
    return {get:a.status,actor:(await a.json()).actor,post:b.status,padding:(await b.json()).padding.length,gzip:a.headers.get('content-encoding')};
   });
   assert.deepEqual(normal,{get:200,actor:'reader',post:200,padding:4096,gzip:'gzip'});
   r=await context.request.post(base+'/api/g3/check',{headers:{Origin:'https://foreign.invalid'}});assert.equal(r.status(),403);
   r=await context.request.head(base+'/api/g3/check');assert.equal(r.status(),200);assert.equal((await r.body()).length,0);
   // A valid ambient session takes precedence over a supplied bearer.
   r=await context.request.post(base+'/api/g3/check',{headers:{Origin:'https://foreign.invalid',Authorization:'Bearer fixture-resident'}});assert.equal(r.status(),403);
   await context.clearCookies();
   r=await context.request.post(base+'/api/g3/check',{headers:{Origin:'https://foreign.invalid',Authorization:'Bearer fixture-resident'}});assert.equal(r.status(),200);assert.equal((await r.json()).actor,'resident_aaaaaaaaaaaa');
   results.push({entry:name,...normal,foreign:403,head:200,bearerActor:'resident_aaaaaaaaaaaa'});
  }
  await context.addCookies([{name:input.cookie,value:'fixture',url:input.asgi,httpOnly:true,sameSite:'Lax'}]);await page.goto(input.asgi+'/g3');
  const direct=await page.evaluate(async()=>{const r=await fetch('/api/tool-settings');return {status:r.status,...await r.json()};});
  assert.deepEqual(direct,{status:200,actor:'reader',entry:'web'});
  const forbidden=await context.request.post(input.asgi+'/api/tool-settings',{headers:{Origin:'https://foreign.invalid'},data:{}});assert.equal(forbidden.status(),403);
  const progressive=await page.evaluate(async()=>{
   const response=await fetch('/api/g3/stream');const reader=response.body.getReader();
   const first=await Promise.race([reader.read(),new Promise((_,reject)=>setTimeout(()=>reject(Error('first chunk waited for completion')),2000))]);
   await fetch('/release');let tail='';for(;;){const part=await reader.read();if(part.done)break;tail+=new TextDecoder().decode(part.value);}
   return {first:new TextDecoder().decode(first.value),tail};
  });assert.deepEqual(progressive,{first:'first\n',tail:'last\n'});
  await context.clearCookies();const revoked=await context.request.get(input.asgi+'/api/tool-settings');assert.equal(revoked.status(),401);
  fs.mkdirSync(input.evidence,{recursive:true});
  await page.evaluate(value=>{document.querySelector('main').textContent=JSON.stringify(value,null,2);document.querySelector('main').style.whiteSpace='pre-wrap';},{results,direct,progressive});
  await page.screenshot({path:path.join(input.evidence,'browser.png')});
  fs.writeFileSync(path.join(input.evidence,'browser.json'),JSON.stringify({results,direct,progressive,sessionRemoved:401},null,2));
  console.log('PASS real HTTP/Chromium: sync and ASGI identity, origin, gzip/HEAD, direct API, progressive first chunk');
 }finally{await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});
