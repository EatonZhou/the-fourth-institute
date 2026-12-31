export default (function (global) {
  "use strict";

  // Mounting Panel elements: moving them into their frames without losing
  // live state (focus, selection, embedded documents), the frames
  // themselves, and putting the elements back when a layout cannot be
  // committed.

  const DEPENDENCIES = Object.freeze([
    "canvas", "descriptors", "parking", "shellState",
  ]);

  function createPanelMounts(dependencies) {
    const missing = DEPENDENCIES.filter(name => dependencies?.[name] === undefined);
    if (missing.length) throw new Error(`PortalWorkbenchPanelMounts is missing: ${missing.join(", ")}`);
    const {
      canvas, descriptors, parking, shellState,
    } = dependencies;

    // Without atomic moves a live browsing context cannot leave its parent.
    // Keep just that frame and the path to it. A slot in the current layout
    // owns its geometry, tab visibility and Workbench interactions.
    const bindings = new WeakMap();
    const retained = new Map();
    let observer;

    function registerStack(stack, bind) {
      const controller = new AbortController();
      bindings.set(stack, { bind, controller });
      bind(stack, controller.signal);
    }

    function requiresConnection(element) {
      if (document.fullscreenElement && element.contains(document.fullscreenElement)) return true;
      const nodes = document.createTreeWalker(element, NodeFilter.SHOW_ELEMENT);
      for (let node = nodes.currentNode; node; node = nodes.nextNode()) {
        if ((node.hasAttribute("popover") && node.showPopover && node.matches(":popover-open"))
          || node.localName.includes("-") || node.shadowRoot
          || node.matches("iframe, object, embed, audio, video, [is], dialog[open]")) return true;
      }
      return false;
    }

    function moveConnectedPanelElement(parent, element) {
      const atomic = typeof parent.moveBefore === "function";
      if (!atomic && requiresConnection(element)) return false;
      const focused = element.contains(document.activeElement) ? document.activeElement : null;
      const selection = focused && typeof focused.selectionStart === "number"
        ? [focused.selectionStart, focused.selectionEnd, focused.selectionDirection] : null;
      // moveBefore preserves focus, but browser Range endpoints inside a
      // contenteditable can still collapse to the old parent. Save the
      // actual nodes and direction, not a live Range that moves with them.
      const caret = focused?.isContentEditable ? focused.ownerDocument.getSelection() : null;
      const endpoints = caret?.rangeCount && focused.contains(caret.anchorNode) && focused.contains(caret.focusNode)
        ? [caret.anchorNode, caret.anchorOffset, caret.focusNode, caret.focusOffset] : null;
      try {
        if (atomic) parent.moveBefore(element, null);
        else parent.append(element);
      } catch (_error) { return false; }
      if (focused && !atomic) {
        focused.focus({ preventScroll: true });
        if (selection) focused.setSelectionRange(...selection);
      }
      if (endpoints && focused === document.activeElement
          && focused.contains(endpoints[0]) && focused.contains(endpoints[2])
          && (caret.anchorNode !== endpoints[0] || caret.anchorOffset !== endpoints[1]
            || caret.focusNode !== endpoints[2] || caret.focusOffset !== endpoints[3])) {
        caret.setBaseAndExtent(...endpoints);
      }
      return element.parentElement === parent && element.isConnected;
    }

    function mountPanelElement(parent, element) {
      if (!parent || !element) return false;
      if (element.parentElement === parent) return !parent.isConnected || element.isConnected;
      if (element.isConnected) return parent.isConnected && moveConnectedPanelElement(parent, element);
      parent.append(element);
      return element.parentElement === parent && (!parent.isConnected || element.isConnected);
    }

    function panelFramesIn(layoutRoot) {
      const frames = new Map();
      for (const slot of layoutRoot.querySelectorAll("[data-portal-workbench-panel-slot]")) {
        if (slot.closest(".portalWorkbenchCanvas") === canvas) frames.set(slot.dataset.portalWorkbenchPanelSlot, slot);
      }
      return frames;
    }

    function parkPanelElement(descriptor) {
      if (typeof parking.moveBefore === "function") return mountPanelElement(parking, descriptor.element);
      // A hidden panel can load a live document at any time. Give it a
      // connected frame before that happens, even on the first render.
      const frame = renderPanelFrame(descriptor, false, false, canvas);
      delete frame.dataset.portalWorkbenchPanelSlot;
      if (mountPanelElement(frame, descriptor.element)) return true;
      frame.remove();
      return false;
    }

    function reconcilePanelMounts(frames) {
      for (const descriptor of descriptors.values()) {
        const { id, element } = descriptor;
        const slot = frames.get(id);
        const frame = element.parentElement;
        // Only reuse a frame owned by this canvas. A failed native move
        // must still reject the transaction.
        if (typeof (slot || parking).moveBefore !== "function" && slot !== frame
            && frame?.dataset.portalWorkbenchPanelFrame === id && frame.closest(".portalWorkbenchCanvas") === canvas
            && (!slot || retained.get(frame)?.slot === slot || (element.isConnected && requiresConnection(element)))) continue;
        if (slot ? !mountPanelElement(slot, element) : !parkPanelElement(descriptor)) return false;
      }
      return true;
    }

    function positionFrames() {
      if (shellState.destroyed || !retained.size) return;
      const boxes = [];
      for (const [frame, { slot }] of retained) {
        if (slot && !slot.hidden) boxes.push([frame, slot.getBoundingClientRect()]);
      }
      if (!boxes.length) return;
      const origin = canvas.getBoundingClientRect();
      // Client rectangles include ancestor scaling. Absolute coordinates
      // must be expressed in the canvas's own CSS pixels.
      const scaleX = origin.width / canvas.offsetWidth || 1;
      const scaleY = origin.height / canvas.offsetHeight || 1;
      const offsetX = canvas.scrollLeft - canvas.clientLeft;
      const offsetY = canvas.scrollTop - canvas.clientTop;
      for (const [frame, rect] of boxes) {
        const bounds = {
          left: (rect.left - origin.left) / scaleX + offsetX,
          top: (rect.top - origin.top) / scaleY + offsetY,
          width: rect.width / scaleX, height: rect.height / scaleY,
        };
        for (const [key, value] of Object.entries(bounds)) {
          if (frame.style[key] !== value + "px") frame.style[key] = value + "px";
        }
      }
    }

    function destroyPanelMounts() {
      observer?.disconnect();
      retained.forEach(entry => entry.controller.abort());
      retained.clear();
    }

    // Retire only Workbench-owned chrome. Do not touch the subtree of a
    // retained frame (it may itself be an entire nested Workbench).
    function retire(node, paths) {
      if (retained.has(node)) return;
      if (!paths.has(node)) { node.remove(); return; }
      bindings.get(node)?.controller.abort();
      bindings.delete(node);
      if (node.style.display !== "contents") {
        for (const attribute of node.getAttributeNames()) node.removeAttribute(attribute);
        node.style.display = "contents";
      }
      for (const child of [...node.children]) retire(child, paths);
    }

    function commitPanelFrames(frames, layoutRoot) {
      const paths = new Set();
      observer?.disconnect();
      for (const [frame, entry] of retained) {
        if (descriptors.get(entry.id)?.element.parentElement !== frame) {
          entry.controller.abort();
          retained.delete(frame);
          frame.remove();
        }
      }
      for (const { id, element } of descriptors.values()) {
        const slot = frames.get(id);
        const frame = element.parentElement;
        if (frame === slot || frame === parking) continue;
        const stack = slot?.closest(".portalWorkbenchStack");
        const existing = retained.get(frame);
        if (!existing || existing.slot !== slot) {
          existing?.controller.abort();
          const controller = new AbortController();
          retained.set(frame, { controller, id, slot });
          delete frame.dataset.portalWorkbenchPanelSlot;
          frame.classList.add("is-retained");
          if (slot) {
            slot.className = "portalWorkbenchFrameSlot";
            delete slot.dataset.portalWorkbenchPanelFrame;
            bindings.get(stack).bind(frame, controller.signal);
          }
        }
        frame.hidden = !slot || slot.hidden;
        frame.classList.toggle("is-open-target", id === shellState.activeOpenTargetPanelId);
        frame.toggleAttribute("data-flyout-open", !!stack?.hasAttribute("data-flyout-open"));
        for (let node = frame.parentElement; node && node !== canvas; node = node.parentElement) paths.add(node);
      }
      for (const child of [...canvas.children]) if (child !== layoutRoot) retire(child, paths);
      if (!retained.size) return;
      if (global.ResizeObserver) {
        observer ??= new ResizeObserver(positionFrames);
        observer.observe(canvas);
        for (const { slot } of retained.values()) {
          if (!slot || slot.hidden) continue;
          // An ancestor can move a fixed-width slot without resizing it.
          for (let node = slot; node && node !== canvas; node = node.parentElement) observer.observe(node);
        }
      }
      positionFrames();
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
      for (const frame of canvas.querySelectorAll(":scope > [data-portal-workbench-panel-frame]")) {
        if (!frame.hasChildNodes()) frame.remove();
      }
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
      frame.dataset.portalWorkbenchPanelSlot = descriptor.id;
      frame.dataset.portalWorkbenchInset = descriptor.inset;
      frame.hidden = frameHidden(descriptor, active, panelCollapsed);
      if (body) body.append(frame);
      // Connected panels are reconciled once the complete layout is connected.
      if (!descriptor.element.isConnected) frame.append(descriptor.element);
      return frame;
    }

    function parkPanelFrame(frame, descriptor) {
      // An immovable frame needs a fresh layout so that its ancestors
      // can be retired without keeping a second set of stack handlers.
      if (descriptor && frame.contains(descriptor.element) && !parkPanelElement(descriptor)) return false;
      frame.remove();
      return true;
    }

    function refreshPanelFrame(frame, descriptor, active, panelCollapsed = false) {
      if (!frame || frame.dataset.portalWorkbenchPanelSlot !== descriptor.id) return false;
      if (!frame.classList.contains("portalWorkbenchFrameSlot")) {
        frame.classList.toggle("is-open-target", descriptor.id === shellState.activeOpenTargetPanelId);
      }
      frame.dataset.portalWorkbenchInset = descriptor.inset;
      frame.hidden = frameHidden(descriptor, active, panelCollapsed);
      return true;
    }

    return {
      commitPanelFrames, destroyPanelMounts, panelFramesIn, parkPanelFrame, registerStack, reconcilePanelMounts, refreshPanelFrame, renderPanelFrame, restorePanelMounts,
    };
  }

  return Object.freeze({ createPanelMounts, dependencies: DEPENDENCIES });
})(window);
