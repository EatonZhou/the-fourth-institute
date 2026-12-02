import PortalWorkbench from "/static/portal_workbench.mjs";
import { PortalHatgPanelBindings } from "/static/hatg_panel_bindings.js";

export const TemplateWorkshopSurface = (() => {
  function bindLibraryWidth(root, signal) {
    const library = root.querySelector('[data-workshop-library]');
    if (!library) return () => {};
    const shelf = library.querySelector('[data-workshop-library-items]');
    const separator = document.createElement('div');
    separator.className = 'portalWorkbenchSplitHandle workshopLibrarySeparator';
    separator.dataset.orientation = 'horizontal';
    separator.setAttribute('aria-label', window.PortalI18n.t('模板栏宽度'));
    separator.setAttribute('aria-controls', shelf.id);
    library.after(separator);

    const identity = window.PortalIdentity?.username?.() || '';
    const storage = window.PortalState.storage;
    const key = 'portal.workshop.library-width.' + JSON.stringify([identity, shelf.id]);
    const stored = Number(storage.readText(key));
    let preferred = Number.isFinite(stored) && stored > 0 ? stored : null;
    const min = 84;
    const max = () => Math.max(min, Math.min(480, Math.floor(root.clientWidth / 2)));
    const clamp = value => Math.min(max(), Math.max(min, Math.round(value)));
    const current = () => clamp(preferred ?? (root.clientWidth <= 760 ? 120 : 144));
    function apply() {
      const width = current();
      root.style.setProperty('--workshop-toolbox-width', width + 'px');
      separator.setAttribute('aria-valuemin', min);
      separator.setAttribute('aria-valuemax', max());
      separator.setAttribute('aria-valuenow', width);
    }
    function save() {
      if (preferred === null) storage.remove(key);
      else storage.writeText(key, preferred);
    }
    const unbind = PortalWorkbench.layout.bindSplitter({
      handle: separator, axis: 'x', min, max, keyboardStep: 16, keyboardShiftMultiplier: 1,
      bodyClass: '', focusOnDrag:true, readSize: current, readContext: () => preferred,
      disabled: event => event?.key === 'Home' || event?.key === 'End',
      applySize(width) {
        if (width !== current()) preferred = clamp(width);
        apply();
      },
      onDone(_size, {event, start}) {
        if (event.type === 'lostpointercapture' || event.type === 'pointercancel') {
          preferred = start.context;
          apply();
        } else {
          save();
        }
      },
      reset() { preferred = null; apply(); save(); },
    });
    signal.addEventListener('abort', () => { unbind(); separator.remove(); }, {once:true});
    apply();
    return apply;
  }

  // Only component presentation: the existing Chat controller owns its session.
  function mount({root}) {
    const dock = root.querySelector('[data-workshop-dock]'), icon = root.querySelector('[data-workshop-assistant]');
    const panel = dock.querySelector('.workshopChatColumn'), abort = new AbortController();
    let region = null, disposed = false;
    const legendButton = document.createElement('button'), legendPanel = document.createElement('div');
    legendButton.type='button'; legendButton.className='portalButton is-icon hatgLegendToggle workshopLegendToggle';
    legendButton.dataset.portalIcon='list'; legendButton.setAttribute('aria-label',window.PortalI18n.t('图例'));
    legendPanel.className='hatgLegendPopover portalHatgOverlayComponent'; legendPanel.hidden=true;
    const entries=document.createElement('div'); entries.className='graphLegend programGraphLegend';
    legendPanel.append(entries); root.append(legendButton,legendPanel);
    const legend=PortalHatgPanelBindings.bindLegend(legendButton,legendPanel,entries);
    const interactions = new Set();
    const listen = (node,type,handler,options = {}) => node.addEventListener(type,handler,{...options,signal:abort.signal});
    const within = node => node instanceof Node && dock.contains(node);
    let offset = {x:0, y:0}, drag = null;
    const clamp = (n, low, high) => Math.max(low, Math.min(high, n));
    function place() {
      const bounds = root.getBoundingClientRect(), area = region?.getBoundingClientRect();
      dock.hidden = !area || area.width < 36 || area.height < 36;
      legendButton.hidden=dock.hidden || area.width < 88;
      if (dock.hidden) return;
      const gap = Math.min(12,(area.width-36)/2,(area.height-36)/2);
      const x = area.left-bounds.left+gap, y = area.bottom-bounds.top-36-gap;
      legendButton.style.left=(x+42)+"px"; legendButton.style.top=y+"px";
      const right = area.right - bounds.left - 36 - gap;
      const top = area.top - bounds.top + gap;
      let left = clamp(x + offset.x, x, right);
      const dockTop = clamp(y + offset.y, top, y);
      if (!legendButton.hidden && dockTop > y - 38 && left > x + 4 && left < x + 80) {
        left = left > x + 42 && right >= x + 80 ? x + 80 : x;
      }
      dock.style.left = left + 'px'; dock.style.top = dockTop + 'px';
      const width = Math.max(0,Math.min(380,area.width-2*gap));
      const height = Math.max(0,Math.min(620,area.height-36-3*gap));
      panel.style.width = `${width}px`; panel.style.height = `${height}px`;
      panel.style.left = (clamp(left, x, right + 36 - width) - left) + 'px';
      panel.style.top = (clamp(dockTop - height - gap, top, y + 36 - height) - dockTop) + 'px';
    }
    listen(icon, 'pointerdown', event => {
      if (event.button || !event.isPrimary) return;
      drag = {id:event.pointerId, x:event.clientX, y:event.clientY, start:{...offset}, moved:false};
      icon.setPointerCapture(event.pointerId);
    });
    listen(icon, 'pointermove', event => {
      if (drag?.id !== event.pointerId) return;
      const dx = event.clientX - drag.x, dy = event.clientY - drag.y;
      if (!drag.moved && Math.hypot(dx, dy) < 5) return;
      drag.moved = true; hide();
      offset = {x:drag.start.x + dx, y:drag.start.y + dy};
      place();
    });
    listen(icon, 'lostpointercapture', () => { drag = null; });
    listen(icon, 'pointercancel', () => { if (drag) offset = drag.start; drag = null; place(); });
    function show() {if(drag?.moved)return;panel.hidden = false;icon.setAttribute('aria-expanded','true');place();}
    function hide() {panel.hidden = true;icon.setAttribute('aria-expanded','false');}
    const hover = PortalHatgPanelBindings.bindHoverPanel({trigger:icon,panel,open:show,close:()=>{if(!interactions.size)hide();},isOpen:()=>!panel.hidden,
      keepOpen:()=>panel.contains(document.activeElement) || interactions.size > 0});
    listen(root,'workshop:assistant-interaction',event=>{
      const {open,source}=event.detail;
      if(open){interactions.add(source);show();}
      else {interactions.delete(source);setTimeout(()=>{if(!disposed&&!interactions.size&&!within(document.activeElement)&&!dock.matches(':hover'))hide();},0);}
    });
    listen(root,'click',event=>{if(event.target.closest('[data-workshop-chat]')){hide();icon.focus({preventScroll:true});hide();}});
    listen(dock,'keydown',event=>{
      if(event.key==='Escape'){event.stopPropagation();hide();icon.focus({preventScroll:true});hide();}
      else if(event.target===icon && ['Enter',' '].includes(event.key)) {event.preventDefault();if(panel.hidden)show();else hide();}
    });
    const applyWidth = bindLibraryWidth(root, abort.signal);
    const observer = new ResizeObserver(()=>{if(!disposed){applyWidth();place();}});observer.observe(root);
    function syncRegion() {
      const next = root.querySelector('.workshopEditorContent > [data-page="body"], .dutyWorkshopContent');
      if(next===region)return;
      if(region)observer.unobserve(region);
      region=next;if(region)observer.observe(region);place();
    }
    const content = new MutationObserver(syncRegion);
    content.observe(root,{childList:true,subtree:true});syncRegion();
    return {show,hide,destroy(){disposed=true;legend.destroy();legendButton.remove();legendPanel.remove();hover.destroy();content.disconnect();observer.disconnect();abort.abort();}};
  }
  function unavailable(form, message) {
    const t = window.PortalI18n.t;
    const header = document.createElement('header'); header.className = 'workshopBar';
    const add = document.createElement('button');
    add.type = 'button'; add.className = 'portalButton is-primary is-compact';
    add.dataset.workshopNew = ''; add.textContent = t('新建');
    const title = document.createElement('strong'); title.textContent = t('模板工坊');
    const store = document.createElement('button');
    store.type = 'button'; store.className = 'portalButton is-icon'; store.dataset.workshopStore = '';
    store.dataset.portalIcon = 'archive'; store.setAttribute('aria-label',t('模板商店'));
    header.append(add,title,store);
    const content = document.createElement('main'); content.className = 'workshopEditorContent';
    const status = document.createElement('p'); status.className = 'workshopUnavailable';
    status.setAttribute('role','status'); status.textContent = t(message); content.append(status);
    form.replaceChildren(header,content);
  }
  return Object.freeze({mount,unavailable});
})();
