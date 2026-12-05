// Generated from the matching .mjs by build_portal_classic_scripts.py.
window.PortalManagementLayout ??= (function () {
  "use strict";



  // The panel's layout: the tabs, the stage with one pane per view, the
  // sections each pane holds, the permission system row on the schemes
  // pane, and the tabs the caller may open.

  const DEPENDENCIES = Object.freeze([
    "$", "allows", "me", "panelState", "portalAdmin", "root",
  ]);

  function createLayout(dependencies) {
    const missing = DEPENDENCIES.filter(name => dependencies?.[name] === undefined);
    if (missing.length) throw new Error(`PortalManagementLayout is missing: ${missing.join(", ")}`);
    const {
      $, allows, me, panelState, portalAdmin, root,
    } = dependencies;

    const entries = new Map();

    const tabs = root.querySelector(".managementTabs");
    const stage = root.querySelector(".managementStage");
    for (const view of ["users", "backend", "execution", "resource-types", "schemes", "entries", "paths", "network", "instances"]) {
      const pane = document.createElement("section");
      pane.className = "managementView"; pane.dataset.managementView = view;
      pane.setAttribute("role", "tabpanel");
      pane.id = `portal-management-panel-${view}`;
      pane.setAttribute("aria-labelledby", `portal-management-tab-${view}`);
      pane.hidden = view !== "users";
      const container = document.createElement("div");
      container.dataset.managementComponent = view;
      pane.append(container); stage.append(pane);
      entries.set(view, {pane, container, instance: null, promise: null, target: "", invalidation: null, syncing: false});
    }
    entries.get("users").pane.append(root.querySelector("[data-management-users]"));
    const executionSection = root.querySelector("[data-management-execution]");
    entries.get("execution").pane.append(executionSection);
    entries.get("paths").pane.append(root.querySelector("[data-management-paths]"));
    tabs.querySelector('[data-management-tab="users"]').hidden = allows.CreateUser !== true;
    tabs.querySelector('[data-management-tab="execution"]').hidden = !portalAdmin
      && !["GetExecutionSettings", "UpdateExecutionSettings"].some(name => allows[name] === true);
    tabs.querySelector('[data-management-tab="resource-types"]').hidden = allows.ListResourceTypes !== true;
    tabs.querySelector('[data-management-tab="backend"]').hidden = allows.ListProviders !== true && allows.ListProviderAccounts !== true && allows.RegisterProviderAccount !== true && allows.CreateModelApi !== true;
    tabs.querySelector('[data-management-tab="paths"]').hidden = me.access?.user_category !== "portal_admin";
    tabs.querySelector('[data-management-tab="network"]').hidden = !portalAdmin;
    tabs.querySelector('[data-management-tab="instances"]').hidden = !portalAdmin;

    return {
      entries, executionSection, tabs,
    };
  }

  return Object.freeze({ createLayout, dependencies: DEPENDENCIES });
})();
