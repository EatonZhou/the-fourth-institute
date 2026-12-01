const { staticPath: fixtureStaticPath } = require("../../support/frontend_fixture_paths.cjs");
const assert = require('node:assert/strict');
const test = require('node:test');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const script = name => fs.readFileSync(fixtureStaticPath(name), 'utf8');
// From `start` to `end`, or to the end of the script.
const extract = (source, start, end) => source.slice(source.indexOf(start), end ? source.indexOf(end, source.indexOf(start)) : undefined);
const deletion = extract(script('knowledge_board_detail.js'), 'function deletableDetail(', 'async function openDetailFile(');
const loading = extract(script('knowledge_board_loading.js'), 'function applyIndexPage(');
function harness(receipt = {deleted:true, kb_id:'information_1234'}) {
  const errors = [], renders = [], graphRefreshes = [];
  const item = {kb_id:'information_1234', type: receipt.skill_id ? 'skill' : 'information'};
  const snapshot = {requestId:1, payload:item};
  const state = {raw:{items:[{kb_id:'information_1234'},{kb_id:'information_5678'}]},
    deletedKnowledgeIds:new Set(), detailFileId:'information_1234', indexPaging:{requestSeq:1,total:2},
    detailSelectedFileId:item.kb_id, exactQuery:{seq:1}, selected:item, knowledgeMap:{open:true}};
  const api = {loadIndex: async () => { throw new Error('HTTP 503'); }};
  const context = vm.createContext({state, URLSearchParams, setTimeout,
    detailDocumentSession:{snapshot:()=>snapshot},
    window:{scrollY:0,requestAnimationFrame:()=>{},PortalUI:{confirmAction:async()=>true},
      PortalUIPrimitives: {randomUUID: require('node:crypto').randomUUID},
      PortalInstructionClient: {execute: async (name, args) => {
        if (name === 'GetKnowledgeIndex') return api.loadIndex(args);
        assert.equal(name, 'DeleteKnowledgeDetail');
        assert.equal(args.kb_id, item.kb_id);
        return receipt;
      }},
      PortalI18n:{t:s=>s,text:(s,...a)=>s.reduce((v,t,i)=>v+t+(a[i]??''),'')}},
    el:{meta:{textContent:'',dataset:{}}}, filter:{type:null},
    byId:id=>state.raw.items.find(x=>x.kb_id===id), syncDetailButtons:()=>{},
    detailResourceGuest:null,closeModal:()=>{state.detailFileId='';}, alertError:e=>errors.push(e),
    loadKnowledgeGraph:options=>graphRefreshes.push(options.refresh),
    renderAll:()=>renders.push(state.raw.items.map(x=>x.kb_id)),
    normalizeFilterStateForIndex:()=>{},buildFilterOptions:()=>{},syncKnowledgeFilterInputs:()=>{},
    knowledgeBoardShell:{syncFilterState:()=>{}},indexRequestParams:()=>'',waitForRefreshedIndex:()=>{}});
  vm.runInContext('let detailDeleting = false, detailRenaming = false;\n'+loading+deletion,context);
  return {context,api,state,errors,renders,graphRefreshes};
}
test('acknowledged deletion removes card before refresh finishes; stale pages cannot resurrect it',async()=>{
  const h=harness(); let finish;
  h.api.loadIndex=()=>new Promise(resolve=>{finish=resolve;});
  const deleting=h.context.deleteDetail();
  await new Promise(setImmediate);
  assert.deepEqual(h.renders.at(-1),['information_5678']);
  assert.equal(h.state.detailFileId,'');
  assert.equal(h.state.exactQuery.seq,2);
  h.context.applyLoadedIndex({items:[{kb_id:'information_1234'}]},1);
  assert.deepEqual(h.renders.at(-1),['information_5678']);
  finish({items:[{kb_id:'information_1234'},{kb_id:'information_5678'}],page:{total:2}});
  await deleting;
  assert.deepEqual(h.renders.at(-1),['information_5678']);
});
test('refresh failure preserves deletion and exposes an index error',async()=>{
  const h=harness();await h.context.deleteDetail();
  assert.deepEqual(h.renders.at(-1),['information_5678']);
  assert.equal(h.state.indexPaging.error,'HTTP 503');
  assert.equal(h.errors.length,1);
  assert.deepEqual(h.graphRefreshes,[true]);
});
test('unconfirmed or mismatched delete receipt cannot remove a card',async()=>{
  for(const receipt of [{deleted:false,kb_id:'information_1234'},{deleted:true,kb_id:'information_9999'},
    {deleted:true,kb_id:'information_1234',resource_id:'information_9999'},{}]){
    const h=harness(receipt);await h.context.deleteDetail();
    assert.equal(h.state.raw.items.length,2);assert.equal(h.state.deletedKnowledgeIds.size,0);
    assert.equal(h.state.detailFileId,'information_1234');assert.equal(h.errors.length,1);
  }
});
test('Skill deletion uses its formal skill_id receipt',async()=>{
  const h=harness({deleted:true,skill_id:'information_1234'});await h.context.deleteDetail();
  assert.deepEqual(h.renders.at(-1),['information_5678']);
});
test('failure from obsolete index request cannot replace newer successful state',async()=>{
  const h=harness();let reject;
  h.api.loadIndex=()=>new Promise((_,r)=>{reject=r;});
  const pending=h.context.loadIndex();h.context.beginIndexLoad();
  h.context.applyLoadedIndex({items:[{kb_id:'information_5678'}]},h.state.indexPaging.requestSeq);
  reject(new Error('stale failure'));await pending;
  assert.equal(h.state.indexPaging.error,'');assert.deepEqual(h.renders.at(-1),['information_5678']);
});
test('first index failure also leaves loading state with visible error',async()=>{
  const h=harness();h.state.raw=null;
  await assert.rejects(h.context.loadIndex(),/503/);
  assert.match(h.context.el.meta.textContent,/503/);
  // The header hides result meta unless it is marked as needing attention.
  assert.equal(h.context.el.meta.dataset.tone,'alert');
});
