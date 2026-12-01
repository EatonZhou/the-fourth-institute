import { LineageTemplatesShelf } from "/static/lineage_templates_shelf.js";

/** The workshop information card operates on the same draft as the graph. */
export function bindTemplateInformation({view, draft, editorState, readDraft, schedulePreview, request, esc, t, toast}) {
  const card = view.content.querySelector('.workshopInfoOverlay');
  const dialog = window.PortalUI.createDialogController({modal:card, escapeClose:true, backdropClose:true});
  const composition = card.querySelector('[data-composition]');
  const labels = {roles:'角色', organizations:'组织', duties:'职责', errands:'交办'};
  const button = (action,label,disabled=false) => `<button type="button" class="portalButton is-compact" data-duty-action="${action}" ${disabled?'disabled':''}>${esc(t(label))}</button>`;
  const projection = () => editorState.recipePresentation?.() || draft.editor?.graph?.body?.presentation || {};
  const holder = owner => owner==='@organization' ? projection().organization : projection().residents?.[owner];
  const own = owner => draft.kind==='role' || owner==='@organization';
  const roleKey = owner => holder(owner)?.role_key;
  function rows(owner) {
    const meta=holder(owner);
    const duties=meta?.duties || [];
    const order=own(owner)?draft.body.duties?.map(d=>d.key):draft.body.role_duty_orders?.[roleKey(owner)]?.keys;
    return order ? order.map(key=>duties.find(d=>d.key===key)).filter(Boolean) : duties;
  }
  function list(owner) {
    const duties=rows(owner);
    return '<ol>'+duties.map((d,i)=>`<li data-owner="${esc(owner)}" data-duty="${esc(d.key)}"><strong>${esc(d.short_title || d.title)}</strong> · ${esc(d.trigger || t('事件'))}
      <p>${esc(d.title)}</p>${button('open','打开图')}${button('pin','固定到工具箱')}${button('up','上移',i===0)}${button('down','下移',i===duties.length-1)}${button('remove','撤下')}</li>`).join('')+'</ol>';
  }
  const names = values => values.filter(Boolean).map(esc).join('、');
  function render(){
    const graph=projection(), body=draft.body;
    card.querySelector('[data-info-heading]').textContent=draft.title;
    const origin=body.source_duty;
    const group=LineageTemplatesShelf.groupFor(draft);
    card.querySelector('[data-info-source]').textContent=[t(labels[group]),origin?`${origin.template_id} › ${origin.duty_key}`:t(draft.builtin_key?'内置模板':draft.installed_from_store_id?'商店安装':'个人模板'),draft.version?'v'+draft.version:t('草稿')].join(' · ');
    if(draft.kind==='role'){
      composition.innerHTML=list(body.role_key+'_resident');
    }else if(draft.kind==='familize'){
      const residentSlots = draft.editor?.graph?.body?.roles || [];
      const bindings = Object.entries(graph.bindings || {}).map(([id,b]) => residentSlots.find(role=>role.key===id)?.title || b.title || b.key);
      const roles=Object.entries(graph.residents || {}).filter(([,r])=>r.source?.template_id);
      composition.innerHTML=roles.map(([owner,r])=>`<details><summary>${esc(r.title)}</summary>${list(owner)}</details>`).join('')
        + `<h4>${esc(t('组织职责'))}</h4>${list('@organization')}<h4>${esc(t('共享接口'))}</h4>${names(bindings)}`;
    }else if(draft.kind==='structure'){
      const nodes=body.components||[], actions=nodes.filter(n=>n.kind==='effect'), events=nodes.filter(n=>n.kind==='event_source');
      const interfaces=(body.organization?.bindings || body.roles || []).map(b=>b.title || b.key);
      const members = group === 'organizations' ? `<dt>${esc(t('成员'))}</dt><dd>${names(body.roles.map(r=>r.title || r.key))}</dd>` : '';
      composition.innerHTML=`<dl>${members}<dt>触发</dt><dd>${names(events.map(n=>n.title || n.key)) || esc(t('收到交接或手动施加'))}</dd><dt>行动</dt><dd>${names(actions.map(n=>n.title || n.key)) || esc(body.duty?.description || draft.description)}</dd><dt>结果</dt><dd>${esc(draft.description || body.duty?.description || draft.title)}</dd><dt>外部接口</dt><dd>${names(interfaces) || esc(t('无'))}</dd></dl>`;
    }else{
      composition.textContent=body.message || draft.description;
    }
    const params=(draft.application_parameters || draft.parameters || []).map(p=>draft.parameters?.find(row=>row.name===p.name) || p);
    card.querySelector('[data-info-parameters]').textContent=params.map(p=>(p.description || p.name)+' · '+t(({integer:'整数',number:'数值',boolean:'开关',text:'文字',enum:'选项',duration:'时长'})[p.type]||p.type)).join('；')||t('无需填写');
    const descriptions={role:'给所选成员安装角色记忆和列出的职责。',familize:'将所选成员组成 Family，配置门面、Router 和 Steward，并安装列出的职责。',prompt:'向所选成员发送填写后的消息。'};
    const description=descriptions[draft.kind] || body.duty?.description || draft.description || draft.title;
    const readable = text=>String(text).replace(/\{\{([^{}]+)\}\}/g,(_,name)=>{
      const p=params.find(row=>'param.'+row.name===name.trim());return String(p?.default ?? p?.description ?? t('所选对象'));
    });
    const outcome = draft.kind === 'prompt' ? t(descriptions.prompt) + ' ' + readable(body.message || '') : readable(description);
    card.querySelector('[data-info-result]').textContent=[outcome, ...params.filter(p=>p.default!==undefined && draft.kind!=='prompt').map(p=>readable((p.description||p.name)+' '+p.default))].filter(Boolean).join(' ');
  }
  async function pin(owner,key) {
    readDraft();
    const source = own(owner) ? draft : (await request('GetTemplate',{template_id:draft.body.role_templates[roleKey(owner)]})).template;
    const entry=source.body.duties.find(d=>d.key===key);
    if(!entry)throw new Error(t('职责已撤下'));
    if(!source.template_id)throw new Error(t('请先保存持有该职责的模板'));
    const body={...structuredClone(entry.body),source_duty:{template_id:source.template_id,duty_key:key,version:source.version}};
    const template={kind:'structure',category:'structure',title:entry.title,description:body.duty.description,
      parameters:entry.parameters,targets:['resident'],body};
    const saved=(await request('CreateTemplate',{template})).template;
    window.dispatchEvent(new CustomEvent('portal:templates-changed',{detail:{template:saved}}));
    toast(t('已保存为独立职责'),'success');
  }
  editorState.pinDuty=(owner,key)=>view.busy(()=>pin(owner,key));
  composition.addEventListener('click',event=>{
    const control=event.target.closest('[data-duty-action]');if(!control)return;
    const {owner,duty:key}=control.closest('[data-duty]').dataset;
    const action=control.dataset.dutyAction;
    if(action==='open'){dialog.close();editorState.openDuty(owner,key);return;}
    if(action==='pin'){void editorState.pinDuty(owner,key);return;}
    readDraft();
    const keys=rows(owner).map(d=>d.key), i=keys.indexOf(key);
    if(i<0)return;
    keys.splice(i,1);
    if(action!=='remove')keys.splice(i+(action==='up'?-1:1),0,key);
    if(own(owner)){
      draft.body.duties=keys.map(k=>draft.body.duties.find(entry=>entry.key===k));
    }else{
      (draft.body.role_duty_orders ||= {})[roleKey(owner)]={keys,version:holder(owner).source.version};
    }
    schedulePreview();render();
  });
  view.openInfo=()=>{readDraft();render();dialog.open();};
  card.querySelector('[data-close-template-info]').onclick=()=>dialog.close();
  view.cleanups.push(()=>dialog.destroy());
}
