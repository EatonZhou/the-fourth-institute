// Generated from the matching .mjs by build_portal_classic_scripts.py.
window.PortalWorkbenchLayoutModel ??= (function (global) {
  "use strict";

  // The layout state: the Panel descriptors (with the editors the stored
  // state reopens), presets, saved workspaces and remembered placements, the
  // layout model with its hidden and collapsed Panels, the focused stack,
  // open targets and workspace name, and switching to the stored layout of
  // another signed-in user.

  const DEPENDENCIES = Object.freeze([
    "SCHEMA_VERSION", "clone", "collectPanelIds", "defaultWorkbenchStore", "descriptorOf", "id",
    "layoutLockSynchronizers", "normalizeLayout", "normalizeNode", "options", "panelPackages", "persist",
    "readStoredState", "render", "restorePanelState", "root", "runtimeContext", "shellState", "stackNode", "stored",
  ]);

  const isRecord = value => !!value && typeof value === "object" && !Array.isArray(value);

  function hasLayoutShape(node, depth = 0) {
    if (!isRecord(node) || depth > 64) return false;
    if (node.type === "panel") return typeof node.panelId === "string" && !!node.panelId;
    return (node.type === "stack" || node.type === "split")
      && Array.isArray(node.children) && node.children.every(child => hasLayoutShape(child, depth + 1));
  }

  function hasPreviewTabsShape(panelState) {
    const tabs = panelState?.value?.documentTabs;
    if (panelState?.packageType !== "preview" || tabs === undefined) return true;
    const validate = global.PortalDocumentTabsPersistence?.hasPersistenceShape;
    return Array.isArray(tabs) && tabs.every(snapshot => validate?.(snapshot) === true);
  }

  function hasStateShape(state) {
    return isRecord(state) && Object.hasOwn(state, "layout")
      && (state.layout === null || hasLayoutShape(state.layout))
      && ["panelIds", "hidden", "collapsed"].every(key => state[key] === undefined
        || (Array.isArray(state[key]) && state[key].every(value => typeof value === "string")))
      && (state.openEditors === undefined || (Array.isArray(state.openEditors)
        && state.openEditors.every(spec => typeof spec?.id === "string" && typeof spec.type === "string")))
      && ["savedWorkspaces", "placements", "panelStates"].every(key => state[key] === undefined || isRecord(state[key]))
      && Object.values(state.panelStates || {}).every(hasPreviewTabsShape);
  }

  function createLayoutModel(dependencies) {
    const missing = DEPENDENCIES.filter(name => dependencies?.[name] === undefined);
    if (missing.length) throw new Error(`PortalWorkbenchLayoutModel is missing: ${missing.join(", ")}`);
    const {
      SCHEMA_VERSION, clone, collectPanelIds, defaultWorkbenchStore, descriptorOf, id, layoutLockSynchronizers,
      normalizeLayout, normalizeNode, options, panelPackages, persist, readStoredState, render, restorePanelState,
      root, runtimeContext, shellState, stackNode, stored,
    } = dependencies;

    function hasStoredBytes(state) {
      if (!options.store && shellState.storageUser) {
        const key = global.PortalWorkbench?.storage?.userStorageKey?.("workbench", id, shellState.storageUser);
        if (key && global.PortalState?.storage?.readText?.(key, null) != null) return true;
      }
      return !isRecord(state) || Object.keys(state).length > 0;
    }

    function protectStore() {
      const store = shellState.storage;
      shellState.storage = Object.freeze({
        ...store,
        write: () => store.read(),
        replace: () => store.read(),
      });
    }

    const restoredLayout = hasStateShape(stored);
    if (restoredLayout) {
      shellState.layoutLocked = stored.layoutLocked === true;
    } else if (hasStoredBytes(stored)) {
      protectStore();
    }
    const initial = restoredLayout ? stored : {};

    const rawPanels = Array.isArray(options.initialEditors) ? options.initialEditors.slice() : [];
    const singletonTypes = new Set(rawPanels
      .filter(panel => panel?.singleton === true || panelPackages.get(String(panel?.type || ""))?.instances === "single")
      .map(panel => String(panel.type || ""))
      .filter(Boolean));
    if (restoredLayout && Array.isArray(initial.openEditors)) {
      initial.openEditors.forEach(spec => {
        if (singletonTypes.has(String(spec?.type || ""))) return;
        const restored = options.restorePanel?.(clone(spec));
        if (restored) {
          const panel = {
            ...restored,
            id: String(spec.id || restored.id || ""),
            // Packages may persist their target in a different snapshot field.
            // Keep the saved locator across later layout saves and reloads.
            binding: clone(restored.binding || spec.binding || null),
            closable: true,
            restoreOnReload: true,
          };
          // A default instance can also persist its current resource. Restore
          // its descriptor before constructing runtimes, once per instance ID.
          const index = rawPanels.findIndex(raw => String(raw.id) === panel.id);
          if (index < 0) rawPanels.push(panel);
          else rawPanels[index] = panel;
        }
      });
    }
    const descriptors = new Map(rawPanels.map(raw => {
      const descriptor = descriptorOf(raw, root, id, runtimeContext);
      return [descriptor.id, descriptor];
    }));
    if (!descriptors.size) throw new TypeError(`PortalWorkbench ${id} requires at least one panel.`);
    const panelIds = new Set(descriptors.keys());
    function hasUnknownPanels(state, depth = 0) {
      if (!hasStateShape(state) || depth > 64) return true;
      const referenced = [...collectPanelIds(state.layout), ...(state.hidden || []), ...(state.collapsed || [])];
      return referenced.some(panelId => !panelIds.has(panelId))
        || Object.values(state.savedWorkspaces || {}).some(value => hasUnknownPanels(value, depth + 1));
    }
    // An unavailable Panel is not permission to overwrite its saved state.
    // The current reader renders known Panels; explicit maintenance owns any
    // conversion of the stored record, outside normal page loading.
    if (restoredLayout && hasUnknownPanels(initial)) protectStore();
    const requiredIds = new Set([...descriptors.values()].filter(item => item.required).map(item => item.id));
    const factoryPresets = new Map((options.presets || []).map(preset => [String(preset.id), {
      id: String(preset.id),
      name: String(preset.name || preset.id),
      layout: clone(preset.layout),
      hidden: [...new Set((preset.hidden || []).map(String))],
    }]));
    const defaultPreset = factoryPresets.get(String(options.defaultPreset || "")) || factoryPresets.values().next().value;
    const defaultLayout = clone(options.defaultLayout || defaultPreset?.layout || stackNode([...panelIds]));
    function storedPanelIds(state) {
      const known = new Set([...(state.panelIds || []), ...(state.collapsed || [])]);
      for (const descriptor of descriptors.values()) {
        if (descriptor.defaultHidden && !known.has(descriptor.id)) {
          collectPanelIds(state.layout).forEach(panelId => known.add(panelId));
          break;
        }
      }
      return known;
    }
    const savedWorkspaces = restoredLayout && initial.savedWorkspaces
      ? { ...initial.savedWorkspaces }
      : {};
    const placements = restoredLayout && initial.placements
      ? { ...initial.placements }
      : {};
    function hiddenPanelsForLayout(hiddenIds, knownPanelIds) {
      const result = new Set(hiddenIds);
      const known = new Set(knownPanelIds);
      descriptors.forEach(descriptor => {
        if (descriptor.defaultHidden && !known.has(descriptor.id)) result.add(descriptor.id);
      });
      requiredIds.forEach(panelId => result.delete(panelId));
      return result;
    }
    shellState.hidden = hiddenPanelsForLayout(
      restoredLayout
        ? (initial.hidden || [])
        : (defaultPreset?.hidden || []),
      restoredLayout ? storedPanelIds(initial) : [],
    );
    shellState.collapsed = new Set(
      restoredLayout
        ? (initial.collapsed || []).filter(panelId => panelIds.has(String(panelId)))
        : [],
    );
    [...shellState.hidden].forEach(panelId => shellState.collapsed.delete(String(panelId)));
    const visiblePanelIds = () => new Set([...panelIds].filter(panelId => !shellState.hidden.has(panelId)));
    shellState.model = normalizeLayout(
      restoredLayout ? initial.layout : (defaultPreset?.layout || defaultLayout),
      visiblePanelIds(),
    );

    shellState.activeOpenTargetPanelId = descriptors.has(String(initial.activeOpenTargetPanelId || ""))
      ? String(initial.activeOpenTargetPanelId)
      : (collectPanelIds(shellState.model).find(panelId => !descriptors.get(panelId)?.openSource) || "");
    shellState.mobileActivePanelId = String(
      options.mobilePrimaryPanelId
      || [...descriptors.values()].find(descriptor => descriptor.mobilePrimary)?.id
      || shellState.activeOpenTargetPanelId
      || collectPanelIds(shellState.model)[0]
      || "",
    );
    const lastOpenTargetByType = new Map();
    shellState.activeWorkspaceName = String(initial.activeWorkspaceName || defaultPreset?.name || options.label || "工作区");

    function restoreIdentityLayout() {
      const user = global.PortalIdentity?.username?.() || "";
      if (shellState.destroyed || options.store || user === shellState.storageUser) return;
      const previousUser = shellState.storageUser;
      shellState.storageUser = user;
      shellState.storage = defaultWorkbenchStore(id, user);
      const raw = shellState.storage.read();
      const present = hasStoredBytes(raw);
      const unreadable = present && !hasStateShape(raw);
      if (unreadable) protectStore();
      const saved = unreadable ? raw : readStoredState();
      if (!present && !previousUser) {
        persist();
        return;
      }
      const validLayout = hasStateShape(saved);
      const state = validLayout ? {...saved, schemaVersion: SCHEMA_VERSION} : {};
      if (validLayout && hasUnknownPanels(state)) protectStore();
      shellState.layoutLocked = state.layoutLocked === true;
      for (const record of [placements, savedWorkspaces]) {
        Object.keys(record).forEach(key => delete record[key]);
      }
      Object.assign(placements, state.placements || {});
      Object.assign(savedWorkspaces, state.savedWorkspaces || {});
      shellState.hidden = hiddenPanelsForLayout(state.hidden || (validLayout ? [] : defaultPreset?.hidden || []), storedPanelIds(state));
      shellState.collapsed = new Set(state.collapsed || []);
      shellState.model = normalizeNode(state.layout || defaultPreset?.layout || defaultLayout, visiblePanelIds());
      shellState.activeWorkspaceName = state.activeWorkspaceName || defaultPreset?.name || options.label || "工作区";
      shellState.activeOpenTargetPanelId = state.activeOpenTargetPanelId || "";
      descriptors.forEach(descriptor => restorePanelState(descriptor, state));
      normalizeCurrent();
      render("restore-identity");
      layoutLockSynchronizers.forEach(sync => sync());
    }

    function normalizeCurrent() {
      shellState.model = normalizeLayout(shellState.model, visiblePanelIds());
    }

    return {
      defaultLayout, defaultPreset, descriptors, factoryPresets, hiddenPanelsForLayout, lastOpenTargetByType,
      normalizeCurrent, panelIds, placements, restoreIdentityLayout, savedWorkspaces,
    };
  }

  return Object.freeze({ createLayoutModel, hasStateShape, dependencies: DEPENDENCIES });
})(window);
