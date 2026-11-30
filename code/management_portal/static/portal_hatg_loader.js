// Generated from the matching .mjs by build_portal_classic_scripts.py.
(() => {
  const PortalWorkbench = window.PortalWorkbench;

window.PortalHatgLoader ??= (function () {
  "use strict";


  const preparedModules = new Map();
  let assetsPromise = null;

  async function retry(operation) {
    try {
      return await operation();
    } catch {
      await new Promise(resolve => window.setTimeout(resolve, 250));
      return operation();
    }
  }

  function loadLegacy(src) {
    return retry(() => window.PortalUIPrimitives.loadAsset(src));
  }

  async function loadDeclaration(path) {
    const inline = document.getElementById("portalLazyEntries");
    const declaration = inline && JSON.parse(inline.textContent)[path];
    if (declaration) return declaration;
    // Standalone hosts can mount the same loader without a rendered import map.
    return retry(async () => {
      const response = await fetch(window.PortalUIPrimitives.staticAssetUrl(path), { credentials: "same-origin" });
      if (!response.ok) throw new Error(`无法加载 ${path}（HTTP ${response.status}）`);
      return response.json();
    });
  }

  function prepareModule(path) {
    if (!preparedModules.has(path)) {
      const url = window.PortalUIPrimitives.staticAssetUrl(path);
      const prepared = retry(async () => {
        const response = await fetch(url, { credentials: "same-origin" });
        if (!response.ok) throw new Error(`无法加载 ${path}（HTTP ${response.status}）`);
        await response.arrayBuffer();
      }).catch(error => {
        preparedModules.delete(path);
        throw new Error(`无法加载 ${path}`, { cause: error });
      });
      preparedModules.set(path, prepared);
    }
    return preparedModules.get(path);
  }

  async function loadModule(entry) {
    const declaration = document.getElementById("portalLazyModuleGraphs");
    const files = declaration ? JSON.parse(declaration.textContent)[entry] : null;
    await window.PortalTranslationLoader?.ensureSources(files || [entry]);
    // Resolve network failures before import(). Browsers retain failed module
    // imports for the life of the document, including failures in descendants.
    if (files) await Promise.all(files.map(prepareModule));
    return import(entry);
  }

  function loadAssets() {
    if (!assetsPromise) {
      assetsPromise = (async () => {
        const assets = await loadDeclaration("/static/portal_hatg_loader.entry.json");
        const { loadGraphVendor } = await import(assets.vendor);
        await retry(() => loadGraphVendor(window.PortalUIPrimitives.staticAssetUrl));
        await Promise.all(assets.styles.map(loadLegacy));
        const { PortalHatgPanel } = await loadModule(assets.entry);
        return PortalHatgPanel;
      })().catch(error => {
        assetsPromise = null;
        throw error;
      });
    }
    return assetsPromise;
  }

  function create(options = {}) {
    const root = options.root;
    let runtime = null;
    let runtimePromise = null;
    let destroyed = false;
    let active = false;
    const initialTarget = {
      lineageId: String(options.lineageId || "").trim(),
      residentId: String(options.residentId || "").trim(),
      programItemId: String(options.programItemId || "").trim(),
    };
    if (options.revealInGraph === true) {
      initialTarget.revealInGraph = true;
    }
    let pendingTarget = Object.values(initialTarget).some(Boolean) ? initialTarget : null;
    let targetRevision = pendingTarget ? 1 : 0;
    let appliedTargetRevision = -1;
    // The target application in flight, so an identical one can share it.
    let applyingTarget = null;
    let pendingContext = null;
    let restoredState = null;

    root.classList.add("portalHatgLazyMount");

    function renderState({ role, title, detail }) {
      const shell = document.createElement("div");
      shell.className = "lineageHatgEmpty";
      shell.setAttribute("role", role);
      const heading = document.createElement("strong");
      heading.textContent = title;
      const message = document.createElement("small");
      message.textContent = detail;
      shell.append(heading, message);
      root.replaceChildren(shell);
    }

    function renderLoading() {
      if (root.childElementCount || !active) return;
      renderState({
        role: "status",
        title: window.PortalI18n.t("正在加载 HATG"),
        detail: "图编辑能力仅在需要时载入。",
      });
    }

    function renderError(error) {
      if (destroyed) return;
      renderState({
        role: "alert",
        title: window.PortalI18n.t("HATG 加载失败"),
        detail: String(error?.message || error || "未知错误"),
      });
    }

    function targetIdentity(target = {}) {
      return `${String(target.lineageId || "").trim()}:${String(target.residentId || "").trim()}`;
    }

    function targetRequestsReveal(target = {}) {
      return target.revealInGraph === true;
    }

    function mergePendingTarget(next = {}) {
      const hasRevealHint = Object.prototype.hasOwnProperty.call(next, "revealInGraph");
      const hasProgramItem = Object.prototype.hasOwnProperty.call(next, "programItemId");
      const nextLineageId = String(next.lineageId || "").trim();
      const pendingLineageId = String(pendingTarget?.lineageId || "").trim();
      const preserveReveal = !hasRevealHint
        && pendingTarget
        && targetIdentity(pendingTarget) === targetIdentity(next)
        && targetRequestsReveal(pendingTarget);
      const merged = { ...next };
      if (targetRequestsReveal(next) || preserveReveal) merged.revealInGraph = true;
      if (hasProgramItem) {
        merged.programItemId = String(next.programItemId || "").trim();
      } else if (
        pendingTarget
        && pendingLineageId
        && pendingLineageId === nextLineageId
        && String(pendingTarget.programItemId || "").trim()
      ) {
        // A descriptor deep link is a one-shot target. Keep it through any
        // same-Lineage synchronization that happens while the lazy runtime is
        // loading, then consume it after the runtime applies it successfully.
        merged.programItemId = String(
          pendingTarget.programItemId || "",
        ).trim();
      }
      return merged;
    }

    function consumeRevealHint(revision) {
      if (revision !== targetRevision || !pendingTarget || !targetRequestsReveal(pendingTarget)) return;
      pendingTarget = { ...pendingTarget, revealInGraph: false };
    }

    function consumeProgramItemHint(revision) {
      if (
        revision !== targetRevision
        || !pendingTarget
        || !String(pendingTarget.programItemId || "").trim()
      ) return;
      pendingTarget = { ...pendingTarget };
      delete pendingTarget.programItemId;
    }

    async function applyPendingTarget(panel) {
      if (!panel) return null;
      await panel.ready;
      if (!active || !pendingTarget || appliedTargetRevision === targetRevision) {
        return pendingTarget ? { ...pendingTarget } : null;
      }
      const revision = targetRevision;
      const target = { ...pendingTarget };
      const key = targetApplicationKey(target);
      // The runtime start and the host page both apply the opening target; a
      // cold HATG read the same Lineage twice and dropped the first answer.
      let application = applyingTarget?.panel === panel && applyingTarget.key === key
        ? applyingTarget.promise
        : null;
      if (!application) {
        application = Promise.resolve(panel.setTarget?.(target));
        const entry = { panel, key, promise: application };
        applyingTarget = entry;
        application.finally(() => {
          if (applyingTarget === entry) applyingTarget = null;
        }).catch(() => {});
      }
      const result = await application;
      if (revision === targetRevision) appliedTargetRevision = revision;
      consumeRevealHint(revision);
      consumeProgramItemHint(revision);
      return result;
    }

    function targetApplicationKey(target = {}) {
      return JSON.stringify([
        String(target.lineageId || "").trim(),
        String(target.residentId || "").trim(),
        String(target.programItemId || "").trim(),
        target.revealInGraph === true,
      ]);
    }

    async function applyRuntimeState(panel) {
      if (!panel) return null;
      if (!active) {
        panel.hide?.();
        return panel;
      }
      panel.show?.();
      await applyPendingTarget(panel);
      return panel;
    }

    function ensureRuntime() {
      if (runtime) return Promise.resolve(runtime);
      if (!runtimePromise) {
        renderLoading();
        runtimePromise = loadAssets()
          .then(async module => {
            if (destroyed) return null;
            root.replaceChildren();
            const mountOptions = { ...options, root };
            mountOptions.onLocalTargetChange = next => {
              // Only an explicit runtime navigation supersedes the pending
              // target. A late location callback from an older load must not.
              pendingTarget = mergePendingTarget(next);
              targetRevision += 1;
            };
            for (const key of [
              "lineageId",
              "residentId",
              "programItemId",
              "revealInGraph",
            ]) delete mountOptions[key];
            runtime = module.mountHatgPanel(mountOptions);
            if (restoredState) runtime.restore?.(restoredState);
            if (pendingContext) await runtime.setContext?.(pendingContext);
            await applyRuntimeState(runtime);
            return runtime;
          })
          .catch(error => {
            runtimePromise = null;
            renderError(error);
            throw error;
          });
      }
      return runtimePromise;
    }

    const controller = Object.freeze({
      root,
      get ready() { return ensureRuntime().then(panel => panel?.ready); },
      getNavigationSequence() { return runtime?.getNavigationSequence?.() ?? 0; },
      setTarget(next = {}) {
        pendingTarget = mergePendingTarget(next);
        targetRevision += 1;
        if (!active) return Promise.resolve({ ...pendingTarget });
        if (runtime) return applyPendingTarget(runtime);
        return ensureRuntime().then(panel => panel?.snapshot?.() || { ...pendingTarget });
      },
      openResource(resource = {}) {
        const lineageId = String(resource.lineageId || "").trim();
        const residentId = String(resource.residentId || "").trim();
        if (!lineageId && !residentId) return Promise.resolve(controller.snapshot());
        const next = { lineageId, residentId };
        if (Object.prototype.hasOwnProperty.call(resource, "programItemId")) {
          next.programItemId = String(resource.programItemId || "").trim();
        }
        if (resource.revealInGraph === true) next.revealInGraph = true;
        return controller.setTarget(next);
      },
      suspendLineage(lineageId) {
        const suspendedId = String(lineageId || "").trim();
        if (!suspendedId) return null;
        const snapshot = controller.snapshot();
        if (String(snapshot.lineageId || "").trim() !== suspendedId) return null;
        const belongsToSuspendedLineage = target => String(
          target?.lineageId || "",
        ).trim() === suspendedId;
        if (belongsToSuspendedLineage(pendingTarget)) pendingTarget = null;
        if (belongsToSuspendedLineage(restoredState)) restoredState = null;
        targetRevision += 1;
        appliedTargetRevision = -1;
        runtime?.suspendLineage?.(suspendedId);
        return snapshot;
      },
      resumeLineage(snapshot = {}) {
        if (!String(snapshot.lineageId || "").trim()) {
          return Promise.resolve(controller.snapshot());
        }
        return controller.setTarget(snapshot);
      },
      applyLineageDeletion(lineageId) {
        const deletedId = String(lineageId || "").trim();
        if (!deletedId) return;
        const belongsToDeletedLineage = target => String(
          target?.lineageId || "",
        ).trim() === deletedId;
        if (belongsToDeletedLineage(pendingTarget)) {
          pendingTarget = null;
          targetRevision += 1;
          appliedTargetRevision = -1;
        }
        if (belongsToDeletedLineage(restoredState)) restoredState = null;
        runtime?.applyLineageDeletion?.(deletedId);
      },
      applyLineageMutation(lineage, options) {
        if (runtime) return runtime.applyLineageMutation?.(lineage, options) || Promise.resolve(false);
        if (!active) return Promise.resolve(false);
        return ensureRuntime().then(panel => panel?.applyLineageMutation?.(lineage, options) || false);
      },
      editLineage(next = {}) {
        return ensureRuntime().then(panel => panel?.editLineage?.(next));
      },
      createLineage(next = {}) {
        return ensureRuntime().then(panel => panel?.createLineage?.(next));
      },
      setContext(context = {}) {
        pendingContext = { ...context };
        if (!runtime && !active) return Promise.resolve({ ...pendingContext });
        return ensureRuntime().then(panel => panel?.setContext?.(context));
      },
      snapshot() {
        const snapshot = { ...(runtime?.snapshot?.() || restoredState || pendingTarget || {}) };
        delete snapshot.revealInGraph;
        return snapshot;
      },
      restore(snapshot = {}) {
        restoredState = { ...snapshot };
        pendingTarget = { ...snapshot };
        targetRevision += 1;
        appliedTargetRevision = -1;
        runtime?.restore?.(snapshot);
      },
      show() {
        active = true;
        root.hidden = false;
        if (runtime) void applyRuntimeState(runtime).catch(renderError);
        else void ensureRuntime().catch(() => {});
      },
      hide() {
        active = false;
        runtime?.hide?.();
        root.hidden = true;
      },
      destroy() {
        destroyed = true;
        runtime?.destroy?.();
        runtime = null;
        root.replaceChildren();
      },
    });
    return controller;
  }

  const panelPackage = {
    type: "hatg",
    version: 1,
    component: "PortalHatgLoader",
    presentation: { title: "HATG", icon: "network" },
    sizing: { minWidth: window.PortalUIPrimitives.panelSizing.conversationMinWidth, minHeight: 240 },
    instances: "multiple",
    capabilities: ["graph-edit", "graph-history", "selection", "snapshot", "restore"],
    behavior: { canHide: true, canCollapse: true, canMove: true, closable: true },
    context: { channels: ["lineage", "lineageId", "graphSelection", "inspectionTarget"] },
    commands: [{
      id: "open-lineage",
      title: window.PortalI18n.t("在 HATG 中打开 Lineage"),
      capability: "graph-edit",
      execute: ({ panel, args }) => panel.openResource(args?.resource || args || {}),
    }, {
      id: "edit-lineage",
      title: window.PortalI18n.t("编辑当前 Lineage"),
      capability: "graph-edit",
      execute: ({ panel, args }) => panel.editLineage(args || {}),
    }],
    persistence: { schemaVersion: 1 },
    create,
  };
  const loader = Object.freeze({ load: loadAssets, loadModule, loadLegacy, loadDeclaration, panelPackage });
  if (PortalWorkbench) {
    if (typeof PortalWorkbench.registerPanelPackage !== "function") {
      throw new Error("PortalHatgLoader requires the PortalWorkbench Panel Package registry.");
    }
    PortalWorkbench.registerPanelPackage(panelPackage);
  }
  return loader;
})();
})();
