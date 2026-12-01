import { default as PortalTemplateStore } from "/static/template_store.mjs";
import { PortalHatgPanelBindings } from "/static/hatg_panel_bindings.js";
import { LineageTemplateGraph } from "/static/lineage_template_graph.js";

export const LineageTemplatesShelf = (() => {
  const GROUPS = Object.freeze([
    {key: 'duties', label: '职责', kinds: ['structure']},
    {key: 'roles', label: '角色', kinds: ['role']},
    {key: 'organizations', label: '组织', kinds: ['familize']},
    {key: 'errands', label: '交办', kinds: ['prompt', 'explore', 'script']},
  ]);
  const groupFor = item => {
    const kind=typeof item==='string'?item:item.kind;
    if(kind==='structure' && typeof item==='object' && item.body?.roles?.some(r=>['new','fork'].includes(r.from)))return 'organizations';
    return GROUPS.find(group => group.kinds.includes(kind))?.key || 'errands';
  };
  const storeGroupFor = item => ({duties:'duty',roles:'role',organizations:'organization',errands:'task'})[groupFor(item)];
  const RECIPE_KINDS = new Set(['familize','role']);
  const familyDuty = item => item.kind==='structure' && item.body?.organization;
  const familyBuiltin = item => !!(item.builtin_key && familyDuty(item));
  const ERRAND_SKETCHES = Object.freeze({
    plan: '<rect class="templateThumbnailNode" x="24" y="22" width="52" height="42" rx="3"/><path class="templateThumbnailWire" d="m32 35 3 3 5-7m-8 20 3 3 5-7m7-11h20m-20 15h16"/>',
    prompt: '<path class="templateThumbnailNode" d="M24 22h52v30H49L34 64V52H24z"/><path class="templateThumbnailWire" d="M34 33h32m-32 9h22"/>',
    explore: '<circle class="templateThumbnailNode" cx="44" cy="36" r="17"/><path class="templateThumbnailWire" d="m56 48 18 18m-30-37v14m-7-7h14"/>',
    script: '<rect class="templateThumbnailNode" x="23" y="22" width="54" height="40" rx="3"/><path class="templateThumbnailWire" d="m42 33-9 9 9 9m16-18 9 9-9 9m-4-21-8 24"/>',
  });
  const DEPENDENCIES = Object.freeze([
    'MIME', 'apply', 'canvas', 'config', 'esc', 'getContext', 'openEditor', 'request',
    'resolveTarget', 'shelf', 't', 'targetLabels', 'templatesState', 'toast', 'promptText',
  ]);
  const OPTIONAL = Object.freeze(['canvas', 'getContext', 'request', 'resolveTarget', 'shelf', 'toast']);
  function thumbnail(item, body) {
    if(item.kind==='structure'){
      if(body?.presentation && familyDuty(item)){
        const {holder,task}=item.body.organization;
        const resident=Object.values(body.presentation.residents || {}).find(row=>row.role_key===holder);
        const duty=resident?.duties?.find(row=>row.key===task);
        if(duty?.incoming?.length){
          const graph=LineageTemplateGraph;
          return graph.thumbnail(body,graph.dutyScope(resident.key,duty));
        }
      }
      return LineageTemplateGraph.thumbnail(item.body || {});
    }
    if(RECIPE_KINDS.has(item.kind)){
      const projection=body || item.editor?.graph?.body;
      if(projection)return LineageTemplateGraph.thumbnail(projection);
    }
    return `<svg class="templateThumbnail" viewBox="0 0 100 84" aria-hidden="true">${ERRAND_SKETCHES[item.kind==='explore' && item.body?.seed_type==='plan'?'plan':item.kind] || ''}</svg>`;
  }
  // One catalog per browser surface: every shelf observes the same revision,
  // identity transition and mutation refresh, while retaining its own actions.
  const subscribers = new Set();
  const projections = new Map();
  let dragSession=null;
  let catalog = {templates:[], kinds:[]}, pending = null, epoch = 0, catalogAbort = null;
  const catalogUser = () => window.PortalIdentity?.username() || '';
  const bodyOf = item => item.kind==='structure' ? item.body : projections.get(item.template_id)?.body;
  function thumbnailSource(item) {
    if(RECIPE_KINDS.has(item.kind))return item;
    if(!familyDuty(item) || item.body.components?.length || item.body.wires?.length)return null;
    return catalog.templates.find(role=>role.builtin_key && role.kind==='role' && role.body.role_key===item.body.organization.holder);
  }
  function readProjection(item,request) {
    const id=item.template_id;
    if(projections.has(id))return projections.get(id).promise;
    const entry={body:null};
    entry.promise=request('GetTemplate',{template_id:id}).then(result=>{
      entry.body=result.template.editor?.graph?.body || null;
      return entry.body;
    }).catch(error=>{
      if(projections.get(id)===entry)projections.delete(id);
      throw error;
    });
    projections.set(id,entry);
    return entry.promise;
  }
  function publishCatalog() { subscribers.forEach(subscriber => subscriber.receive(catalog)); }
  function refreshCatalog() {
    if (pending) return pending;
    const reader = subscribers.values().next().value;
    if (!reader) return Promise.resolve();
    const owner = epoch, user = catalogUser();
    const task = reader.request('ListTemplates', {}).then(result => {
      if (epoch !== owner || catalogUser() !== user) return;
      const items=result.templates || [];
      const revisions=new Map(catalog.templates.map(item=>[item.template_id,item.version]));
      if(items.length!==revisions.size || items.some(item=>!revisions.has(item.template_id)||revisions.get(item.template_id)!==item.version)){
        projections.clear();
      }
      catalog = {templates:items, kinds:result.kinds || []}; publishCatalog();
    }).finally(() => { if (pending === task) pending = null; });
    pending = task; return task;
  }
  function subscribeCatalog(subscriber) {
    subscribers.add(subscriber); subscriber.receive(catalog);
    if (!catalogAbort) {
      catalogAbort = new AbortController();
      const refresh = () => { void refreshCatalog().catch(error => subscribers.forEach(item => item.report(error))); };
      window.addEventListener('focus',refresh,{signal:catalogAbort.signal});
      window.addEventListener('portal:templates-changed',() => { epoch++; pending = null; projections.clear(); refresh(); },{signal:catalogAbort.signal});
      window.addEventListener('portal:identity-changed',() => {
        epoch++; pending = null; projections.clear(); catalog = {templates:[],kinds:[]}; publishCatalog(); refresh();
      },{signal:catalogAbort.signal});
    }
    return () => {
      subscribers.delete(subscriber);
      if (!subscribers.size) { catalogAbort.abort(); catalogAbort = null; epoch++; pending = null; projections.clear(); catalog = {templates:[],kinds:[]}; }
    };
  }
  function createShelf(dependencies) {
    const missing = DEPENDENCIES.filter(name => !OPTIONAL.includes(name) && dependencies?.[name] === undefined);
    if (missing.length) throw new Error(`LineageTemplatesShelf is missing: ${missing.join(', ')}`);
    const {MIME, apply, canvas, config, esc, getContext, openEditor, request, resolveTarget,
      shelf, t, targetLabels, templatesState, toast, promptText} = dependencies;
    let dragged = '', picked = null, pickupTimer = null;
    let preview=null, previewId='', pendingPreviewId='', lastPointer=null, projectionEpoch=0;
    const collapsed = new Set();
    let dutyHover=[];
    const username = () => window.PortalIdentity?.username() || '';
    const abort = new AbortController();
    const onCanvas = target => canvas?.contains(target) && (!config.isComposition || !!target?.closest('.templateGraphCanvas'));
    const listen = (node, event, handler, capture = false) => node?.addEventListener(event, handler, {signal: abort.signal, capture});
    const report = error => toast(window.PortalI18n.message(error.message || error), 'error');
    const find = id => templatesState.templates.find(item => item.template_id === id) || config.toolboxItems?.find(item => item.template_id === id) || null;
    const dropHint = document.createElement('div');
    dropHint.className = 'templateDropHint'; dropHint.hidden = true; dropHint.setAttribute('role', 'status');
    const ghost = document.createElement('div');
    ghost.className = 'templateCarryPreview'; ghost.hidden = true; ghost.setAttribute('aria-hidden', 'true');
    document.body.append(dropHint, ghost);
    function bindRoleDuties(item,tile,body) {
      const holder=Object.values(body.presentation?.residents || {}).find(resident=>resident.duties?.length);
      if(!holder || !tile?.isConnected || !PortalHatgPanelBindings)return;
      const panel=document.createElement('aside');
      panel.className='templateDutySummary';panel.hidden=true;
      panel.style.cssText='position:fixed;z-index:10040;padding:12px;overflow:auto;border:1px solid var(--border);border-radius:10px;background:var(--lg-surface-popover,var(--panel));color:var(--text);box-shadow:0 8px 24px #0003';
      panel.innerHTML=`<strong>${esc(item.title)}</strong><ol>${holder.duties.map(duty=>
        `<li><button class="portalButton is-quiet is-compact" type="button" data-shelf-duty="${esc(duty.key)}">${esc(duty.title)}</button></li>`).join('')}</ol>`;
      document.body.append(panel);
      tile.removeAttribute('data-portal-tooltip');
      const close=()=>{panel.hidden=true;};
      const open=()=>{
        panel.hidden=false;
        const rect = tile.getBoundingClientRect();
        const bounds = shelf.getBoundingClientRect();
        const width = Math.min(350, innerWidth - 16);
        const right = innerWidth - bounds.right - 14;
        const left = bounds.left - 14;
        panel.style.boxSizing = 'border-box';
        panel.style.width = width + 'px';
        panel.style.maxHeight = (innerHeight - 16) + 'px';
        if (Math.max(right, left) >= width) {
          panel.style.left = (right >= width ? bounds.right + 6 : bounds.left - width - 6) + 'px';
          panel.style.top = Math.max(8, Math.min(rect.top, innerHeight - panel.offsetHeight - 8)) + 'px';
        } else {
          const below = innerHeight - rect.bottom - 14;
          const above = rect.top - 14;
          panel.style.maxHeight = Math.max(0, below, above) + 'px';
          panel.style.left = Math.max(8, Math.min(rect.left, innerWidth - width - 8)) + 'px';
          panel.style.top = (below >= above ? rect.bottom + 6 : rect.top - panel.offsetHeight - 6) + 'px';
        }
      };
      panel.addEventListener('click',event=>{
        const key=event.target.closest('[data-shelf-duty]')?.dataset.shelfDuty;
        if(!key)return;
        close();cancelPlacement();
        void Promise.resolve((config.onTemplateDuty || openEditor)(item.template_id,key)).catch(report);
      });
      const hover=PortalHatgPanelBindings.bindHoverPanel({trigger:tile,panel,open,close,isOpen:()=>!panel.hidden});
      if(tile.matches(':hover'))open();
      dutyHover.push(()=>{hover.destroy();panel.remove();});
    }
    function render() {
      if (templatesState.disposed) return;
      dutyHover.forEach(destroy=>destroy());dutyHover=[];
      if (templatesState.application && templatesState.application.lineageId !== getContext().lineage_id) templatesState.application.close();
      if (picked && (picked.lineageId !== getContext().lineage_id || picked.user !== username())) cancelPlacement();
      if(dragSession?.owner===shelf && !dragSession.valid()) {
        cancelPlacement();window.dispatchEvent(new Event('portal:template-drag-ended'));
      }
      const user = username();
      const visible = visibleTemplates(templatesState.templates, user);
      shelf.classList.toggle('templateShelfIcons', !!config.iconOnly);
      shelf.innerHTML = GROUPS.map(group => {
        const rows = visible.filter(item => (item.toolbox_group || groupFor(item)) === group.key);
        if(group.key==='duties')rows.sort((a,b)=>Number(familyBuiltin(b))-Number(familyBuiltin(a)));
        const cards = rows.map(item => `<div class="templateTileWrap"><button type="button" class="templateTile" draggable="true"
          data-template-id="${esc(item.template_id)}" aria-label="${esc(t(item.title))}"
          data-portal-tooltip-placement="right"
          aria-current="${item.template_id === config.selectedTemplate?.()}"
          data-portal-tooltip="${esc(familyDuty(item)?t(item.title):[t(item.title),t(item.description)].filter(Boolean).join(' — '))}">
          ${thumbnail(item,bodyOf(thumbnailSource(item) || item))}<span class="templateTileTitle">${esc(t(item.title))}</span></button>${item.store_status?.has_update ? `<button type="button" class="templateUpdateBadge portalButton is-compact" data-store-update="${esc(item.template_id)}" aria-label="${esc(t('有更新'))}">${esc(config.iconOnly ? '↑' : t('有更新'))}</button>` : ''}</div>`).join('');
        return `<section class="templateToolboxGroup" data-toolbox-group="${group.key}"><h4>${config.collapsible ? `<button type="button" class="portalButton is-quiet is-compact" data-toolbox-collapse="${group.key}" aria-expanded="${!collapsed.has(group.key)}"><span data-portal-icon="chevron-${collapsed.has(group.key) ? 'right' : 'down'}" aria-hidden="true"></span>${esc(t(group.label))}</button>` : esc(t(group.label))}</h4>${
          rows.length ? `<div class="templateToolboxCards" ${collapsed.has(group.key) ? 'hidden' : ''}>${cards}</div>`
            : config.iconOnly ? '' : `<p class="templateEmpty">${esc(t(group.key === 'roles' ? '还没有角色模板' : '暂无模板'))}</p>`}</section>`;
      }).join('');
      for(const item of visible){
        const source=thumbnailSource(item);
        if(!source)continue;
        const tile=shelf.querySelector(`[data-template-id="${CSS.escape(item.template_id)}"]`);
        const placeholder=tile?.querySelector('.templateThumbnail');
        const existing=bodyOf(source);
        if(existing){if(item.kind==='role')bindRoleDuties(item,tile,existing);continue;}
        const owner=epoch;
        // Replace only the picture: card focus, selection and drag targets stay put.
        void readProjection(source,request).then(body=>{
          if(body && owner===epoch && placeholder?.isConnected){
            placeholder.outerHTML=thumbnail(item,body);
            if(item.kind==='role')bindRoleDuties(item,tile,body);
          }
        }).catch(()=>{}); // The title and the card action are still available.
      }
    }
    function load() {
      return refreshCatalog();
    }
    function unsupported(item) {
      return `${t(item.title)} · ${t('请拖到支持的目标')}：${item.targets.map(kind => targetLabels()[kind]).join(' / ')}`;
    }
    let dropTarget = null;
    function highlightDropTarget(next) {
      if (dropTarget === next) return;
      dropTarget?.classList.remove('templateDropTarget');
      next?.classList.add('templateDropTarget');
      dropTarget = next;
    }

    function clearDrop() {
      dropHint.hidden = true;
      canvas?.classList.remove('templateDropAllowed', 'templateDropForbidden');
      highlightDropTarget(null);
    }
    function clearPreview() {preview?.destroy();preview=null;previewId='';pendingPreviewId='';lastPointer=null;}
    function cancelPlacement() {
      if(dragSession?.owner===shelf)dragSession.cancelled=true;
      clearTimeout(pickupTimer); pickupTimer = null; picked = null; dragged='';
      projectionEpoch++;clearPreview();
      ghost.hidden = true; canvas?.classList.remove('templatePicking'); clearDrop();
    }
    // Saved recipes open in the workshop; palette entries are local draft elements.
    function openInWorkshop(id) {
      cancelPlacement();
      if (find(id)?.toolbox_group) return Promise.resolve();
      return openEditor(id);
    }
    function showTarget(event, item) {
      lastPointer={clientX:event.clientX,clientY:event.clientY,target:event.target};
      const body=bodyOf(item);
      if(!body && RECIPE_KINDS.has(item.kind) && pendingPreviewId!==item.template_id) {
        pendingPreviewId=item.template_id;
        const epoch=projectionEpoch,user=username(),lineageId=getContext().lineage_id;
        void readProjection(item,request).then(graph=>{
          if(epoch!==projectionEpoch||user!==username()||lineageId!==getContext().lineage_id||pendingPreviewId!==item.template_id)return;
          if(graph && lastPointer)showTarget(lastPointer,item);
        }).catch(error=>{if(epoch===projectionEpoch)report(error);});
      }
      const view=config.placementView?.();
      if(body && view?.controller) {
        if(previewId!==item.template_id){clearPreview();preview=LineageTemplateGraph.placementPreview(view,body,event=>showTarget(event,item));previewId=item.template_id;}
      }
      const placement=preview?.move(event);
      const target = {...resolveTarget(placement?.event || event, item),...(placement ? {x:placement.x,y:placement.y} : {})};
      const needsBinding=!config.isComposition && body?.roles?.some(row=>row.from==='target');
      const supported = (!needsBinding || !!target.resident_ids?.length)
        && (config.acceptTemplate ? config.acceptTemplate(item, target) : item.targets.includes(target.kind));
      canvas.classList.toggle('templateDropAllowed', supported);
      canvas.classList.toggle('templateDropForbidden', !supported);
      highlightDropTarget(placement ? placement.hit : event.target.closest('.hatgNode'));
      const hint = supported ? `${t('施加到')} ${targetLabels()[target.kind]}` : `⊘ ${unsupported(item)}`;
      if (dropHint.textContent !== hint) dropHint.textContent = hint;
      dropHint.dataset.allowed = String(supported);
      dropHint.style.left = `${Math.max(0, Math.min(event.clientX + 18, window.innerWidth - 300))}px`;
      dropHint.style.top = `${Math.max(0, Math.min(event.clientY + 76, window.innerHeight - 70))}px`;
      dropHint.hidden = false;
      return {target, supported};
    }
    function pickup(id, event) {
      const item = find(id);
      if (!item || templatesState.disposed) return;
      cancelPlacement();
      picked = {id, lineageId: getContext().lineage_id, user: username()};
      ghost.innerHTML = thumbnail(item,bodyOf(item)); ghost.hidden = Boolean(config.placementView && item.kind !== 'prompt');
      ghost.style.left = `${event.clientX || 20}px`; ghost.style.top = `${event.clientY || 20}px`;
      canvas.classList.add('templatePicking');
      shelf.dispatchEvent(new CustomEvent('portal:template-picked', {bubbles: true}));
    }
    function pickedItem() {
      if (picked && (picked.lineageId !== getContext().lineage_id || picked.user !== username())) cancelPlacement();
      return picked ? find(picked.id) : null;
    }
    const unsubscribe = subscribeCatalog({request,report,receive(value) {
      if (templatesState.disposed) return;
      dragged = ''; cancelPlacement();
      templatesState.templates = value.templates; templatesState.kinds = value.kinds;
      render(); config.onChange?.(value.templates);
    }});
    abort.signal.addEventListener('abort',unsubscribe);
    abort.signal.addEventListener('abort',()=>dutyHover.forEach(destroy=>destroy()));
    listen(shelf, 'click', event => {
      const toggle = event.target.closest('[data-toolbox-collapse]');
      if (toggle) {
        const key = toggle.dataset.toolboxCollapse, hide = !collapsed.has(key);
        if (hide) collapsed.add(key); else collapsed.delete(key);
        toggle.setAttribute('aria-expanded',String(!hide));
        toggle.querySelector('[data-portal-icon]').dataset.portalIcon = hide ? 'chevron-right' : 'chevron-down';
        const cards = toggle.closest('section').querySelector('.templateToolboxCards'); if (cards) cards.hidden = hide;
        return;
      }
      const update = event.target.closest('[data-store-update]');
      if (update) {
        event.preventDefault(); event.stopPropagation(); cancelPlacement();
        void PortalTemplateStore.updateTemplate(find(update.dataset.storeUpdate), {request}).catch(report); return;
      }
      const tile = event.target.closest('[data-template-id]');
      if (!tile) return;
      event.preventDefault();
      clearTimeout(pickupTimer); pickupTimer = null;
      if (config.onSelectTemplate) { if (event.detail < 2) void Promise.resolve(config.onSelectTemplate(tile.dataset.templateId)).catch(report); return; }
      if (event.detail >= 2) return;
      // Keep the card in place until a possible second click can open its editor.
      pickupTimer = setTimeout(() => { pickupTimer = null; pickup(tile.dataset.templateId, event); }, 260);
    });
    listen(shelf, 'dblclick', event => {
      const tile = event.target.closest('[data-template-id]');
      if (!tile) return;
      event.preventDefault();
      if (config.onTemplateInfo) void Promise.resolve(config.onTemplateInfo(tile.dataset.templateId)).catch(report);
      else if (!config.onSelectTemplate) void openInWorkshop(tile.dataset.templateId).catch(report);
    });
    listen(shelf, 'keydown', event => {
      const tile = event.target.closest('[data-template-id]');
      if (!tile || !['Enter',' '].includes(event.key)) return;
      event.preventDefault(); event.stopPropagation();
      if (config.onSelectTemplate) void Promise.resolve(config.onSelectTemplate(tile.dataset.templateId)).then(()=>{if(event.shiftKey) return config.onTemplateInfo?.(tile.dataset.templateId);}).catch(report);
      else if (event.shiftKey) void openInWorkshop(tile.dataset.templateId).catch(report);
      else pickup(tile.dataset.templateId, event);
    });
    listen(document, 'mousemove', event => {
      const item = pickedItem(); if (!item) return;
      ghost.style.left = `${event.clientX + 14}px`; ghost.style.top = `${event.clientY + 14}px`;
      if (onCanvas(event.target)) showTarget(event, item); else {clearDrop();clearPreview();}
    }, true);
    listen(document, 'pointerdown', event => {
      if (!pickedItem() || !onCanvas(event.target) || event.button !== 0) return;
      // Suppress compatibility mousedown so canvas/node drag handlers cannot
      // move the graph while the click is placing a template.
      event.preventDefault();
      event.stopImmediatePropagation();
    }, true);
    listen(document, 'click', event => {
      const item = pickedItem();
      if (!item || !onCanvas(event.target) || event.button !== 0) return;
      event.preventDefault(); event.stopImmediatePropagation();
      const {target, supported} = showTarget(event, item);
      if (!supported) return;
      const id = picked.id; cancelPlacement();
      void apply(id, target).catch(report);
    }, true);
    const cancel = event => {
      if (!picked && !dragged && pickupTimer === null) return;
      if (event.type === 'keydown' && event.key !== 'Escape') return;
      event.preventDefault(); event.stopImmediatePropagation(); cancelPlacement();
    };
    listen(document, 'keydown', cancel, true);
    listen(document, 'contextmenu', cancel, true);
    listen(window,'portal:template-drag-ended',()=>{clearDrop();clearPreview();});
    for (const source of [shelf, config.palette].filter(Boolean)) listen(source, 'dragstart', event => {
      const tile = event.target.closest('[data-template-id]'); if (!tile) return;
      cancelPlacement(); dragged = tile.dataset.templateId;
      const user=username(),lineageId=getContext().lineage_id;
      dragSession={id:dragged,owner:shelf,cancelled:false,valid:()=>user===username() && lineageId===getContext().lineage_id && !templatesState.disposed};
      event.dataTransfer.setData(MIME, dragged);
      const item = find(dragged);
      if (item?.kind === 'prompt') event.dataTransfer.setData('text/plain', promptText(item));
      event.dataTransfer.effectAllowed = 'copy';
      if(config.placementView && item?.kind!=='prompt') {
        const image=document.createElement('canvas');image.width=image.height=1;
        event.dataTransfer.setDragImage(image,0,0);
      }
    });
    for (const source of [shelf, config.palette].filter(Boolean)) listen(source, 'dragend', () => {
      dragged = ''; cancelPlacement();dragSession=null;window.dispatchEvent(new Event('portal:template-drag-ended'));
    });
    listen(canvas, 'dragover', event => {
      if (!onCanvas(event.target)) return;
      if (!dragged && !Array.from(event.dataTransfer?.types || []).includes(MIME)) return;
      event.preventDefault(); event.stopPropagation();
      if(dragSession && (dragSession.cancelled || !dragSession.valid())){clearDrop();clearPreview();return;}
      const item = find(dragged || dragSession?.id); if (!item) return;
      event.dataTransfer.dropEffect = showTarget(event, item).supported ? 'copy' : 'none';
    }, true);
    listen(canvas, 'dragleave', event => { if (!canvas.contains(event.relatedTarget)) {clearDrop();clearPreview();} }, true);
    listen(canvas, 'drop', event => {
      if (!onCanvas(event.target)) return;
      const id = event.dataTransfer?.getData(MIME) || dragged; if (!id) return;
      event.preventDefault(); event.stopPropagation();
      if(dragSession && (dragSession.cancelled || !dragSession.valid())){clearDrop();clearPreview();return;}
      const item = find(id); if (!item) return;
      const {target,supported} = showTarget(event,item); cancelPlacement(); dragged = '';
      if (!supported) { report(new Error(unsupported(item))); return; }
      void apply(id, target).catch(report);
    }, true);
    abort.signal.addEventListener('abort', () => {
      cancelPlacement();ghost.remove();
      if(dragSession?.owner===shelf) {
        dragSession={id:dragSession.id,owner:null,cancelled:true,valid:()=>false};
        window.dispatchEvent(new Event('portal:template-drag-ended'));
      }
    });
    return {abort, dropHint, find, load, render, unsupported};
  }
  const visibleTemplates = (items, user) => items.filter(item => !item.toolbox_group && item.builtin_key !== 'workshop_assistant' && (item.builtin_key || (user && item.created_by === user)));
  return Object.freeze({createShelf, visibleTemplates, groupFor, storeGroupFor, thumbnail, dependencies: DEPENDENCIES});
})();
