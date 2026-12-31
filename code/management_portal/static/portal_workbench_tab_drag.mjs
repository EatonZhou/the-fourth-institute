export default (function (global) {
  "use strict";

  const PANEL_TYPE = "application/x-portal-workbench-panel";
  // A native drag has one source, even when Workbenches are nested.
  let activeDrag = null;

  // Dragging tabs: drop zones on stacks and tab strips, moving a Panel to
  // where it is dropped, and revealing auto-hidden tab strips.

  const DEPENDENCIES = Object.freeze([
    "canvas", "clone", "descriptors", "findNode", "isLayoutLocked", "normalizeCurrent", "panelNode",
    "removePanelFromNode", "render", "replaceNode", "shellState", "splitNode", "stackNode",
  ]);

  function createTabDrag(dependencies) {
    const missing = DEPENDENCIES.filter(name => dependencies?.[name] === undefined);
    if (missing.length) throw new Error(`PortalWorkbenchTabDrag is missing: ${missing.join(", ")}`);
    const {
      autoHideTabHeader = false,
      canvas, clone, descriptors, findNode, isLayoutLocked, normalizeCurrent, panelNode, removePanelFromNode, render,
      replaceNode, shellState, splitNode, stackNode,
    } = dependencies;

    let activeTab = null;
    let dragObserver;
    let destroyed = false;
    const previews = new Set();
    function clearPreviews() {
      previews.forEach(node => node.removeAttribute("data-portal-workbench-drop-zone"));
      previews.clear();
    }
    function finishDrag() {
      dragObserver?.disconnect();
      dragObserver = null;
      document.removeEventListener("visibilitychange", onVisibility);
      clearPreviews();
      activeTab?.classList.remove("is-dragging");
      activeTab = null;
      if (activeDrag?.canvas === canvas) {
        activeDrag = null;
        document.body.classList.remove("draggingWorkbenchTab");
      }
      global.removeEventListener("dragend", finishDrag, true);
      global.removeEventListener("drop", finishDrag);
      global.removeEventListener("blur", finishDrag);
      global.removeEventListener("pagehide", finishDrag);
      global.removeEventListener("keydown", cancelDrag, true);
      global.removeEventListener("pointerdown", finishDrag, true);
    }
    function onVisibility() { if (document.hidden) finishDrag(); }
    function cancelDrag(event) { if (event.key === "Escape") finishDrag(); }
    function ownsDrag(event) {
      if (!event.dataTransfer?.types.includes(PANEL_TYPE)) return false;
      // The source Workbench owns the hit, even over a nested Workbench.
      if (destroyed || activeDrag?.canvas !== canvas) return false;
      event.stopPropagation();
      if (!activeTab?.isConnected || isLayoutLocked()) { finishDrag(); return false; }
      return true;
    }
    function showPreview(stackElement, zone) {
      clearPreviews();
      previews.add(stackElement);
      stackElement.dataset.portalWorkbenchDropZone = zone;
    }

    function bindTabDrag(tab, panelId) {
      if (!descriptors.get(String(panelId))?.canMove) return;
      tab.draggable = true;
      tab.addEventListener("dragstart", event => {
        if (destroyed || isLayoutLocked()) { event.preventDefault(); return; }
        event.stopPropagation();
        activeDrag?.finish();
        event.dataTransfer.effectAllowed = "move";
        event.dataTransfer.setData(PANEL_TYPE, panelId);
        activeTab = tab;
        activeDrag = { canvas, panelId, finish: finishDrag };
        tab.classList.add("is-dragging");
        document.body.classList.add("draggingWorkbenchTab");
        // Removing a source tab can suppress dragend. A parent Workbench
        // can also lock the layout without a pointer or keyboard event.
        dragObserver = new MutationObserver(() => {
          if (!tab.isConnected || !tab.draggable || isLayoutLocked()) finishDrag();
        });
        // Only the source path matters, not changes within panel content.
        for (let parent = tab.parentElement; parent; parent = parent.parentElement) {
          dragObserver.observe(parent, { childList: true });
        }
        dragObserver.observe(tab, { attributes: true, attributeFilter: ["draggable"] });
        document.addEventListener("visibilitychange", onVisibility);
        global.addEventListener("dragend", finishDrag, true);
        global.addEventListener("drop", finishDrag);
        global.addEventListener("blur", finishDrag);
        global.addEventListener("pagehide", finishDrag);
        global.addEventListener("keydown", cancelDrag, true);
        global.addEventListener("pointerdown", finishDrag, true);
      });
      tab.addEventListener("dragend", () => {
        if (activeTab === tab) finishDrag();
      });
    }

    function dropZone(stackElement, stack, event) {
      const rect = stackElement.getBoundingClientRect();
      // Keep the center usable on a large canvas. At corners use the nearer edge.
      const edges = [
        ["left", event.clientX - rect.left, rect.width],
        ["right", rect.right - event.clientX, rect.width],
        ["top", event.clientY - rect.top, rect.height],
        ["bottom", rect.bottom - event.clientY, rect.height],
      ];
      const [zone] = edges.filter(([, distance, size]) => distance < Math.min(64, size * 0.24))
        .sort((a, b) => a[1] - b[1])[0] || ["center"];
      if (zone === "center") return zone;
      const { parent, index } = findNode(shellState.model, stack.id) || {};
      const orientation = ["left", "right"].includes(zone) ? "horizontal" : "vertical";
      if (parent?.orientation === orientation) {
        // A single tab already occupies this edge. Offer grouping instead of
        // drawing a split that would put it straight back where it started.
        const neighbor = parent.children[index + (["left", "top"].includes(zone) ? -1 : 1)];
        if (neighbor?.type === "stack" && neighbor.children.length === 1
            && neighbor.children[0].panelId === activeDrag.panelId) return "center";
      }
      return zone;
    }

    function movePanel(panelId, targetStackId, zone) {
      if (isLayoutLocked()) return false;
      if (!descriptors.get(String(panelId))?.canMove) return;
      const location = findNode(shellState.model, targetStackId);
      const targetBefore = location?.node;
      if (!targetBefore || targetBefore.type !== "stack") return;
      if (zone === "center" && targetBefore.children.some(child => child.panelId === panelId)) {
        targetBefore.activePanelId = panelId;
        shellState.focusedStackId = targetBefore.id;
        render("activate-panel");
        return;
      }
      if (zone !== "center" && targetBefore.children.length === 1 && targetBefore.children[0].panelId === panelId) return;
      const orientation = ["top", "bottom"].includes(zone) ? "vertical" : "horizontal";
      const before = ["left", "top"].includes(zone);
      const model = clone(shellState.model);
      if (zone !== "center" && location.parent?.orientation === orientation) {
        const siblings = findNode(model, location.parent.id).node;
        const from = siblings.children.findIndex(child => child.type === "stack"
          && child.children.length === 1 && child.children[0].panelId === panelId);
        if (from >= 0) {
          // Reorder the whole stack, carrying its identity and resized weight.
          const at = location.index + (before ? 0 : 1) - (from < location.index ? 1 : 0);
          const [moved] = siblings.children.splice(from, 1);
          const [weight] = siblings.weights.splice(from, 1);
          siblings.children.splice(at, 0, moved);
          siblings.weights.splice(at, 0, weight);
          shellState.model = model;
          return render("move-panel");
        }
      }
      const next = removePanelFromNode(model, panelId);
      shellState.hidden.delete(panelId);
      if (!next) {
        shellState.model = stackNode([panelId]);
        render("move-panel");
        return;
      }
      const { node: target, parent, index } = findNode(next, targetStackId) || {};
      if (!target || target.type !== "stack") {
        shellState.model = splitNode("horizontal", [next, stackNode([panelId])]);
      } else if (zone === "center") {
        target.children.push(panelNode(panelId));
        target.activePanelId = panelId;
        shellState.model = next;
      } else {
        const sourceStack = stackNode([panelId]);
        if (parent?.orientation === orientation) {
          const at = index + (before ? 0 : 1);
          parent.children.splice(at, 0, sourceStack);
          parent.weights[index] /= 2;
          parent.weights.splice(at, 0, parent.weights[index]);
          shellState.model = next;
        } else {
          const replacement = splitNode(orientation, before ? [sourceStack, target] : [target, sourceStack]);
          shellState.model = replaceNode(next, targetStackId, replacement);
        }
      }
      normalizeCurrent();
      render("move-panel");
    }

    function bindStackDrop(stackElement, stack, surface = stackElement, signal) {
      const zoneAt = event => surface.classList.contains("portalWorkbenchTabs")
        ? "center" : dropZone(stackElement, stack, event);
      surface.addEventListener("dragover", event => {
        if (!ownsDrag(event)) return;
        event.preventDefault();
        event.dataTransfer.dropEffect = "move";
        showPreview(stackElement, zoneAt(event));
      }, { signal });
      surface.addEventListener("dragleave", event => {
        if (!ownsDrag(event)) return;
        if (!stackElement.contains(event.relatedTarget) && !surface.contains(event.relatedTarget)) {
          stackElement.removeAttribute("data-portal-workbench-drop-zone");
          previews.delete(stackElement);
        }
      }, { signal });
      surface.addEventListener("drop", event => {
        if (!ownsDrag(event)) return;
        event.preventDefault();
        const panelId = activeDrag.panelId;
        const zone = zoneAt(event);
        // Rendering can detach the source tab before dragend is emitted.
        finishDrag();
        movePanel(panelId, stack.id, zone);
      }, { signal });
    }

    // Every stack keeps its tab strip collapsed into a handle on its top edge
    // and reveals it on approach, whatever Panels it holds. autoHideTabHeader
    // additionally keeps the strip on mobile, where other pages hide it.
    function bindTabStripReveal(stackElement, tabs, surface, signal) {
      if (autoHideTabHeader) stackElement.dataset.autoHideTabs = "true";
      const reveal = () => { if (!isLayoutLocked()) stackElement.classList.add("is-tab-strip-revealed"); };
      const conceal = () => stackElement.classList.remove("is-tab-strip-revealed");
      surface.addEventListener("pointermove", event => {
        const bounds = stackElement.getBoundingClientRect();
        const localY = event.clientY - bounds.top;
        if (tabs.contains(event.target) || (stackElement.classList.contains("is-tab-strip-revealed") && localY <= 34)) {
          reveal();
          return;
        }
        const nestedControl = event.target instanceof Element
          ? event.target.closest("button, a, input, select, textarea, summary, label, [role='tab'], [role='button']")
          : null;
        // Content toolbars can sit directly below the reveal edge without
        // owning another Workbench. Do not cover their controls on approach.
        if (nestedControl) { conceal(); return; }
        if (localY <= 16) reveal();
        else if (localY > 34) conceal();
      }, { capture: true, signal });
      // Entering an embedded document ends pointermove in the parent without
      // leaving the stack. Release the overlay before the frame takes over.
      surface.addEventListener("pointerover", event => {
        if (event.target instanceof HTMLIFrameElement) conceal();
      }, { signal });
      surface.addEventListener("pointerleave", conceal, { signal });
      if (surface !== stackElement) return;
      tabs.addEventListener("focusin", reveal);
      tabs.addEventListener("focusout", () => requestAnimationFrame(() => {
        if (!tabs.contains(document.activeElement)) conceal();
      }));
    }

    return {
      bindTabStripReveal, bindStackDrop, bindTabDrag,
      destroy() { destroyed = true; finishDrag(); },
    };
  }

  return Object.freeze({ createTabDrag, dependencies: DEPENDENCIES });
})(window);
