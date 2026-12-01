import { PortalHatgPanelBindings } from "/static/hatg_panel_bindings.js";

export const TemplateWorkshopSurface = (() => {
  function bindLibraryWidth(root, signal) {
    const library = root.querySelector('[data-workshop-library]');
    if (!library) return () => {};
    const shelf = library.querySelector('[data-workshop-library-items]');
    const separator = document.createElement('div');
    separator.className = 'workshopLibrarySeparator';
    separator.tabIndex = 0;
    separator.setAttribute('role', 'separator');
    separator.setAttribute('aria-label', window.PortalI18n.t('模板栏宽度'));
    separator.setAttribute('aria-orientation', 'vertical');
    separator.setAttribute('aria-controls', shelf.id);
    library.after(separator);

    const identity = window.PortalIdentity?.username?.() || '';
    const key = window.PortalState.storage.key('portal.workshop.library-width.' + JSON.stringify([identity, shelf.id]));
    let preferred = null, drag = null;
    try {
      const stored = Number(localStorage.getItem(key));
      if (Number.isFinite(stored) && stored > 0) preferred = stored;
    } catch {}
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
      try {
        if (preferred === null) localStorage.removeItem(key);
        else localStorage.setItem(key, String(preferred));
      } catch {}
    }
    separator.addEventListener('keydown', event => {
      if (!['ArrowLeft','ArrowRight'].includes(event.key)) return;
      event.preventDefault();
      preferred = clamp(current() + (event.key === 'ArrowRight' ? 16 : -16));
      apply(); save();
    }, {signal});
    separator.addEventListener('dblclick', () => { preferred = null; apply(); save(); }, {signal});
    separator.addEventListener('pointerdown', event => {
      if (event.button !== 0 || drag) return;
      event.preventDefault();
      separator.focus({preventScroll:true});
      drag = {id:event.pointerId, start:event.clientX, width:current(), previous:preferred};
      separator.setPointerCapture(event.pointerId);
    }, {signal});
    separator.addEventListener('pointermove', event => {
      if (event.pointerId !== drag?.id || event.clientX === drag.start && preferred === drag.previous) return;
      preferred = clamp(drag.width + event.clientX - drag.start);
      apply();
    }, {signal});
    separator.addEventListener('pointerup', event => {
      if (event.pointerId !== drag?.id) return;
      drag = null; save();
    }, {signal});
    separator.addEventListener('lostpointercapture', event => {
      if (event.pointerId !== drag?.id) return;
      preferred = drag.previous; drag = null; apply();
    }, {signal});
    signal.addEventListener('abort', () => separator.remove(), {once:true});
    apply();
    return apply;
  }

  // Only component presentation: the existing Chat controller owns its session.
  function mount({root}) {
    const dock = root.querySelector('[data-workshop-dock]'), icon = root.querySelector('[data-workshop-assistant]');
    const panel = dock.querySelector('.workshopChatColumn'), abort = new AbortController();
    let region = null, disposed = false;
    const interactions = new Set();
    const listen = (node,type,handler,options = {}) => node.addEventListener(type,handler,{...options,signal:abort.signal});
    const within = node => node instanceof Node && dock.contains(node);
    function place() {
      const bounds = root.getBoundingClientRect(), area = region?.getBoundingClientRect();
      dock.hidden = !area || area.width < 36 || area.height < 36;
      if (dock.hidden) return;
      const gap = Math.min(12,(area.width-36)/2,(area.height-36)/2);
      const x = area.left-bounds.left+gap, y = area.bottom-bounds.top-36-gap;
      dock.style.left = `${x}px`; dock.style.top = `${y}px`;
      const width = Math.max(0,Math.min(380,area.width-2*gap));
      const height = Math.max(0,Math.min(620,area.height-36-3*gap));
      panel.style.width = `${width}px`; panel.style.height = `${height}px`;
      panel.style.left = '0px'; panel.style.top = `${-height-gap}px`;
    }
    function show() {panel.hidden = false;icon.setAttribute('aria-expanded','true');place();}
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
    return {show,hide,destroy(){disposed=true;hover.destroy();content.disconnect();observer.disconnect();abort.abort();}};
  }
  return Object.freeze({mount});
})();
