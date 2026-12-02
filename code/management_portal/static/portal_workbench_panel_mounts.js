// Generated from the matching .mjs by build_portal_classic_scripts.py.
window.PortalWorkbenchPanelMounts ??= (function (global) {
  "use strict";

  // Mounting Panel elements: moving them into their frames without losing
  // live state (focus, selection, embedded documents), the frames
  // themselves, and putting the elements back when a layout cannot be
  // committed.

  const DEPENDENCIES = Object.freeze([
    "descriptors", "parking", "root", "shellState",
  ]);

  function createPanelMounts(dependencies) {
    const missing = DEPENDENCIES.filter(name => dependencies?.[name] === undefined);
    if (missing.length) throw new Error(`PortalWorkbenchPanelMounts is missing: ${missing.join(", ")}`);
    const {
      descriptors, parking, root, shellState,
    } = dependencies;

    function moveConnectedPanelElement(parent, element) {
      if (typeof parent.moveBefore === "function") {
        try { parent.moveBefore(element, null); }
        catch (_error) { return false; }
        return element.parentElement === parent && element.isConnected;
      }
      // Older browsers can reparent ordinary DOM, but disconnecting custom
      // elements or embedded documents/media can destroy their live state.
      const nodes = document.createTreeWalker(element, NodeFilter.SHOW_ELEMENT);
      for (let node = nodes.currentNode; node; node = nodes.nextNode()) {
        // Only an open popover has top-layer state to lose on reparenting.
        if ((node.hasAttribute("popover") && node.showPopover && node.matches(":popover-open"))
          || node.localName.includes("-") || node.shadowRoot
          || node.matches("iframe, object, embed, audio, video, [is], dialog[open]")) return false;
      }
      if (document.fullscreenElement && element.contains(document.fullscreenElement)) return false;
      const focused = element.contains(document.activeElement) ? document.activeElement : null;
      const selection = focused && typeof focused.selectionStart === "number"
        ? [focused.selectionStart, focused.selectionEnd, focused.selectionDirection] : null;
      try { parent.append(element); }
      catch (_error) { return false; }
      if (focused) {
        focused.focus({ preventScroll: true });
        if (selection) focused.setSelectionRange(...selection);
      }
      return element.parentElement === parent && element.isConnected;
    }

    function mountPanelElement(parent, element) {
      if (!parent || !element) return false;
      if (element.parentElement === parent) return !parent.isConnected || element.isConnected;
      if (!parent.isConnected && element.isConnected) {
        shellState.pendingPanelMounts.push([parent, element]);
        return true;
      } else if (parent.isConnected && element.isConnected) {
        return moveConnectedPanelElement(parent, element);
      } else {
        parent.append(element);
        return element.parentElement === parent && (!parent.isConnected || element.isConnected);
      }
    }

    function panelFramesIn(layoutRoot) {
      const frames = new Map();
      for (const frame of layoutRoot.querySelectorAll("[data-portal-workbench-panel-frame]")) {
        // A nested Workbench owns its own Panel IDs.
        if (frame.closest("[data-portal-workbench-id]") !== root) continue;
        const panelId = frame.dataset.portalWorkbenchPanelFrame;
        if (!frames.has(panelId)) frames.set(panelId, frame);
      }
      return frames;
    }

    function reconcilePanelMounts(frames) {
      let complete = true;
      descriptors.forEach(descriptor => {
        if (!mountPanelElement(frames.get(descriptor.id) || parking, descriptor.element)) complete = false;
      });
      return complete;
    }

    function restorePanelMounts(originalParents) {
      let complete = true;
      descriptors.forEach(descriptor => {
        const originalParent = originalParents.get(descriptor.id) || null;
        const element = descriptor.element;
        if (element.parentElement === originalParent) return;
        if (!originalParent) {
          element.remove();
          return;
        }
        if (originalParent.isConnected && element.isConnected) {
          if (!moveConnectedPanelElement(originalParent, element)) complete = false;
        } else if (!originalParent.isConnected || !element.isConnected) {
          originalParent.append(element);
        }
        if (element.parentElement !== originalParent) complete = false;
      });
      return complete;
    }

    // A collapsed panel slid out beside the rail (setPanelFlyout) is shown.
    const frameHidden = (descriptor, active, panelCollapsed) => (
      !active || (panelCollapsed && shellState.flyoutPanelId !== descriptor.id)
    );

    function renderPanelFrame(descriptor, active, panelCollapsed = false, body = null) {
      const frame = document.createElement("div");
      frame.className = `portalWorkbenchPanelFrame${descriptor.id === shellState.activeOpenTargetPanelId ? " is-open-target" : ""}`;
      frame.dataset.portalWorkbenchPanelFrame = descriptor.id;
      frame.dataset.portalWorkbenchInset = descriptor.inset;
      frame.hidden = frameHidden(descriptor, active, panelCollapsed);
      if (body) body.append(frame);
      if (!mountPanelElement(frame, descriptor.element)) {
        frame.remove();
        return null;
      }
      return frame;
    }

    function parkPanelFrame(frame, descriptor) {
      if (!descriptor || mountPanelElement(parking, descriptor.element)) frame.remove();
      else frame.hidden = true;
    }

    function refreshPanelFrame(frame, descriptor, active, panelCollapsed = false) {
      if (!frame || frame.dataset.portalWorkbenchPanelFrame !== descriptor.id) return false;
      frame.classList.toggle("is-open-target", descriptor.id === shellState.activeOpenTargetPanelId);
      frame.dataset.portalWorkbenchInset = descriptor.inset;
      frame.hidden = frameHidden(descriptor, active, panelCollapsed);
      mountPanelElement(frame, descriptor.element);
      return true;
    }

    return {
      mountPanelElement, panelFramesIn, parkPanelFrame, reconcilePanelMounts, refreshPanelFrame, renderPanelFrame, restorePanelMounts,
    };
  }

  return Object.freeze({ createPanelMounts, dependencies: DEPENDENCIES });
})(window);
