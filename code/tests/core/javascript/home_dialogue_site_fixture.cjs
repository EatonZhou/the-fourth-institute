'use strict';
// A private origin with disposable resources. Each browser context receives its
// own session. Authorization and optimistic writes are checked at the server.
const assert = require('node:assert/strict');
const crypto = require('node:crypto');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const http = require('node:http');
const {isStaticPath, staticPath} = require('../../support/frontend_fixture_paths.cjs');
const groups = require('../../../management_portal/script_groups.json');
const {chatWorkspaceScripts} = require('./chat_workspace_modules.cjs');
const {portalWorkbenchScripts} = require('./portal_workbench_scripts.cjs');
const chromium = require('../../../management_portal/features/test_framework/tau_runtime/node_modules/playwright').chromium;
const id = type => type + '_' + crypto.randomBytes(6).toString('hex');
const digest = data => crypto.createHash('sha256').update(data).digest('hex');
const files = ['portal_state.js','portal_page_state.js','portal_text.js','portal_translations.js','portal_i18n.js',
  'portal_ui_primitives.js','portal_ui.js','portal_overlay.js','portal_theme.js','portal_resource_routes.js','portal_resource_chips.js',
  'portal_api.js','portal_instruction_client.js','portal_command_registry.js','portal_workbench_context.js',...portalWorkbenchScripts(),
  'portal_resident_service.js','resident_protocol.js','markdown.js',...chatWorkspaceScripts(),
  'portal_document_statistics.js','portal_preview_contract.js','portal_preview_runtime.js','portal_pdf_preview.js','portal_preview_renderers.js',
  ...groups['portal-workspace-surface'].map(src=>src.replace('/static/','')), 'portal_agent_preview_source.js',
  'portal_display_protocol.js','home_dialogue_state.js','portal_file_preview.js','home_dialogue.js'];
