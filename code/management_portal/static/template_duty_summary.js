import { PortalHatgPanelBindings } from "/static/hatg_panel_bindings.js";

// A manual popover stays in the owning panel's DOM, outside camera transforms
// and clipping. Both the graph and the toolbox use the same viewport geometry.
export function bindDutySummaryPopover(trigger, panel, render, canOpen = () => true) {
  panel.className = 'templateDutySummary';
  panel.popover = 'manual';
  panel.hidden = true;
  trigger.dataset.portalTooltipOptOut = '1';
  trigger.removeAttribute('data-portal-tooltip');
  const popover = window.PortalOverlay.bindPopover({
    trigger, panel, topLayer:true, placement:'right-start',
    restoreFocusOnEscape:false, ariaHaspopup:'dialog',
  });
  function refresh() {
    if (!popover.isOpen()) return;
    render();
    popover.reposition();
  }
  function open() {
    if (!canOpen()) return;
    render();
    popover.open();
  }
  const close = () => popover.close();
  const hover = PortalHatgPanelBindings.bindHoverPanel({trigger,panel,open,close,isOpen:popover.isOpen});
  return {open,close,refresh,destroy(){hover.destroy();popover.destroy();panel.remove();}};
}
