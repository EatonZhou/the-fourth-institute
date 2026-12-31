export default (function (global) {
  "use strict";

  // Drawing the layout: stacks with their tabs and Panel frames, splits
  // with their resize handles, refreshing a drawn layout in place, the
  // topology that decides whether it can be refreshed, and activating a
  // tab.

  const DEPENDENCIES = Object.freeze([
    "announceChange", "bindSplitter", "bindTabStripReveal", "bindStackDrop",
    "bindTabDrag", "registerStack", "compactExtentForNode", "descriptors", "executeCommand",
    "expandPanel", "isLayoutLocked", "lastOpenTargetByType", "minimumForNode", "parkPanelFrame", "persist", "refreshPanelFrame",
    "render", "renderPanelFrame", "shellState", "splitChildMinimumCss", "splitResizePairs", "syncSeparatorAria",
  ]);

  function createLayoutView(dependencies) {
    const missing = DEPENDENCIES.filter(name => dependencies?.[name] === undefined);
    if (missing.length) throw new Error(`PortalWorkbenchLayoutView is missing: ${missing.join(", ")}`);
    const {
      announceChange, bindSplitter, bindTabStripReveal, bindStackDrop, bindTabDrag,
      registerStack, compactExtentForNode, descriptors, executeCommand, expandPanel, isLayoutLocked,
      lastOpenTargetByType, minimumForNode, parkPanelFrame, persist, refreshPanelFrame, render, renderPanelFrame, shellState,
      splitChildMinimumCss, splitResizePairs, syncSeparatorAria,
    } = dependencies;

    // A resize can move the selected tab out of view and change both
    // neighboring separator values without a Workbench render.
    const measureHandle = new WeakMap();
    const controls = global.ResizeObserver && new ResizeObserver(entries => {
      const splits = new Set();
      for (const { target } of entries) {
        if (!target.isConnected) continue;
        if (target.classList.contains("portalWorkbenchTabs")) {
          const tab = target.querySelector(".portalWorkbenchTab.is-active");
          if (tab) scrollTabIntoView(tab);
        } else {
          splits.add(target.parentElement);
        }
      }
      for (const split of splits) {
        for (const handle of split.children) measureHandle.get(handle)?.();
      }
    });

    function observeControls(layoutRoot) {
      if (!controls) return;
      controls.disconnect();
      if (!layoutRoot) return;
      for (const node of layoutRoot.querySelectorAll(".portalWorkbenchTabs, .portalWorkbenchSplitChild")) {
        if (node.closest(".portalWorkbenchCanvas") === layoutRoot.parentElement) controls.observe(node);
      }
    }

    function activatePanel(stack, panelId) {
      if (isLayoutLocked()) return;
      const descriptor = descriptors.get(String(panelId));
      if (!descriptor?.openSource) {
        shellState.activeOpenTargetPanelId = String(panelId);
        lastOpenTargetByType.set(descriptor.type, descriptor.id);
      }
      if (stack.activePanelId === panelId) {
        shellState.focusedStackId = stack.id;
        if (shellState.collapsed.has(panelId)) expandPanel(panelId);
        else persist();
        return;
      }
      stack.activePanelId = panelId;
      shellState.focusedStackId = stack.id;
      render("activate-panel");
    }

    // Position marks: one short bar per tab along the top edge, the active
    // one in the accent color. They tell how many Panels a collapsed tab
    // strip holds and which one is showing, without taking a row.
    function renderTabMarks(element, stack, displayedPanelId) {
      let marks = element.querySelector(":scope > .portalWorkbenchTabMarks");
      if (!marks) {
        marks = document.createElement("div");
        marks.className = "portalWorkbenchTabMarks";
        marks.setAttribute("aria-hidden", "true");
        element.append(marks);
      }
      marks.replaceChildren(...stack.children.map(child => {
        const mark = document.createElement("i");
        if (child.panelId === displayedPanelId) mark.className = "is-active";
        return mark;
      }));
    }

    function refreshTabTitle(tab, descriptor) {
      // Collapsed vertical strips hide the text, but keep an accessible name.
      if (tab.title !== descriptor.title || !tab.hasAttribute("aria-label")) {
        tab.title = descriptor.title;
        tab.setAttribute("aria-label", descriptor.title);
      }
      const label = tab.querySelector(":scope > span");
      if (label && label.textContent !== descriptor.title) label.textContent = descriptor.title;
      const close = tab.parentElement?.querySelector(":scope > .portalWorkbenchTabClose");
      if (close) {
        const title = window.PortalI18n.text`关闭 ${descriptor.title}`;
        if (close.title !== title) close.title = title;
        if (close.getAttribute("aria-label") !== title) close.setAttribute("aria-label", title);
      }
    }

    function revealSelectedTab(tab) {
      requestAnimationFrame(() => {
        if (tab.isConnected && tab.classList.contains("is-active")) scrollTabIntoView(tab);
      });
    }

    function scrollTabIntoView(tab) {
      const slot = tab.parentElement;
      const tabs = slot.parentElement;
      // Scroll only this strip, never its containing page or outer Workbench.
      if (tabs.scrollWidth <= tabs.clientWidth && tabs.scrollHeight <= tabs.clientHeight) return;
      const bounds = tabs.getBoundingClientRect();
      const rect = slot.getBoundingClientRect();
      if (!bounds.width || !bounds.height) return;
      const dx = Math.min(0, rect.left - bounds.left) || Math.max(0, rect.right - bounds.right);
      const dy = Math.min(0, rect.top - bounds.top) || Math.max(0, rect.bottom - bounds.bottom);
      if (dx) tabs.scrollLeft += dx * tabs.offsetWidth / bounds.width;
      if (dy) tabs.scrollTop += dy * tabs.offsetHeight / bounds.height;
    }

    function bindTabNavigation(tabs) {
      tabs.addEventListener("keydown", event => {
        if (event.defaultPrevented || event.ctrlKey || event.metaKey || event.altKey || event.shiftKey || isLayoutLocked()) return;
        const current = event.target.closest('[role="tab"]');
        if (!current) return;
        const vertical = tabs.getAttribute("aria-orientation") === "vertical";
        const items = [...tabs.querySelectorAll('[role="tab"]')];
        let index = items.indexOf(current);
        if (event.key === "Home") index = 0;
        else if (event.key === "End") index = items.length - 1;
        else if (event.key === (vertical ? "ArrowDown" : "ArrowRight")) index++;
        else if (event.key === (vertical ? "ArrowUp" : "ArrowLeft")) index--;
        else return;
        event.preventDefault();
        event.stopPropagation();
        const next = items[(index + items.length) % items.length];
        if (next === current) return;
        next.focus({ preventScroll: true });
        next.click();
      });
      tabs.addEventListener("wheel", event => {
        if (event.ctrlKey || event.shiftKey || event.deltaX || !event.deltaY || tabs.scrollWidth <= tabs.clientWidth) return;
        const unit = event.deltaMode === 1 ? 16 : event.deltaMode === 2 ? tabs.clientWidth : 1;
        const before = tabs.scrollLeft;
        tabs.scrollLeft += event.deltaY * unit;
        if (tabs.scrollLeft !== before) event.preventDefault();
      }, { passive: false });
    }

    function renderTabSlot(stack, descriptor, active) {
      const tabSlot = document.createElement("span");
      tabSlot.className = "portalWorkbenchTabSlot";
      const tab = document.createElement("button");
      tab.className = `portalWorkbenchTab${active ? " is-active" : ""}`;
      tab.type = "button";
      tab.dataset.portalWorkbenchTab = descriptor.id;
      tab.dataset.portalIcon = descriptor.icon;
      tab.setAttribute("role", "tab");
      tab.tabIndex = active ? 0 : -1;
      if (active && stack.children.length > 1) revealSelectedTab(tab);
      tab.setAttribute("aria-selected", String(active));
      const tabLabel = document.createElement("span");
      tab.append(tabLabel);
      tab.addEventListener("click", () => activatePanel(stack, descriptor.id));
      bindTabDrag(tab, descriptor.id);
      tabSlot.append(tab);
      if (descriptor.canHide) {
        const close = document.createElement("button");
        close.className = "portalWorkbenchTabClose";
        close.type = "button";
        close.dataset.portalIcon = "close";
        close.addEventListener("click", event => {
          event.stopPropagation();
          const tabs = tabSlot.parentElement;
          const canvas = tabs.closest(".portalWorkbenchCanvas");
          const restore = document.activeElement === close;
          executeCommand(`panel.${descriptor.id}.${descriptor.closable ? "close" : "toggle-visibility"}`, event, "panel-tab").then(() => {
            if (!restore || close.isConnected || !canvas?.isConnected || document.activeElement !== document.body) return;
            const group = tabs.isConnected ? tabs : canvas;
            const next = [...group.querySelectorAll('.portalWorkbenchTab.is-active')]
              .find(item => item.closest(".portalWorkbenchCanvas") === canvas);
            (next || canvas.querySelector(".portalWorkbenchEmptyActions button"))?.focus({ preventScroll: true });
          });
        });
        tabSlot.append(close);
      }
      refreshTabTitle(tab, descriptor);
      return tabSlot;
    }

    function renderStack(stack, parentOrientation = "") {
      const mobileMode = global.PortalResponsive?.isMobile?.() === true;
      const mobileOwnsStack = mobileMode
        && stack.children.some(child => child.panelId === shellState.mobileActivePanelId);
      const displayedPanelId = mobileOwnsStack ? shellState.mobileActivePanelId : stack.activePanelId;
      const activeCollapsed = !mobileOwnsStack && shellState.collapsed.has(String(displayedPanelId || ""));
      const element = document.createElement("section");
      element.className = `portalWorkbenchStack${activeCollapsed ? " is-collapsed" : ""}`;
      element.dataset.portalWorkbenchStack = stack.id;
      element.dataset.tabCount = String(stack.children.length);
      element.dataset.portalMobileActive = String(
        mobileOwnsStack,
      );
      if (activeCollapsed) element.dataset.collapseAxis = parentOrientation || "vertical";
      element.toggleAttribute("data-collapsed-to-rail", activeCollapsed && compactExtentForNode(stack, "x", shellState.collapsed, descriptors) === 0);
      element.toggleAttribute("data-flyout-open", element.hasAttribute("data-collapsed-to-rail")
        && Boolean(shellState.flyoutPanelId) && stack.children.some(child => child.panelId === shellState.flyoutPanelId));
      const tabs = document.createElement("div");
      tabs.className = "portalWorkbenchTabs";
      tabs.dataset.portalOverlayLayer = "sticky";
      tabs.setAttribute("role", "tablist");
      tabs.setAttribute("aria-orientation", element.dataset.collapseAxis === "horizontal" ? "vertical" : "horizontal");
      bindTabNavigation(tabs);
      const body = document.createElement("div");
      body.className = "portalWorkbenchStackBody";
      stack.children.forEach(child => {
        const descriptor = descriptors.get(child.panelId);
        if (!descriptor) return;
        const active = child.panelId === displayedPanelId;
        tabs.append(renderTabSlot(stack, descriptor, active));
        // A retained frame can live outside this stack, so hiding the stack
        // alone does not remove its document from the mobile focus order.
        const displayed = active && (!mobileMode || mobileOwnsStack);
        body.append(renderPanelFrame(descriptor, displayed, active && activeCollapsed));
      });
      element.append(tabs, body);
      renderTabMarks(element, stack, displayedPanelId);
      bindStackDrop(element, stack, tabs);
      registerStack(element, (surface, signal) => {
        surface.addEventListener("pointerdown", () => {
          shellState.focusedStackId = stack.id;
          const descriptor = descriptors.get(String(stack.activePanelId || ""));
          if (descriptor && !descriptor.openSource) {
            const changed = shellState.activeOpenTargetPanelId !== descriptor.id;
            shellState.activeOpenTargetPanelId = descriptor.id;
            lastOpenTargetByType.set(descriptor.type, descriptor.id);
            if (changed) persist();
          }
        }, { signal });
        bindTabStripReveal(element, tabs, surface, signal);
        bindStackDrop(element, stack, surface, signal);
      });
      return element;
    }

    // Only this tab changes membership. In particular, leave a live document
    // in a sibling panel attached to its original frame on older WebKit.
    function updateStackTab(canvas, stack, panelId) {
      const element = [...canvas.querySelectorAll(`[data-portal-workbench-stack="${CSS.escape(stack.id)}"]`)]
        .find(node => node.closest(".portalWorkbenchCanvas") === canvas);
      const tabs = element?.querySelector(":scope > .portalWorkbenchTabs");
      const body = element?.querySelector(":scope > .portalWorkbenchStackBody");
      if (!tabs || !body) return false;
      const key = CSS.escape(panelId);
      const frame = body.querySelector(`:scope > [data-portal-workbench-panel-slot="${key}"]`);
      const tab = tabs.querySelector(`[data-portal-workbench-tab="${key}"]`);
      const descriptor = descriptors.get(panelId);
      if (!stack.children.some(child => child.panelId === panelId)) {
        if (frame && !parkPanelFrame(frame, descriptor)) return false;
        tab?.parentElement.remove();
      } else if (!tab) {
        if (!descriptor) return false;
        if (!frame) renderPanelFrame(descriptor, false, false, body);
        tabs.append(renderTabSlot(stack, descriptor, false));
      }
      return true;
    }

    function refreshStack(element, stack, parentOrientation = "") {
      if (!element || element.dataset.portalWorkbenchStack !== stack.id) return false;
      const mobileMode = global.PortalResponsive?.isMobile?.() === true;
      const mobileOwnsStack = mobileMode
        && stack.children.some(child => child.panelId === shellState.mobileActivePanelId);
      const displayedPanelId = mobileOwnsStack ? shellState.mobileActivePanelId : stack.activePanelId;
      const activeCollapsed = !mobileOwnsStack && shellState.collapsed.has(String(displayedPanelId || ""));
      element.classList.toggle("is-collapsed", activeCollapsed);
      element.dataset.tabCount = String(stack.children.length);
      element.dataset.portalMobileActive = String(mobileOwnsStack);
      if (activeCollapsed) element.dataset.collapseAxis = parentOrientation || "vertical";
      else delete element.dataset.collapseAxis;
      element.toggleAttribute("data-collapsed-to-rail", activeCollapsed && compactExtentForNode(stack, "x", shellState.collapsed, descriptors) === 0);
      element.toggleAttribute("data-flyout-open", element.hasAttribute("data-collapsed-to-rail")
        && Boolean(shellState.flyoutPanelId) && stack.children.some(child => child.panelId === shellState.flyoutPanelId));
      const tabs = element.querySelector(":scope > .portalWorkbenchTabs");
      const body = element.querySelector(":scope > .portalWorkbenchStackBody");
      if (!tabs || !body) return false;
      tabs.setAttribute("aria-orientation", element.dataset.collapseAxis === "horizontal" ? "vertical" : "horizontal");
      for (const child of stack.children) {
        const descriptor = descriptors.get(child.panelId);
        if (!descriptor) return false;
        const active = child.panelId === displayedPanelId;
        const tab = tabs.querySelector(`[data-portal-workbench-tab="${CSS.escape(descriptor.id)}"]`);
        const frame = body.querySelector(`:scope > [data-portal-workbench-panel-slot="${CSS.escape(descriptor.id)}"]`);
        const displayed = active && (!mobileMode || mobileOwnsStack);
        if (!tab || !refreshPanelFrame(frame, descriptor, displayed, active && activeCollapsed)) return false;
        if (active && !tab.classList.contains("is-active")) revealSelectedTab(tab);
        tab.tabIndex = active ? 0 : -1;
        tab.classList.toggle("is-active", active);
        tab.dataset.portalIcon = descriptor.icon;
        tab.setAttribute("aria-selected", String(active));
        refreshTabTitle(tab, descriptor);
      }
      renderTabMarks(element, stack, displayedPanelId);
      return true;
    }

    // Model weights are ratios, whereas CSS leaves free space unused when
    // flex-grow sums to less than one. Normalize the visible siblings only;
    // keep stored weights intact so collapsed panels restore their proportion.
    function splitGrowFactors(split) {
      const axis = split.orientation === "vertical" ? "y" : "x";
      const weights = split.children.map((child, index) => (
        compactExtentForNode(child, axis, shellState.collapsed, descriptors) === null
          ? Number(split.weights?.[index]) || 1 : 0
      ));
      const largest = Math.max(...weights) || 1;
      return weights.map(weight => weight / largest);
    }

    function bindSplitHandle(handle, split, index) {
      const axis = split.orientation === "vertical" ? "y" : "x";
      const pair = () => splitResizePairs(split, descriptors, shellState.collapsed).find(item => item.before === index);
      const disabled = () => isLayoutLocked() || !pair();
      const bounds = (total, start) => {
        // Tab activation refreshes the existing split and handle. Its visible
        // panels (and their minimum sizes) can differ from the initial render.
        const beforeMinimum = minimumForNode(split.children[index], axis, descriptors, shellState.collapsed);
        const afterMinimum = minimumForNode(split.children[start.afterIndex], axis, descriptors, shellState.collapsed);
        const usable = Math.max(2, Number(total) || 2);
        const minimum = Math.min(beforeMinimum, usable / 2);
        const afterFloor = Math.min(afterMinimum, usable - minimum);
        return { minimum, maximum: Math.max(minimum, usable - afterFloor) };
      };
      const readSizes = () => {
        const children = [...handle.parentElement.children].filter(element => element.classList.contains("portalWorkbenchSplitChild"));
        const sizes = children.map(element => element.getBoundingClientRect()[axis === "x" ? "width" : "height"]);
        const afterIndex = pair()?.after ?? index + 1;
        return {
          before: sizes[index],
          after: sizes[afterIndex],
          afterIndex,
          children,
          sizes,
        };
      };
      const applySizes = (beforeSize, afterSize, start) => {
        if (isLayoutLocked()) return;
        const sizes = start.sizes.slice();
        sizes[index] = beforeSize;
        sizes[start.afterIndex] = afterSize;
        const edges = axis === "x" ? ["Left", "Right"] : ["Top", "Bottom"];
        const expanded = split.children.map((child, childIndex) => childIndex)
          .filter(childIndex => compactExtentForNode(split.children[childIndex], axis, shellState.collapsed, descriptors) === null);
        const weight = expanded.reduce((sum, childIndex) => sum + split.weights[childIndex], 0);
        expanded.forEach(childIndex => {
          const style = getComputedStyle(start.children[childIndex]);
          sizes[childIndex] = Math.max(1, sizes[childIndex] - edges.reduce((sum, edge) => (
            sum + (parseFloat(style[`padding${edge}`]) || 0) + (parseFloat(style[`border${edge}Width`]) || 0)
          ), 0));
        });
        const total = expanded.reduce((sum, childIndex) => sum + sizes[childIndex], 0);
        expanded.forEach(childIndex => {
          split.weights[childIndex] = weight * sizes[childIndex] / total;
        });
        const growFactors = splitGrowFactors(split);
        expanded.forEach(childIndex => {
          start.children[childIndex].style.flexGrow = String(growFactors[childIndex]);
        });
      };
      const valueText = value => `${Math.round(value || 0)} 像素`;
      measureHandle.set(handle, () => {
        if (handle.hidden || !handle.getClientRects().length) return;
        const sizes = readSizes();
        const range = bounds(sizes.before + sizes.after, sizes);
        syncSeparatorAria(handle, { min: range.minimum, max: range.maximum, readValue: sizes.before, valueText });
      });
      bindSplitter({
        handle, axis, disabled,
        bodyClass: axis === "x" ? "resizingWorkbenchPane" : "resizingWorkbenchRow",
        readContext: readSizes,
        readSize: (_event, sizes = readSizes()) => sizes.before,
        range: (sizes = readSizes()) => bounds(sizes.before + sizes.after, sizes),
        applySize(before, {event, start}) {
          const sizes = start.context;
          applySizes(before, sizes.before + sizes.after - before, sizes);
          if (event.type !== "keydown") announceChange("resize-live");
        },
        onDone: () => { persist(); announceChange("resize"); },
        valueText,
      });
    }

    function renderSplit(split) {
      const element = document.createElement("div");
      element.className = "portalWorkbenchSplit";
      element.dataset.orientation = split.orientation;
      element.dataset.portalWorkbenchSplit = split.id;
      const growFactors = splitGrowFactors(split);
      const children = split.children.map((child, index) => {
        const childElement = renderNode(child, split.orientation);
        childElement.classList.add("portalWorkbenchSplitChild");
        const axis = split.orientation === "vertical" ? "y" : "x";
        const compactExtent = compactExtentForNode(child, axis, shellState.collapsed, descriptors);
        const childCompact = compactExtent !== null;
        childElement.style.flexGrow = String(growFactors[index]);
        childElement.style.flexShrink = childCompact ? "0" : "1";
        childElement.style.flexBasis = childCompact
          ? `${compactExtent}px`
          : "0px";
        if (split.orientation === "horizontal") {
          childElement.style.minWidth = splitChildMinimumCss(split, child, index, descriptors, shellState.collapsed);
        } else {
          childElement.style.minHeight = splitChildMinimumCss(split, child, index, descriptors, shellState.collapsed);
        }
        element.append(childElement);
        return childElement;
      });
      const resizeBefore = new Set(splitResizePairs(split, descriptors, shellState.collapsed).map(pair => pair.before));
      for (let index = children.length - 2; index >= 0; index -= 1) {
        const handle = document.createElement("div");
        handle.className = "portalWorkbenchSplitHandle";
        handle.dataset.orientation = split.orientation;
        handle.setAttribute("aria-label", window.PortalI18n.t("调整工作区面板大小"));
        handle.hidden = !resizeBefore.has(index);
        children[index].after(handle);
        bindSplitHandle(handle, split, index);
      }
      return element;
    }

    function refreshSplit(element, split) {
      if (!element || element.dataset.portalWorkbenchSplit !== split.id) return false;
      element.dataset.orientation = split.orientation;
      const children = [...element.querySelectorAll(":scope > .portalWorkbenchSplitChild")];
      const handles = [...element.querySelectorAll(":scope > .portalWorkbenchSplitHandle")];
      if (children.length !== split.children.length || handles.length !== Math.max(0, children.length - 1)) return false;
      const growFactors = splitGrowFactors(split);
      for (let index = 0; index < split.children.length; index += 1) {
        const child = split.children[index];
        const childElement = children[index];
        const axis = split.orientation === "vertical" ? "y" : "x";
        const compactExtent = compactExtentForNode(child, axis, shellState.collapsed, descriptors);
        const childCompact = compactExtent !== null;
        childElement.style.flexGrow = String(growFactors[index]);
        childElement.style.flexShrink = childCompact ? "0" : "1";
        childElement.style.flexBasis = childCompact
          ? `${compactExtent}px`
          : "0px";
        if (split.orientation === "horizontal") {
          childElement.style.minWidth = splitChildMinimumCss(split, child, index, descriptors, shellState.collapsed);
          childElement.style.removeProperty("min-height");
        } else {
          childElement.style.minHeight = splitChildMinimumCss(split, child, index, descriptors, shellState.collapsed);
          childElement.style.removeProperty("min-width");
        }
        if (!refreshNode(childElement, child, split.orientation)) return false;
      }
      const resizeBefore = new Set(splitResizePairs(split, descriptors, shellState.collapsed).map(pair => pair.before));
      handles.forEach((handle, index) => {
        handle.dataset.orientation = split.orientation;
        handle.hidden = !resizeBefore.has(index);
      });
      return true;
    }

    function stackForPanelNode(node) {
      return {
        type: "stack",
        id: `${node.id}-stack`,
        activePanelId: node.panelId,
        children: [node],
      };
    }

    function renderNode(node, parentOrientation = "") {
      if (node.type === "stack") return renderStack(node, parentOrientation);
      if (node.type === "split") return renderSplit(node);
      return renderStack(stackForPanelNode(node), parentOrientation);
    }

    function refreshNode(element, node, parentOrientation = "") {
      if (node.type === "stack") return refreshStack(element, node, parentOrientation);
      if (node.type === "split") return refreshSplit(element, node);
      return refreshStack(element, stackForPanelNode(node), parentOrientation);
    }

    function topologyOf(node) {
      if (!node) return null;
      if (node.type === "panel") return ["panel", node.id, node.panelId];
      return [
        node.type,
        node.id,
        node.type === "split" ? node.orientation : "",
        (node.children || []).map(topologyOf),
      ];
    }

    return {
      observeControls, refreshNode, refreshTabTitle, renderNode, topologyOf, updateStackTab,
    };
  }

  return Object.freeze({ createLayoutView, dependencies: DEPENDENCIES });
})(window);
