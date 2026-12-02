const assert=require('node:assert/strict');
const fs=require('node:fs');const vm=require('node:vm');const path=require('node:path');
let user='alice',catalog=async()=>{throw Error('catalog unavailable')};
const window=Object.assign(new EventTarget(),{PortalI18n:{t:s=>s},PortalUI:{loadCurrentUser:async()=>({ok:true,data:{username:user,principal:{id:user}}})}});
vm.runInNewContext(fs.readFileSync(path.resolve(__dirname,'../../../../management_portal/features/paper/static/paper_chat.js'),'utf8'),{window,CustomEvent});
const state={};const deps=Object.fromEntries(window.PortalPaperChat.dependencies.map(k=>[k,()=>{}]));
Object.assign(deps,{state,paperApi:{request:async(url)=>{assert.equal(url,'/paper/api/research/chats');return catalog();}}});
const chat=window.PortalPaperChat.createChat(deps);const opts=chat.paperChatDescriptor().options;
(async()=>{
 await chat.loadMe();await new Promise(resolve=>setImmediate(resolve));assert.equal(state.principalId,'alice'); // optional catalog cannot abort identity initialization
 await assert.rejects(async()=>opts.resolveBeforeSend({},{}));await assert.rejects(()=>opts.submissionContext({}));
 catalog=async()=>({principal:'bob',slots:[]});await chat.loadMe();await new Promise(resolve=>setImmediate(resolve));
 await assert.rejects(async()=>opts.resolveBeforeSend({},{}));
 // Old account's late result cannot enable a new account or replace selection.
 let finish;catalog=()=>new Promise(resolve=>{finish=resolve});const old=chat.loadMe();
 while(!finish) await new Promise(resolve=>setImmediate(resolve));
 user='bob';catalog=async()=>({principal:'bob',slots:[],selected:null});await chat.loadMe();
 finish({principal:'alice',slots:[{slot_id:'old'}],selected:{slot_id:'old'}});await old;
 assert.equal(state.principalId,'bob');assert.equal(state.researchSlot,null);
 // Successful retry may restore references only from the current principal.
 catalog=async()=>({principal:'bob',slots:[],selected:{slot_id:'current',resident_id:'r'}});await chat.loadMe();await new Promise(resolve=>setImmediate(resolve));
 assert.equal(state.researchSlot.slot_id,'current');
 // Hold the catalog response across a send on an already bound research slot.
 const paper='paper_123456789abc', slot={slot_id:'current',resident_id:'r'};
 const prepareBodies=[];
 let releaseCatalog, rejectCatalog;
 deps.paperApi.request=async(url,options)=>{
   if(url==='/paper/api/research/chats')return catalog();
   assert.equal(url,'/chat-workspace/api/prepare');
   const body=JSON.parse(options.body);prepareBodies.push(body);
   return {resident_id:'r',initial_context:{paper_id:body.context.paper_id}};
 };
 state.selectedId=paper;
 async function refreshDuringSend() {
   catalog=()=>new Promise((resolve,reject)=>{releaseCatalog=resolve;rejectCatalog=reject});
   await chat.loadMe();
 }
 const valid={principal:'bob',slots:[slot],selected:slot};
 await refreshDuringSend();
 const bound=opts.submissionContext({resident_id:'r'});
 const unbound=opts.resolveBeforeSend({workspace_key:'research:current'},{text:'fixture'});
 assert.equal(prepareBodies.length,0);
 releaseCatalog(valid);
 assert.equal((await bound).paper_id,paper);await unbound;
 assert.deepEqual(prepareBodies.map(body=>body.context.paper_id),[paper,paper]);
 await refreshDuringSend();
 const denied=opts.submissionContext({resident_id:'r'});
 rejectCatalog(Error('catalog denied'));
 await assert.rejects(denied,/catalog denied/);
 await refreshDuringSend();
 const switched=opts.submissionContext({resident_id:'r'});
 state.selectedId='paper_abcdef123456';releaseCatalog(valid);
 await assert.rejects(switched,/变化/);
 await refreshDuringSend();
 const removed=opts.submissionContext({resident_id:'r'});
 releaseCatalog({...valid,selected:null,slots:[]});
 await assert.rejects(removed,/变化|不可用/);
 assert.equal(prepareBodies.length,2,'invalidated selections must never prepare a message');
 catalog=async()=>valid;
 await chat.loadMe();await new Promise(resolve=>setImmediate(resolve));
 assert.equal((await opts.submissionContext({resident_id:'r'})).paper_id,state.selectedId);
 // A late successful startup catalog also synchronizes the displayed Chat,
 // not just the selector value. No root is replaced in this owner-level check.
 const opened=[];
 chat.paperChatDescriptor().onShow({panel:{runtime:{workspace:{},surface:()=>({workspace_key:'legacy'}),openSurface:async value=>{opened.push(value.workspace_key)}}}});
 await new Promise(resolve=>setImmediate(resolve));
 assert.equal(opened.at(-1),'research:current');
 // A hanging optional selector also must not gate the real init/library path.
 catalog=()=>new Promise(()=>{});
 const source=fs.readFileSync(path.resolve(__dirname,'../../../../management_portal/features/paper/static/paper.js'),'utf8');
 const begin=source.indexOf('  async function init()'),end=source.indexOf('    updateChatComposerState();',source.indexOf('    const libraryReady = loadLibrary',begin));
 let reads=0,libraryRequests=0;
 window.PortalPaperNavigation={current:{seed:()=>({kind:"paper"})}};
 const init=new Function('initPaperWorkbench','bindEvents','loadMe','readUiState','paperIdentityReady',
  'requestedPaperIdFromUrl','requestedSemanticSearchIdFromUrl','requestedChatWorkspaceIdFromUrl','initSemanticSearch',
  'requestedChatOpenFromUrl','applyPaneCollapse','syncModeTabs','loadCollectorJobs','state','loadLibrary','semanticSearchReady','window','location',
  source.slice(begin,end)+'\n};return init;')(()=>{},()=>{},chat.loadMe,()=>reads++,null,()=>'',()=>'',()=>'',()=>{},()=>false,()=>{},()=>{},async()=>{},
  {semanticSearch:{load:async()=>{}}},()=>{libraryRequests++;return Promise.resolve()},false,window,{search:"",hash:""});
 await init();assert.equal(reads,1);assert.equal(libraryRequests,1);
 catalog=async()=>{throw Error('catalog permission denied')};
 await init();await new Promise(resolve=>setImmediate(resolve));
 assert.equal(reads,2);assert.equal(libraryRequests,2);
 await assert.rejects(async()=>opts.resolveBeforeSend({},{}));
 console.log('PASS catalog failure/principal mismatch do not block identity; sending fails closed; late account result ignored; retry restores current selection; real init calls library on denied or hanging catalog');
})().catch(e=>{console.error(e);process.exitCode=1});
