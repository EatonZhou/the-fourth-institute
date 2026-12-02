import PortalTemplateStore from "/static/template_store.mjs";
import { LineageTemplateWorkshopDraft } from "/static/lineage_template_workshop_draft.js";

export function promptCard({canvas, templates, execute, onSaved, onClose}) {
  const t = text => window.PortalI18n.t(text);
  const esc = text => window.PortalUIPrimitives.escapeHtml(String(text ?? ''));
  const overlay = document.createElement('div');
  overlay.className = 'portalDetailOverlay workshopPromptOverlay';
  overlay.hidden = true;
  canvas.appendChild(overlay);
  let runtime, base, storeItem, revision = 0;
  const dirty = () => runtime && JSON.stringify(runtime.readDraft()) !== base;
  const own = () => !storeItem && !runtime.draft.builtin_key &&
    (!runtime.draft.template_id || runtime.draft.created_by === window.PortalIdentity.username());
  const dialog = window.PortalUI.createDialogController({modal:overlay, dirty, escapeClose:true, beforeClose:()=>!runtime?.view.working,
    onClose() {runtime?.view.close(); runtime=null; dialog.destroy(); overlay.remove(); onClose();}});
  const edit = templates.secondaryEditor({
    draftCodec:LineageTemplateWorkshopDraft,
    create(source) {
      overlay.innerHTML = `<form class="portalDetailSurface workshopPromptCard" role="dialog" aria-modal="true" aria-label="${esc(t('交办'))}">
        <header class="portalDetailHeader"><span class="templateKindBadge">${esc(t('交办'))}</span><input required data-meta="title" aria-label="${esc(t('标题'))}" value="${esc(source.title)}">
        <button type="button" class="portalButton is-compact" data-card-info>${esc(t('模板信息'))}</button>
        <button type="button" class="portalDetailClose" data-card-close data-portal-icon="close" aria-label="${esc(t('关闭'))}"></button></header>
        <main class="portalDetailBody"></main><p data-error role="alert"></p><footer class="portalDetailFooter"></footer></form>`;
      const form = overlay.querySelector('form');
      const view = {root:form, form, content:form.querySelector('main'), footer:form.querySelector('footer'),
        cleanups:[], draftCodec:LineageTemplateWorkshopDraft, workshop:true,
        error(error){form.querySelector('[data-error]').textContent = error?.message || error || '';},
        async busy(work) {
          if (view.working) return;
          view.working = true;
          try {return await work();} catch(error){view.error(error);} finally {view.working=false;}
        },
        async save(payload, copy) {
          if (!copy && !own()) throw new Error(t('请用 Save As 保存为自己的模板'));
          const existing = !copy && source.template_id;
          const args = existing ? {template_id:source.template_id, template:payload} : {template:payload};
          await execute(existing ? 'GetTemplateUpdatePreview' : 'GetTemplateCreatePreview', args);
          const saved = (await execute(existing ? 'UpdateTemplate' : 'CreateTemplate', args,
            existing ? {expectedVersion:source.version} : {})).template;
          storeItem=null; edit(saved); onSaved?.(saved); await templates.load();
        },
        deleted(){dialog.close({force:true});},
        close(){view.cleanups.splice(0).forEach(cleanup=>cleanup());form.remove();},
      };
      form.querySelector('[data-card-close]').onclick = () => {if (!view.working) dialog.close();};
      form.querySelector('[data-card-info]').onclick = () => view.openInfo();
      return view;
    },
    ready(value) {
      runtime=value; revision++;
      base=JSON.stringify(runtime.readDraft());
      const {view} = runtime;
      view.footer.querySelector('[data-workshop-save]').disabled = !own();
      for(const action of ['delete','restore']) {
        const button=view.footer.querySelector(`[data-action="${action}"]`);
        if(button && !own()) button.hidden=true;
      }
      if(storeItem || own() && runtime.draft.template_id) {
        const button=document.createElement('button');
        button.className='portalButton'; button.type='button';
        button.textContent=t(storeItem?'安装':'发布到商店');
        button.onclick=()=>view.busy(async()=>{
          if(dirty()) throw new Error(t('请先 Save 保存当前模板'));
          const result = storeItem ? await PortalTemplateStore.installItem(storeItem,{request:execute})
            : await PortalTemplateStore.publish(runtime.draft,{request:execute});
          if(result){storeItem=null;edit(result);onSaved?.(result);await templates.load();}
        });
        view.footer.append(button);
      }
    },
  });
  async function canClose() {
    if(runtime?.view.working) return false;
    return !dirty() || await window.PortalUI.confirm({title:t('放弃未保存的修改？'), message:t('交办卡片有未保存的修改。'), confirmLabel:t('放弃修改')});
  }
  return {
    dirty, canClose, close:()=>dialog.close({force:true}), current:()=>runtime?.draft, revision:()=>revision,
    info:()=>runtime?.view.openInfo(), save:()=>runtime?.view.busy(()=>runtime.view.save(runtime.readDraft(),false)),
    open(source,item){storeItem=item;edit(source);dialog.open();},
    async accept(value){
      const payload=LineageTemplateWorkshopDraft.payload({...runtime.draft,...value});
      if(payload.kind!=='prompt') throw new Error(t('交办卡片只接受交办草稿'));
      const previous=runtime;
      await execute('GetTemplateCreatePreview',{template:payload});
      if(previous!==runtime || !await canClose() || previous!==runtime) return false;
      runtime.restore({content:payload});
      return true;
    },
  };
}
