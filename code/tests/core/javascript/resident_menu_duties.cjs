const { fixturePath } = require('../../support/frontend_fixture_paths.cjs');
const {test}=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs'),path=require('node:path'),{JSDOM}=require('jsdom');
const tick=async()=>{for(let i=0;i<8;i++)await new Promise(r=>setImmediate(r));};

function duty(id,position,description,elements=[]){
 return {id,title:`块 ${id}`,elements,duty:{holder_id:'resident_a',description,category:'common',position,parameters:{}}};
}

function fixture(){
 const dom=new JSDOM('<div id="nodeDutiesRows"></div>',{runScripts:'outside-only'}),w=dom.window;
 const calls=[],changes=[],tabs=[],pages=[];
 let lineage={lineage_id:'lineage_1',nodes:[{id:'resident_a',title:'A'}],
  program:{components:[{id:'event_1',kind:'event_source',title:'目标完成一轮'},{id:'event_2',kind:'event_source',title:'定时检查'},{id:'effect_1',kind:'effect',title:'检查记录'},{id:'effect_other',kind:'effect',title:'其他职责的 Effect'}],wires:[{id:'wire_1',kind:'route',source:'event_1',target:'resident_a',config:{invoke_profiles:{agent:{arguments:{prompt:{concat:[{value:'检查目标'},{from:'event.payload.prompt'}],separator:'\n\n'}}}}}},{id:'wire_2',kind:'route',source:'event_2',target:'effect_1'},{id:'wire_3',kind:'route',source:'effect_1',target:'resident_a'}]},
  function_blocks:[duty('fbi_b',1,'第二条'),duty('fbi_a',0,'第一条',[{id:'event_1',kind:'component'},{id:'event_2',kind:'component'},{id:'effect_1',kind:'component'},{id:'wire_1',kind:'wire'},{id:'wire_2',kind:'wire'},{id:'wire_3',kind:'wire'}]),
   {id:'fbi_c',title:'别人',elements:[],duty:{holder_id:'resident_b',description:'别人的',category:'custom',position:0,parameters:{}}}]};
 const tag=(parts,...values)=>parts.reduce((s,p,i)=>s+p+(values[i]??''),'');
 w.PortalI18n={t:String,html:tag,text:tag};
 w.PortalUI={confirm:async()=>true};
 w.PortalNav={openPage:async url=>{pages.push(url);}};
 w.PortalInstructionClient={execute:async(name,args)=>{
  calls.push([name,args]);
  if(name==='GetLineage')return {lineage:JSON.parse(JSON.stringify(lineage))};
  if(name==='GetResidentSettings')return {quota_switch:{auto_switch_on_quota:true}};
  if(name==='MoveDuties'){args.function_block_ids.forEach((id,i)=>{lineage.function_blocks.find(b=>b.id===id).duty.position=i;});return {function_block_ids:args.function_block_ids};}
  if(name==='DeleteFunctionBlock'){lineage={...lineage,function_blocks:lineage.function_blocks.filter(b=>b.id!==args.function_block_id)};return {};}
  if(name==='GetPromptInjectionPreview')return {parts:[
   {id:'core_rules',label:'Portal 核心规则',timing:'session_start_and_after_compaction',content:'<portal-materialized-skill path="core_skills/tfi-agent-rule/portal-resident.md">规则正文</portal-materialized-skill>\n代码目录（${code_root}）: /dev/code'},
   {id:'resident_md',label:'resident.md',timing:'session_start_and_after_compaction',content:'Resident 正文'},
   {id:'turn_skills',label:'消息要求的 Skill',timing:'every_turn',content:'<portal-materialized-skill path="skills:create-skill/SKILL.md">Skill 正文</portal-materialized-skill>'},
   {id:'runtime_identity',label:'运行身份',timing:'every_turn',content:'resident_id: resident_a'},
   {id:'duty_memory',label:'职责清单与说明',timing:'session_start_and_after_compaction',content:'# 你的职责\n1. 第一条'},
   {id:'duty_memory_turn',label:'职责约束（每轮）',timing:'every_turn',content:'职责约束：\n- x'}]};
  throw Error(name);
 }};
 w.eval(fs.readFileSync(path.resolve(__dirname,'../../../management_portal/static/portal_resident_menu_duties.js'),'utf8'));
 const state={lineage:{lineage_id:'lineage_1'},nodeMenuContext:{residentId:'resident_a'}};
 const esc=value=>String(value??'').replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;').replaceAll('"','&quot;');
 const part=w.PortalResidentMenuDuties.createDuties({$id:id=>w.document.getElementById(id),esc,menuState:state,
  changed:async detail=>{changes.push(detail);},switchNodeSettingsTab:async tab=>{tabs.push(tab);if(tab==='duties')await part.loadNodeDuties();},toast(){}});
 const root=w.document.getElementById('nodeDutiesRows');
 const items=()=>[...root.querySelectorAll('[data-duty-id]')].map(item=>item.dataset.dutyId);
 const click=async el=>{el.dispatchEvent(new w.MouseEvent('click',{bubbles:true}));await tick();};
 return {w,dom,calls,changes,tabs,pages,root,items,click,part,state,load:()=>part.loadNodeDuties()};
}

