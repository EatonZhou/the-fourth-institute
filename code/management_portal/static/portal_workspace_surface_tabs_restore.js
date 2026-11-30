// Generated from the matching .mjs by build_portal_classic_scripts.py.
window.PortalWorkspaceSurfaceTabsRestore ??= (() => {
  "use strict";

  // Restoring a persisted tab set (a newer restore or open supersedes it),
  // reporting the documents that could not be restored, and destroying the
  // tab set.

  const DEPENDENCIES = Object.freeze([
    "activate", "documentTabsState", "documents", "notify", "open", "options", "orderedDocuments", "pendingSessions",
    "render", "restoreToken", "snapshot",
  ]);

  function hasPersistenceShape(persisted) {
    const records = persisted?.documents;
    return Array.isArray(records)
      && (persisted.activeKey === undefined || typeof persisted.activeKey === "string")
      && records.every(record => typeof record?.key === "string" && record.key.trim()
        && record.value && typeof record.value === "object" && !Array.isArray(record.value)
        && (record.pinned === undefined || typeof record.pinned === "boolean"))
      && new Set(records.map(record => record.key)).size === records.length;
  }

  function createTabsRestore(dependencies) {
    const missing = DEPENDENCIES.filter(name => dependencies?.[name] === undefined);
    if (missing.length) throw new Error(`PortalWorkspaceSurfaceTabsRestore is missing: ${missing.join(", ")}`);
    const {
      activate, documentTabsState, documents, notify, open, options, orderedDocuments, pendingSessions, render,
      restoreToken, snapshot,
    } = dependencies;

    const reportRestoreError = (error, record) => {
      if (typeof options.onError === "function") {
        options.onError(error, { reason: "restore", record });
        return;
      }
      console.error(window.PortalI18n.t("Preview tab restore failed"), error);
    };
    const restorePersistence = async (persisted = {}) => {
      if (!hasPersistenceShape(persisted)) {
        reportRestoreError(new Error(window.PortalI18n.t("Preview tab restore failed")), persisted);
        return snapshot();
      }
      const records = persisted.documents;
      const sequence = ++documentTabsState.restoreSequence;
      const restoreErrors = [];
      documentTabsState.restoringSequence = sequence;
      // Resolve locators before replacing current tabs. A historical record
      // that this surface cannot translate must not emit an empty save.
      const requests = new Map();
      for (const record of records) {
        try {
          const request = await options.restoreDocument?.(record.value, record);
          if (sequence !== documentTabsState.restoreSequence) return snapshot();
          const key = String(request?.key || record.key).trim();
          if (!request || typeof request !== "object" || Array.isArray(request) || !key || requests.has(key)) {
            throw new Error(window.PortalI18n.t("Preview tab restore failed"));
          }
          requests.set(key, {request, record});
        } catch (error) {
          if (sequence === documentTabsState.restoreSequence) {
            documentTabsState.restoringSequence = 0;
            reportRestoreError(error, record);
          }
          return snapshot();
        }
      }
      orderedDocuments().forEach(documentState => documentState.session?.destroy?.());
      documents.clear();
      documentTabsState.tabs = [];
      documentTabsState.activeKey = "";
      for (const [key, {request, record}] of requests) {
        if (sequence !== documentTabsState.restoreSequence) return snapshot();
        try {
          const result = await open({
            ...request,
            key,
            pinned: record.pinned === true,
            __portalPreviewRestoreToken: restoreToken,
          });
          if (result?.error) {
            throw result.error instanceof Error
              ? result.error
              : new Error(String(result.error || "Preview tab restore failed"));
          }
        } catch (error) {
          const partial = documents.get(key);
          partial?.session?.destroy?.();
          documents.delete(key);
          documentTabsState.tabs = documentTabsState.tabs.filter(item => item !== key);
          if (documentTabsState.activeKey === key) documentTabsState.activeKey = "";
          reportRestoreError(error, record);
          restoreErrors.push({ error, record });
        }
        if (sequence !== documentTabsState.restoreSequence) return snapshot();
      }
      const restoredActiveKey = String(persisted.activeKey || "");
      documentTabsState.restoringSequence = 0;
      if (documents.has(restoredActiveKey)) {
        activate(restoredActiveKey, { reason: "restore" });
      } else if (documentTabsState.tabs.length) {
        activate(documentTabsState.tabs.at(-1), { reason: "restore-fallback" });
      } else {
        notify("restore-empty");
        options.onEmpty?.({ reason: "restore-empty", restoreErrors });
      }
      render();
      return snapshot();
    };
    const destroy = () => {
      documentTabsState.navigationSequence += 1;
      for (const session of pendingSessions) session.destroy?.();
      pendingSessions.clear();
      documentTabsState.restoreSequence += 1;
      orderedDocuments().forEach(documentState => documentState.session?.destroy?.());
      documents.clear();
      documentTabsState.tabs = [];
      documentTabsState.activeKey = "";
      notify("destroy");
      render();
    };

    return {
      destroy, restorePersistence,
    };
  }

  return Object.freeze({ createTabsRestore, hasPersistenceShape, dependencies: DEPENDENCIES });
})();