const template = fs.readFileSync(path.join(__dirname,'../../../management_portal/web/templates/index.html'),'utf8');
const styles = [...new Set([...template.matchAll(/href="\/static\/([^"?]+\.css)"/g)].map(m=>m[1]).concat(['home_dialogue.css','home_report.css']))];
const pageHtml = '<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
  + styles.map(file=>'<link rel="stylesheet" href="/static/'+file+'">').join('')
  + '<style>body{margin:0}#root{height:calc(100dvh - 16px);margin:8px}</style>'
  + '<script>window.__PORTAL_FRONTEND__={modules:{report:"/static/home_report.js"}}</script>'
  + [...new Set(files)].map(file=>'<script src="/static/'+file+'"></script>').join('')
  + '<body><main id="root" data-portal-workbench-panel="dialogue-display"></main></body></html>';
async function startSite(out) {
  fs.mkdirSync(out,{recursive:true});
  const assetNames=new Set();
  const sessions = new Map(), reports = new Map(), origins = new Map(), reads = [], writes = [];
  const resident = id('resident'), workspace = id('workspace'), design = id('decision');
  const address = workspace+'/file/draft.md', title = '对话驱动的 Portal 主页与长标题文件预览';
  const temp = fs.mkdtempSync(path.join(os.tmpdir(),'home-dialogue-'));
  const disk = path.join(temp,'draft.md'); fs.writeFileSync(disk,'# 初稿\n');
  const owner = {kind:'resident',id:resident}, reader = {kind:'resident',id:id('resident')};
  const user={kind:'user',id:id('home-test')}, otherUser={kind:'user',id:id('home-test')};
  const principals=[owner,reader,user,otherUser];
  const site = {owner,reader,user,otherUser,address,design,title,reports,origins,reads,writes,denied:false};
  function register(label,quality='medium') {
    const key=id('report'), versions=new Map(); reports.set(key,versions);
    const record={report_id:key,title:label,revision:1,latest_revision:1,quality,version:'fixture-1',
      reference:{view:'report',title:label,target:{kind:'report',id:key,revision:1}},target:{kind:'project',id:'fixture-project'},
      goal:'研究来源回读',checked_at:'2026-12-03T00:00:00Z',rows:[{id:'work',title:'研究进展',body:'已核对来源',sources:[]}],counts:{},sources:[],warnings:[],
      reasoning:{available:true,mode:'dependency',nodes:[{id:'seed',title:'来源',x:.5,y:.5}],edges:[],seed:'seed',before:{reached:[]},after:{reached:['seed'],trace:[]},unconnected:[],rule:'fixture',limit:'fixture'}};
    versions.set(1,record); return record;
  }
  const server = http.createServer(async(req,res)=>{
    const u = new URL(req.url,'http://localhost'), pathname=u.pathname;
    const send=(code,type,data)=>{res.writeHead(code,{'Content-Type':type,'Cache-Control':'no-store'});res.end(data);};
    const json=(data,code=200)=>send(code,'application/json',JSON.stringify(data));
    const fail=(message,code)=>json({status:'failed',error:{message}},code);
    const done=result=>json({schema:'tfi.hatg-instruction-result.v2',status:'committed',instruction_id:id('instruction'),result});
    try {
      if(pathname==='/')return send(200,'text/html',pageHtml);
      if(pathname==='/away')return send(200,'text/html','<!doctype html><title>Away</title>');
      if(pathname==='/static/portal_resource_routes.js')return send(200,'text/javascript','window.PortalResourceRoutes={schema:"tfi.resource-portal-routes.v1",routes:[],text_resource_types:["decision"],identity_parameters:[]};');
      if(pathname.startsWith('/static/')) {
        const asset=staticPath('.'+pathname);
        if(!isStaticPath(asset)||!fs.statSync(asset,{throwIfNoEntry:false})?.isFile())return fail('asset missing',404);
        assetNames.add(path.relative(path.resolve(__dirname,'../../..'),asset));
        return send(200,asset.endsWith('.css')?'text/css':'text/javascript',fs.readFileSync(asset));
      }
      const cookie=(req.headers.cookie||'').split('; ').find(c=>c.startsWith('home_fixture='));
      const principal=sessions.get(cookie?.slice('home_fixture='.length));
      if(!principal)return fail('fixture session required',401);
      if(pathname==='/api/me')return json({principal,username:principal.id,assistant_id:principal===user?owner.id:principal===otherUser?reader.id:null});
      if(pathname==='/api/resources/content'){
        const ref=u.searchParams.get('address');
        if(ref===address||ref===design)return send(200,'text/markdown',ref===address?fs.readFileSync(disk):'# '+title+'\n\n对话预览。');
        return fail('unknown file',404);
      }
      const mediaMatch=pathname.match(/^\/media\/(report_[a-f0-9]{12})\/(\d+)\/(video.mp4|captions.vtt|poster.png)$/);
      if(mediaMatch && reports.get(mediaMatch[1])?.get(Number(mediaMatch[2]))?.media && !site.denied){
        if(mediaMatch[3]==='video.mp4')return send(200,'video/webm',site.video);
        if(mediaMatch[3]==='captions.vtt')return send(200,'text/vtt','WEBVTT\n');
        return send(204,'image/png','');
      }
      if(req.method!=='POST'||!['/api/instructions/execute','/api/tools/execute'].includes(pathname))return fail('unknown fixture route',404);
      let raw='';for await(const chunk of req)raw+=chunk;
      const call=JSON.parse(raw), name=call.instruction||call.operation, a=call.arguments;
      reads.push({name,address:a.address,id:a.report_id,revision:a.revision,expected_revision:a.expected_revision,origin_key:a.origin_key,principal:principal.id});
      if(name==='GetResidentSettings')return done({reporting:{initiative:'off',quality:'medium'},reporting_revision:'fixture'});
      if(name==='ListResidentInputHistory')return done({entries:[]});
      if(name==='GetResourceReference' && [design,address].includes(a.address))return done({title:a.address===design?title:'draft.md',resource_id:a.address.split('/')[0],resource_type:a.address===design?'decision':'workspace',filename:'draft.md',content_kind:'markdown',media_type:'text/markdown',capabilities:{edit:principal.id===owner.id,save:principal.id===owner.id}});
      if(name==='ResolveResource'&&a.address===address)return done({target:{target_kind:'file',exists:true,address,file_reference:{workspace_id:workspace,relative_path:'draft.md'}}});
      if(name==='CheckInstructionPermission')return done({allowed:principal.id===owner.id&&a.principal_id===owner.id&&a.instruction==='UpdateWorkspaceFile'&&a.arguments?.address===address&&typeof a.arguments.content==='string'});
      if(name==='UpdateWorkspaceFile'){
        if(principal.id!==owner.id || a.address!==address)return fail('scope denied',403);
        if(typeof a.content!=='string'||call.expected_version?.[address]!==digest(fs.readFileSync(disk)))return fail('version conflict',409);
        fs.writeFileSync(disk,a.content);writes.push({address,principal:principal.id,version:digest(a.content)});return done({version:digest(a.content)});
      }
      if(name==='ResolveResource' && a.address.startsWith('report_')) {
        const [key,,revision]=a.address.split('/'), record=reports.get(key)?.get(Number(revision||1));
        if(site.denied)return fail('fixture permission revoked',403);
        return record?done({target:{detail:record}}):fail('report missing',404);
      }
      if(call.tool==='builtin:home_report'){
        if(site.denied)return fail('fixture permission revoked',403);
        if(name==='GetReportByOrigin'){
          const saved=origins.get(a.origin_key);return saved?done({report:saved}):fail('尚未登记汇报',404);
        }
        const versions=reports.get(a.report_id),record=versions?.get(a.revision||a.expected_revision);
        if(!record)return fail('report missing',404);
        if(name==='ValidateReportSources')return done({validation:{readable:true}});
        if(name==='GetReportMedia')return done({media:record.media||null});
        if(![owner,user].includes(principal)||!call.idempotency_key)return fail('mutation denied',403);
        if(name==='StartReportMedia'){
          record.media={status:'ready',job_id:id('job'),base_url:'/media/'+record.report_id+'/'+record.revision,chapters:[],transcript:'讲稿',duration:8,generation_seconds:0,version:record.version};
          return done({media:record.media});
        }
        if(name==='RefreshReportRevision'){
          if(a.expected_revision!==versions.size)return fail('version conflict',409);
          const revision=versions.size+1;
          const next={...record,title:record.title+' v'+revision,revision,latest_revision:revision,version:'fixture-'+revision,media:null,
            reference:{...record.reference,target:{...record.reference.target,revision}}};
          for(const previous of versions.values())previous.latest_revision=revision;
          versions.set(revision,next);return done(next);
        }
      }
      return fail('unsupported: '+name,404);
    }catch(e){return fail(e.message,500);}
  });
  await new Promise(resolve=>server.listen(0,'127.0.0.1',resolve));
  const origin='http://127.0.0.1:'+server.address().port;
  let browser;
  try{browser=await chromium.launch({headless:true,ignoreDefaultArgs:['--disable-back-forward-cache']});}
  catch(e){server.close();fs.rmSync(temp,{recursive:true});throw e;}
  async function newPage(principal=owner,width=1440){
    assert.ok(principals.includes(principal));
    const context=await browser.newContext({locale:'zh-CN',viewport:{width,height:900}});
    const token=crypto.randomUUID();sessions.set(token,principal);
    await context.addCookies([{name:'home_fixture',value:token,url:origin,httpOnly:true,sameSite:'Strict'}]);
    const page=await context.newPage();page.setDefaultTimeout(7000);
    return page;
  }
  async function switchIdentity(page,principal) {
    assert.ok(principals.includes(principal));
    const token=crypto.randomUUID();sessions.set(token,principal);
    await page.context().clearCookies();
    await page.context().addCookies([{name:'home_fixture',value:token,url:origin,httpOnly:true,sameSite:'Strict'}]);
  }
  const screenshot=(page,name)=>page.screenshot({path:path.join(out,name+'.png')});
  function result(value){
    fs.writeFileSync(path.join(out,'result.json'),JSON.stringify(value,null,2));
    console.log(JSON.stringify(value));
  }
  async function close(){
    try{await browser.close();}
    finally{
      await new Promise(r=>server.close(r));fs.rmSync(temp,{recursive:true});
      fs.writeFileSync(path.join(out,'assets.json'),JSON.stringify([...assetNames].sort(),null,2));
    }
  }
  return Object.assign(site,{register,newPage,switchIdentity,origin,screenshot,result,close});
}
async function mount(page,origin,{chat=false}={}){
  if(!page.fixtureMounted){
    await page.addInitScript(useChat=>document.addEventListener('DOMContentLoaded',async()=>{
    if(!document.querySelector('#root'))return;
    const identity=await (await fetch('/api/me')).json();
    PortalI18n.apply('original');
    window.PortalIdentity={load:async()=>identity,peek:()=>identity,username:()=>identity.username};
    window.PortalNav={personalAssistantTarget:async()=>identity.assistant_id?{resident_id:identity.assistant_id,title:'测试个人门面'}:null};
    if(useChat){
      const original=PortalChatWorkspace.panelPackage.create;
      window.PortalChatWorkspace={...PortalChatWorkspace,panelPackage:{...PortalChatWorkspace.panelPackage,create(options){
        window.chatOptions=options;window.panel=original({...options,autoLoad:false}); return panel;}}};
    }
    window.host=PortalHomeDialogue.connect({root:document.querySelector('#root'),context:{currentUserReady:
      useChat?Promise.resolve(identity):Promise.reject(new Error('Resident 仅预览，不借用个人门面'))}});
    }),chat);
    page.fixtureMounted=true;
  }
  await page.goto(origin);await page.waitForFunction(()=>!!window.host);
}
async function openReport(page,record){
  await page.evaluate(target=>PortalPreview.request({...PortalDisplayProtocol.previewRequest({view:'report',target}),mode:'new-tab'}),record.reference.target);
  await page.getByRole('heading',{name:record.title,exact:true}).waitFor();
}
async function openTab(page,index){
  if(!await page.locator('.homeDialoguePreview').isVisible())await page.locator('.homeDialogueTabs').getByRole('button',{name:'展示',exact:true}).click();
  await page.locator('[data-portal-document-tab]').nth(index).click();
}
async function makeVideo(page,duration){
  return Buffer.from(await page.evaluate(async ms=>{
    const c=document.createElement('canvas'),stream=c.captureStream(12),rec=new MediaRecorder(stream,{mimeType:'video/webm'}),chunks=[];
    rec.ondataavailable=e=>chunks.push(e.data);const stopped=new Promise(r=>rec.onstop=r);rec.start();
    const timer=setInterval(()=>{const ctx=c.getContext('2d');ctx.fillStyle='#246';ctx.fillRect(0,0,160,90);ctx.fillText(String(performance.now()),2,12);},80);
    await new Promise(r=>setTimeout(r,ms));rec.stop();await stopped;clearInterval(timer);
    stream.getTracks().forEach(t=>t.stop());return Array.from(new Uint8Array(await new Blob(chunks).arrayBuffer()));
  },duration));
}
module.exports={startSite,mount,openReport,openTab,makeVideo};