test('lists only the Resident\'s duties in order, with what each one connects',async()=>{
 const f=fixture();await f.load();
 assert.deepEqual(f.items(),['fbi_a','fbi_b']);
 assert.match(f.root.textContent,/第一条/);assert.doesNotMatch(f.root.textContent,/别人的/);
 const first=f.root.querySelector('[data-duty-id="fbi_a"]');
 assert.equal(first.querySelector('.residentMenuDutyIndex').textContent,'1.');
 assert.equal(first.querySelector('.residentMenuDutyStructure').textContent,'2 个事件 · 1 个 Effect · 3 条连线');
 assert.equal(f.root.querySelector('[data-duty-id="fbi_b"] .residentMenuDutyStructure').textContent,'没有结构元素');
 assert.match(first.textContent,/目标完成一轮/);assert.match(first.textContent,/目标完成一轮 → A/);
 assert.equal(first.querySelector('[data-duty-move="-1"]').disabled,true);
 const system=f.root.querySelector('.residentMenuSystemDuties');
 assert.equal(system.open,false,'system duties start folded');
 assert.match(system.textContent,/额度不足时自动切换账号/);assert.match(system.textContent,/已开启/);
 await f.click(system.querySelector('[data-duty-open-settings]'));assert.deepEqual(f.tabs,['display']);
 f.dom.window.close();
});

test('moving and removing a duty go through MoveDuties and DeleteFunctionBlock',async()=>{
 const f=fixture();await f.load();
 const plain=value=>JSON.parse(JSON.stringify(value));
 await f.click(f.root.querySelector('[data-duty-id="fbi_a"] [data-duty-move="1"]'));
 assert.deepEqual(plain(f.calls.find(c=>c[0]==='MoveDuties')[1]),{lineage_id:'lineage_1',holder_id:'resident_a',function_block_ids:['fbi_b','fbi_a']});
 assert.deepEqual(f.items(),['fbi_b','fbi_a']);
 await f.click(f.root.querySelector('[data-duty-id="fbi_a"] [data-duty-remove]'));
 assert.deepEqual(plain(f.calls.find(c=>c[0]==='DeleteFunctionBlock')[1]),{lineage_id:'lineage_1',function_block_id:'fbi_a'});
 assert.deepEqual(f.items(),['fbi_b']);
 assert.deepEqual(f.changes.map(c=>c.type),['duties','duties']);
 f.dom.window.close();
});

test('expanded duties show read-only prompts and levels with no editing or creation controls',async()=>{
 const f=fixture();await f.load();
 const execute=f.w.PortalInstructionClient.execute;
 f.w.PortalInstructionClient.execute=async(name,args)=>{
  const result=await execute(name,args);
  if(name==='GetLineage')result.lineage.function_blocks.find(b=>b.id==='fbi_b').duty.memory={level:'session',prompt:'先读记录\n<script>正文</script>'};
  return result;
 };
 await f.load();
 await f.part.focusNodeDuty('fbi_b');
 const first=f.root.querySelector('[data-duty-id="fbi_b"]');
 assert.equal(first.querySelector('details').open,true);
 assert.match(first.textContent,/提示词 · 会话开始和压缩后/);
 assert.equal(first.querySelector('pre').textContent,'先读记录\n<script>正文</script>');
 assert.equal(first.querySelector('script'),null);
 assert.equal(first.querySelector('.residentMenuDutyStructure').textContent,'仅含提示词');
 assert.match(f.root.querySelector('[data-duty-id="fbi_a"]').textContent,/这条职责没有提示词/);
 assert.equal(f.root.querySelector('form, input, textarea, select, [contenteditable], [data-duty-edit-open], .residentMenuDutyAdd'),null);
 assert.equal(f.calls.some(([name])=>['CreateDuty','UpdateDuty'].includes(name)),false);
 f.dom.window.close();
});

test('open details uses the HATG transition with the exact lineage, block and objects tab',async()=>{
 const f=fixture();await f.load();
 await f.click(f.root.querySelector('[data-duty-id="fbi_a"] [data-duty-open-details]'));
 const url=new URL(f.pages[0],'https://portal.example');
 assert.equal(url.pathname,'/lineage');
 assert.deepEqual(Object.fromEntries(url.searchParams),{lineage:'lineage_1',view:'hatg',duty:'fbi_a'});
 assert.deepEqual(f.changes,[]);
 assert.equal(f.calls.some(([name])=>!['GetLineage','GetResidentSettings'].includes(name)),false);
 f.dom.window.close();
});

