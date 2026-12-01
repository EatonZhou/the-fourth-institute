import { PortalHatgPanelBindings } from "/static/hatg_panel_bindings.js";

// A manual popover stays in the owning panel's DOM, outside camera transforms
// and clipping. Both the graph and the toolbox use the same viewport geometry.
export function bindDutySummaryPopover(trigger, panel, render, canOpen = () => true) {
  panel.className = 'templateDutySummary';
  panel.popover = 'manual';
  panel.hidden = true;
  trigger.dataset.portalTooltipOptOut = '1';
  trigger.removeAttribute('data-portal-tooltip');
  let listeners = null;

  function position() {
    if (panel.hidden) return;
    const anchor = trigger.getBoundingClientRect();
    const {width, height} = panel.getBoundingClientRect();
    const gap = 6, margin = 8;
    const vw = document.documentElement.clientWidth, vh = document.documentElement.clientHeight;
    let left = anchor.right + gap, top = anchor.top;
    if (left + width > vw - margin) {
      left = anchor.left - width - gap;
      if (left < margin) {
        left = anchor.left;
        top = vh - anchor.bottom >= anchor.top ? anchor.bottom + gap : anchor.top - height - gap;
      }
    }
    panel.style.left = Math.max(margin, Math.min(left, vw - width - margin)) + 'px';
    panel.style.top = Math.max(margin, Math.min(top, vh - height - margin)) + 'px';
  }
  function close() {
    listeners?.abort();
    listeners = null;
    if (!panel.hidden) panel.hidePopover();
    panel.hidden = true;
  }
  function refresh() {
    if (panel.hidden) return;
    render();
    position();
  }
  function open() {
    if (!canOpen()) return;
    if (panel.hidden) {
      panel.hidden = false;
      panel.showPopover();
      listeners = new AbortController();
      window.addEventListener('resize', position, {signal:listeners.signal});
      window.addEventListener('scroll', position, {capture:true,signal:listeners.signal});
    }
    refresh();
  }
  const binding = PortalHatgPanelBindings.bindHoverPanel({trigger,panel,open,close,isOpen:()=>!panel.hidden});
  return {open,close,refresh,destroy(){binding.destroy();panel.remove();}};
}
