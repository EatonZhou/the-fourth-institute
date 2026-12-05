import test from 'node:test';
import assert from 'node:assert/strict';
import { normalizeChecklist, restoreChecklist, requestFor, requestState } from '../src/packaging/model.js';
import {workspaceOptions} from '../src/packaging/workspace.js';

test('test scope and its pending Workbench selection survive saving',()=>{
 const value=normalizeChecklist({version:'v1',source:'Dev',destination:'/out',attachments:{tests:['测试用例']},pending_test_view:true,attachment_descriptions:{tests:'  测试范围  '}});
 assert.deepEqual(value.attachments.tests,['测试用例']);
 assert.equal(value.pending_test_view,true);
 assert.equal(value.attachment_descriptions.tests,'  测试范围  ');
 assert.deepEqual(normalizeChecklist(value),value);
});





test('theme selection distinguishes unset, explicit empty and selected IDs, retaining original request text separately',()=>{
 const draft={version:'themes',source:'Release',destination:'/out'};
 assert.equal(normalizeChecklist(draft).themes,null);
 for(const themes of [null,[],['auto','moonwalker'],['future-theme']]){
   const value=normalizeChecklist({...draft,themes});assert.deepEqual(value.themes,themes);
   assert.deepEqual(normalizeChecklist(value),value);
   const request=requestFor('workbench_test',value);
   assert.deepEqual(JSON.parse(request.text.split('发布清单：\n')[1]).themes,themes);
   assert.match(request.text,/当前用户.*外观/);assert.match(request.text,/样式.*素材.*切换/);
 }
});

test('request retries retain identity and include the full reviewed selection', () => {
  const draft = { version: 'v1', source: '/release/source', destination: '/out', categories: { base: ['Home'] }, projects:[{id:'AI员工'}], lineages: [{ id: 'lineage_8794980b1bb7', project_id:'AI员工', history: true }] };
  const checklist = normalizeChecklist(draft);
  const first = requestFor('workbench_75b51c00005e', checklist, {runId:'run_first'});
  assert.deepEqual(requestFor('workbench_75b51c00005e', JSON.parse(JSON.stringify(checklist)), {runId:'run_first'}), first);
  assert.match(first.text, /TFI portal/);
  assert.match(first.text, /lineage_8794980b1bb7/);
  assert.match(first.text, /无源 Git 历史/);
  assert.match(first.text, /"history": true/);
  assert.match(first.text, /"project_id": "AI员工"/);
  assert.equal(checklist.feature_states.projects?.included??false,false);
  assert.deepEqual(checklist.resource_types,[]);
  assert.match(first.text,/未选中时仍须保留 Project 后端资源、相关服务及项目归属能力/);
  assert.match(first.text,/不受 Projects 页面是否选中影响/);
  assert.equal(requestState({state:'completed'}), '团队已回复，请核对结果');
  assert.equal(requestState({accepted:true}), '已提交');
  assert.throws(() => normalizeChecklist({...draft, version:''}), /版本名称/);
});

test('project deselection excludes its lineages, without selecting any other content', () => {
  const value = {version:'v1',source:'/src',destination:'/out',projects:[{id:'A'}],lineages:[
    {id:'lineage_111111111111',project_id:'A',history:true},
    {id:'lineage_222222222222',project_id:'B',history:true},
  ]};
  const result=normalizeChecklist(value);
  assert.deepEqual(result.projects,[{id:'A'}]);
  assert.deepEqual(result.lineages,[{...value.lineages[0],workspace:workspaceOptions()}]);
  assert.deepEqual(normalizeChecklist({...value,projects:[]}).lineages,[]);
});

test('legacy drafts recover only verified ownership; unavailable selections stay visible for review', async () => {
  const old={lineages:[{id:'lineage_111111111111',history:true},{id:'lineage_222222222222',history:false}]};
  const resolve=async id=>{if(id.endsWith('222222222222'))throw Error('unavailable');return {resource:{resource_id:id,resource_type:'lineage',attributes:{project_ids:['A']}}};};
  const project=async id=>({project:{resource_id:id,resource_type:'project'}});
  const result=await restoreChecklist(old,resolve,project);
  assert.deepEqual(result.projects,[{id:'A'}]);
  assert.equal(result.lineages[0].project_id,'A');assert.equal(result.lineages[0].history,true);
  assert.deepEqual(result.unresolved_lineages,old.lineages.slice(1).map(v=>({...v,workspace:workspaceOptions()})));
  assert.deepEqual(old.lineages[0],{id:'lineage_111111111111',history:true});
  assert.throws(()=>normalizeChecklist({...result,version:'v1',source:'/src',destination:'/out'}),/归属/);
  const cancelled=await restoreChecklist({...result,manual_projects:[],manual_lineages:[],projects:[],unresolved_lineages:[]},resolve,project);
  assert.deepEqual(cancelled.projects,[]);assert.deepEqual(cancelled.lineages,[]);
  const moved=await restoreChecklist({...result,manual_projects:['B'],projects:[{id:'B'}],lineages:[{id:'lineage_111111111111',project_id:'B',history:true}],unresolved_lineages:[]},resolve,project);
  assert.deepEqual(moved.projects,[{id:'B'}]);assert.deepEqual(moved.lineages,[]);
  assert.deepEqual(moved.unresolved_lineages,[{id:'lineage_111111111111',history:true,workspace:workspaceOptions()}]);
});
