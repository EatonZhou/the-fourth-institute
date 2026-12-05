// Generated from the matching .mjs by build_portal_classic_scripts.py.
window.PortalWorkbenchActivityRailViews ??= (function (global) {
  "use strict";

  // The views of an activity rail: their buttons in the user's order,
  // selecting a view, reordering views by dragging and keeping the order in
  // the rail's store.

  const DEPENDENCIES = Object.freeze([
    "escapeHtml", "itemsAction", "options", "railState", "renderItems", "root", "storage",
  ]);

  function createActivityRailViews(dependencies) {
    const missing = DEPENDENCIES.filter(name => dependencies?.[name] === undefined);
    if (missing.length) throw new Error(`PortalWorkbenchActivityRailViews is missing: ${missing.join(", ")}`);
    const {
      escapeHtml, itemsAction, options, railState, renderItems, root, storage,
    } = dependencies;

    const normalizeOrder = value => {
      const byId = new Map(railState.views.map(view => [String(view.id), view]));
      const seen = new Set();
      return [...(Array.isArray(value) ? value : []), ...railState.views.map(view => String(view.id))]
        .filter(id => byId.has(id) && !seen.has(id) && seen.add(id))
        .map(String);
    };
    const orderedViews = () => {
      const byId = new Map(railState.views.map(view => [String(view.id), view]));
      return normalizeOrder(railState.order).map(viewId => byId.get(viewId));
    };
    const setActiveView = value => {
      const next = String(value || "");
      if (railState.activeView === next) return railState.controller;
      railState.activeView = next;
      // Hovering a view can open its flyout. Keep the hovered button and
      // the neighboring pin mounted while the host synchronizes selection.
      for (const button of root.querySelectorAll("[data-activity-view]")) {
        const active = button.dataset.activityView === next;
        button.classList.toggle("active", active);
        if (button.getAttribute("aria-pressed") !== String(active)) {
          button.setAttribute("aria-pressed", String(active));
        }
      }
      return railState.controller;
    };
    const persistOrder = () => {
      railState.order = normalizeOrder(railState.order);
      storage?.replace?.({ order: railState.order.slice() });
      options.onViewOrderChange?.(railState.order.slice(), railState.controller);
    };

    // A rail whose page slides its panel out on hover offers a pin between
    // two rules: pinned keeps the panel docked, unpinned slides it out.
    const pinHtml = () => {
      if (!options.pin) return "";
      const pinned = railState.pinned === true;
      const label = pinned ? options.pin.pinnedLabel : options.pin.unpinnedLabel;
      return `<div class="portalActivityRailPin"><button class="portalActivityRailPinButton" type="button" data-activity-pin data-portal-icon="pin" aria-pressed="${pinned ? "true" : "false"}" aria-label="${escapeHtml(label)}" title="${escapeHtml(label)}"></button></div>`;
    };

    const render = () => {
      root.innerHTML = window.PortalI18n.html`${orderedViews().map(view => {
        const id = String(view.id || "");
        return window.PortalI18n.html`<button class="portalActivityRailView ${id === railState.activeView ? "active" : ""}" data-portal-icon="${escapeHtml(view.icon || "window")}" type="button" data-activity-view="${escapeHtml(id)}" data-side-view="${escapeHtml(id)}" aria-label="${escapeHtml(view.label || id)}" title="${escapeHtml(view.title || view.label || id)}" aria-pressed="${id === railState.activeView ? "true" : "false"}" draggable="true"></button>`;
      }).join("")}${pinHtml()}<div class="portalActivityRailItems" ${options.itemsId ? `id="${escapeHtml(options.itemsId)}"` : ""} data-activity-rail-items aria-label="${escapeHtml(options.itemsLabel || window.PortalI18n.t("Recent sessions"))}" hidden></div>${itemsAction ? window.PortalI18n.html`<button class="portalActivityRailItemsAction" type="button" data-activity-items-action data-portal-icon="${escapeHtml(itemsAction.icon || "trash")}" aria-label="${escapeHtml(itemsAction.label || window.PortalI18n.t("Clear recent items"))}" title="${escapeHtml(itemsAction.title || itemsAction.label || window.PortalI18n.t("Clear recent items"))}" hidden></button>` : ""}`;
      root.querySelectorAll("[data-activity-view]").forEach(button => {
        button.addEventListener("click", () => {
          // A click on the current view is a toggle request: pages whose
          // rail owns a collapsible panel close it, others reselect the view.
          const view = String(button.dataset.activityView || "");
          const repeated = view === railState.activeView;
          setActiveView(view);
          options.onViewSelect?.(view, railState.controller, { repeated });
        });
        // Mouse hover announces the view; touch and pen keep click only.
        button.addEventListener("pointerenter", event => {
          if (event.pointerType && event.pointerType !== "mouse") return;
          options.onViewHover?.(String(button.dataset.activityView || ""), railState.controller);
        });
        button.addEventListener("pointerleave", event => {
          if (event.pointerType && event.pointerType !== "mouse") return;
          options.onViewLeave?.(String(button.dataset.activityView || ""), railState.controller);
        });
        button.addEventListener("dragstart", event => {
          event.dataTransfer?.setData("application/x-portal-activity-view", button.dataset.activityView || "");
          button.classList.add("activityDragging");
        });
        button.addEventListener("dragover", event => event.preventDefault());
        button.addEventListener("drop", event => {
          event.preventDefault();
          const source = event.dataTransfer?.getData("application/x-portal-activity-view") || "";
          const target = button.dataset.activityView || "";
          if (!source || source === target) return;
          const next = orderedViews().map(view => String(view.id)).filter(id => id !== source);
          next.splice(Math.max(0, next.indexOf(target)), 0, source);
          railState.order = next;
          persistOrder();
          railState.controller.render();
        });
        button.addEventListener("dragend", () => button.classList.remove("activityDragging"));
      });
      root.querySelector("[data-activity-pin]")?.addEventListener("click", () => {
        railState.pinned = railState.pinned !== true;
        railState.controller.render();
        options.onPinChange?.(railState.pinned, railState.controller);
      });
      root.querySelector("[data-activity-items-action]")?.addEventListener("click", () => {
        options.onItemsAction?.(railState.controller);
      });
      renderItems();
      return railState.controller;
    };

    return {
      normalizeOrder, persistOrder, render, setActiveView,
    };
  }

  return Object.freeze({ createActivityRailViews, dependencies: DEPENDENCIES });
})(window);
