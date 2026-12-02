const { staticPath: fixtureStaticPath } = require("../../../support/frontend_fixture_paths.cjs");
const fs=require('node:fs'),path=require('node:path'),http=require('node:http'),assert=require('node:assert/strict');
const {chromium,firefox}=require("../../../../management_portal/features/test_framework/tau_runtime/node_modules/playwright");
const root=path.resolve(__dirname,"../../../.."),out=process.env.DENSITY_EVIDENCE||'/tmp/paper-density-evidence';fs.mkdirSync(out,{recursive:true});
const links=[...fs.readFileSync(path.resolve(__dirname, "../../../../management_portal/features/paper/templates/paper.html"),'utf8').matchAll(/<link[^>]+href="(\/static\/[^"?]+\.css)"/g)].map(x=>x[1]);
const server=http.createServer((req,res)=>{if(req.url==='/'){res.setHeader('content-type','text/html');return res.end('<meta charset="utf-8">'+links.map(x=>`<link rel="stylesheet" href="${x}">`).join('')+'<div class="leftBody" style="width:320px"><h3>Repository</h3><div id="repo" class="folderTree"></div><h3>Personal · Recent reading</h3><div id="personal"></div></div>');}const file=fixtureStaticPath(req.url);if(fs.existsSync(file)){res.setHeader('content-type','text/css');res.end(fs.readFileSync(file));}else{res.statusCode=404;res.end();}});
(async()=>{await new Promise(r=>server.listen(0,'127.0.0.1',r));try{for(const [name,engine]of [['chromium',chromium],['firefox',firefox]]){const browser=await engine.launch({headless:true});try{const page=await browser.newPage({viewport:{width:800,height:640}});await page.goto('http://127.0.0.1:'+server.address().port);await page.addScriptTag({path:path.resolve(__dirname, "../../../../management_portal/features/paper/static/paper_library_view.js")});
await page.evaluate(()=>{const tag=(s,...v)=>s.reduce((a,b,i)=>a+b+(v[i]??''),'');window.PortalI18n={html:tag,t:s=>s};const state={favoriteIds:new Set(),favoritePending:new Set(),selectedId:'p1'};const deps=Object.fromEntries(PortalPaperLibraryView.dependencies.map(k=>[k,()=>{}]));Object.assign(deps,{state,$:id=>document.getElementById(id),esc:value=>String(value).replaceAll('&','&amp;').replaceAll('"','&quot;'),isCollectionMode:()=>false,disclosureIcon:()=>'<span class="folderDisclosureIcon">▾</span>'});const view=PortalPaperLibraryView.createLibraryView(deps);const papers=Array.from({length:5},(_,i)=>({id:'p'+i,title:'LIBERO-PRO: Towards Robust and Fair Evaluation of Vision-Language-Action Models Beyond Memorization',has_pdf:true}));for(const id of ['repo','personal'])view.renderTree({target:document.getElementById(id),papers});});
const data=[];
for (const id of ['repo','personal']) {
  const tree=page.locator('#'+id);
  assert.equal(await tree.locator('[data-paper-tree-toggle]').count(),1);
  assert.equal(await tree.locator('.paperLeaf').count(),5);
  const buttons=tree.locator('.paperLeaf [data-paper-favorite]');
  assert.equal(await buttons.count(),5);
  const samples=await buttons.evaluateAll(elements=>elements.map(button=>{
    const bounds=button.getBoundingClientRect();
    const leaf=button.closest('.paperLeaf');
    const container=leaf.closest('.leftBody').getBoundingClientRect();
    const center=document.elementFromPoint(bounds.x+bounds.width/2,bounds.y+bounds.height/2);
    return {paper:button.dataset.paperFavorite,width:bounds.width,height:bounds.height,
      rowHeight:leaf.getBoundingClientRect().height,border:getComputedStyle(button).borderTopWidth,
      inside:bounds.left>=container.left && bounds.right<=container.right+1,hit:button.contains(center)};
  }));
  assert.deepEqual(samples.map(s=>s.paper),['p0','p1','p2','p3','p4']);
  for(const sample of samples) {
    assert.deepEqual([sample.width,sample.height,sample.rowHeight,sample.border],[24,24,24,'0px'],JSON.stringify(sample));
    assert.ok(sample.inside && sample.hit,JSON.stringify(sample));
  }
  const lines=await tree.locator('.folderLine').evaluateAll(elements=>elements.map(e=>e.getBoundingClientRect().height));
  assert.ok(lines.length===6 && lines.every(h=>h>=22 && h<=24),JSON.stringify(lines));
  data.push({tree:id,samples});
}
assert.equal(await page.locator('#repo').evaluate(e=>getComputedStyle(e).gap),'0px');
await page.screenshot({path:path.join(out,name+'.png')});fs.writeFileSync(path.join(out,name+'.json'),JSON.stringify(data,null,2));console.log(name+': '+JSON.stringify(data.slice(0,5)));}finally{await browser.close();}}}finally{server.close();}})().catch(e=>{console.error(e);server.close();process.exitCode=1;});