test('the Memory tab lists what enters the context by level and opens duties',async()=>{
 const f=fixture();
 f.dom.window.document.body.insertAdjacentHTML('beforeend','<div id="nodeMemoryRows"></div>');
 f.w.eval(fs.readFileSync(path.resolve(__dirname,'../../../management_portal/static/portal_resident_menu_memory.js'),'utf8'));
 f.w.__PORTAL_SITE__={paths:{skills:fixturePath('skills')}};
 f.w.PortalResidentService={file:async args=>({source:'resident',resident_id:args.residentId,directory_id:args.directoryId,
  rel_path:args.path,path:`${args.directoryId}/${args.path}`,address:`${args.directoryId}/file/${args.path}`,kind:'markdown',
  content:'Resident source',allows:{UpdateWorkspaceFile:true}})};
 f.w.PortalFileLinks={load:async path=>({source:'workspace_link',path,kind:'markdown',content:'Platform rules source'})};
 const focused=[],tabs=[];
 const memory=f.w.PortalResidentMenuMemory.createMemory({$id:id=>f.w.document.getElementById(id),esc:String,menuState:f.state,
  focusNodeDuty:async id=>{focused.push(id);},switchNodeSettingsTab:async tab=>{tabs.push(tab);}});
 const lineage=JSON.parse(JSON.stringify((await f.w.PortalInstructionClient.execute('GetLineage',{})).lineage));
 f.calls.length=0;
 const block=lineage.function_blocks.find(b=>b.id==='fbi_a');block.duty.memory={level:'trigger',prompt:'先读记录'};
 lineage.function_blocks.find(b=>b.id==='fbi_b').duty.memory={level:'on_demand',prompt:'长流程'};
 const execute=f.w.PortalInstructionClient.execute;
 f.w.PortalInstructionClient.execute=async(name,args)=>name==='GetLineage'?{lineage}:execute(name,args);
 await memory.loadNodeMemory();
 const level=name=>f.w.document.querySelector(`[data-memory-level="${name}"]`);
 assert.match(level('trigger').textContent,/目标完成一轮 触发/);assert.match(level('trigger').textContent,/先读记录/);
 assert.match(level('trigger').textContent,/职责“第一条”/);
 assert.match(level('trigger').textContent,/检查目标\n\n（触发事件带来的内容）/);
 assert.match(level('turn').textContent,/运行身份/);assert.doesNotMatch(level('turn').textContent,/职责约束/);
 assert.match(level('turn').textContent,/消息要求的 Skill/);
 assert.match(level('session').textContent,/Portal 核心规则/);assert.match(level('session').textContent,/职责清单（平台生成/);
 assert.match(level('on_demand').textContent,/长流程/);
 assert.match(level('on_demand').textContent,/编辑/);
 assert.equal(f.w.document.getElementById('nodeMemoryRows').querySelector('form, input, textarea, select, [contenteditable]'),null);
 const opened=[];f.w.addEventListener('portal:open-agent-preview-document',event=>opened.push(event.detail));
 const coreRuleButton=[...level('session').querySelectorAll('[data-memory-preview]')].find(button=>button.closest('.residentMenuMemoryItem').textContent.includes('Portal 核心规则'));
 await f.click(coreRuleButton);
 assert.equal(opened[0].sourceType,'workspace_link');assert.equal(opened[0].path,'/dev/code/core_skills/tfi-agent-rule/portal-resident.md');
 const coreRulesDocument=await opened[0].load();
 assert.equal(coreRulesDocument.sourceNotice,'保存写入 Dev 工作区，随下一次发布生效');
 const residentButton=[...level('session').querySelectorAll('[data-memory-preview]')].find(button=>button.closest('.residentMenuMemoryItem').textContent.includes('resident.md'));
 await f.click(residentButton);
 assert.equal(opened[1].sourceType,'resident');assert.equal(opened[1].path,'resident_a/resident.md');
 assert.equal((await opened[1].load()).allows.UpdateWorkspaceFile,true);
 const skillButton=[...level('turn').querySelectorAll('[data-memory-preview]')].find(button=>button.closest('.residentMenuMemoryItem').textContent.includes('消息要求的 Skill'));
 await f.click(skillButton);
 assert.equal(opened[2].sourceType,'workspace_link');assert.equal(opened[2].path,fixturePath('skills/create-skill/SKILL.md'));
 await f.click(level('on_demand').querySelector('[data-memory-preview]'));
 assert.equal(opened[3].sourceType,'lineage-duty-memory');
 const document=await opened[3].load();assert.equal(document.function_block_id,'fbi_b');assert.equal(document.revision,lineage.revision);
 const generatedButton=[...level('session').querySelectorAll('[data-memory-source-tab]')].find(button=>button.closest('.residentMenuMemoryItem').textContent.includes('职责清单'));
 assert.match(generatedButton.textContent,/查看来源/);await f.click(generatedButton);assert.deepEqual(tabs,['duties']);
 assert.deepEqual(f.calls.map(c=>c[0]),['GetPromptInjectionPreview']);
 f.dom.window.close();
});
