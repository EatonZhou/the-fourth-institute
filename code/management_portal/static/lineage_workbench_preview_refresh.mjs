export default (() => {
  "use strict";


  // Refreshing the open document when its file changes: the refresh
  // coordinator, which documents can refresh, and which changes concern
  // the open document.

  const DEPENDENCIES = Object.freeze([
    "activePreviewPayload", "activePreviewSnapshot", "enterPreviewEdit", "entryMtimeToken", "previewState",
    "renderPreview", "selectedResidentId",
  ]);

  function createPreviewRefresh(dependencies) {
    const missing = DEPENDENCIES.filter(name => dependencies?.[name] === undefined);
    if (missing.length) throw new Error(`PortalLineageWorkbenchPreviewRefresh is missing: ${missing.join(", ")}`);
    const {
      activePreviewPayload, activePreviewSnapshot, enterPreviewEdit, entryMtimeToken, previewState, renderPreview,
      selectedResidentId,
    } = dependencies;

    const previewRefreshCoordinator = window.PortalRefreshCoordinator.create({
      key: () => previewRefreshKey(),
      interval: false,
      keepInvalidationDeadline: true,
      fetch: async ({ force, isCurrent }) => {
        const payload = activePreviewPayload();
        const session = previewState.previewController;
        if (!previewCanAutoRefresh(payload, { allowCleanEditor: force })) return null;
        try {
          if (!force) {
            const meta = await fetchPreviewRefreshMeta(payload);
            if (!isCurrent() || !meta || !previewPayloadMtimeToken(meta)
              || previewPayloadMtimeToken(meta) === previewPayloadMtimeToken(payload)) return null;
          }
          const refreshed = await fetchPreviewRefreshPayload(payload);
          if (!refreshed) return null;
          // A file replacement can preserve mtime or the parent resource's revision.
          // Share one fresh byte URL between this render and subsequent large views.
          const next = force
            ? Object.freeze({ ...refreshed, previewRefreshId: window.PortalUIPrimitives.randomUUID() })
            : refreshed;
          return { payload: next, source: payload, session };
        } catch (error) {
          if (isCurrent() && previewState.previewController === session && activePreviewPayload() === payload) {
            session.setReadError(window.PortalAgentPreviewSource.readErrorMessage(error, payload));
          }
          throw error;
        }
      },
      apply: ({ payload, source, session }, { force } = {}) => {
        if (previewState.previewController !== session || activePreviewPayload() !== source) return;
        if (!previewCanAutoRefresh(activePreviewPayload(), { allowCleanEditor: force })) return;
        const editing = activePreviewSnapshot().editing;
        renderPreview(payload, { preserveScroll: true, afterRender: () => {
          if (editing && previewState.previewController === session && activePreviewPayload() === payload
            && !activePreviewSnapshot().dirty) enterPreviewEdit();
        } });
      },
      onError: err => console.debug?.("Preview auto refresh failed", err),
    });

    function stopPreviewRefresh() {
      previewRefreshCoordinator.stop();
    }

    function previewRefreshKey(payload = activePreviewPayload()) {
      return payload ? previewState.agentPreviewSource?.refreshKey?.(payload) || "" : "";
    }

    function previewPayloadMtimeToken(payload = activePreviewPayload()) {
      return String(entryMtimeToken(payload?.entry || {}) || "");
    }

    function previewCanAutoRefresh(payload = activePreviewPayload(), { allowCleanEditor = false } = {}) {
      const snapshot = activePreviewSnapshot();
      if (!payload || (snapshot.editing && !allowCleanEditor) || snapshot.dirty || snapshot.saving) return false;
      const kind = String(payload.kind || "");
      if (!kind || kind === "directory" || kind === "symlink") return false;
      return !!previewRefreshKey(payload);
    }

    async function fetchPreviewRefreshMeta(payload) {
      return payload ? previewState.agentPreviewSource?.fetchMeta?.(payload) || null : null;
    }

    async function fetchPreviewRefreshPayload(payload) {
      return payload ? previewState.agentPreviewSource?.reload?.(payload) || null : null;
    }

    function schedulePreviewRefresh(delay = 120) {
      if (!previewCanAutoRefresh()) return;
      previewRefreshCoordinator.start();
      previewRefreshCoordinator.invalidate({ delay });
    }

    async function refreshPreviewIfChanged(options = {}) {
      const force = options?.force === true;
      if (!previewCanAutoRefresh(activePreviewPayload(), { allowCleanEditor: force })) return;
      previewRefreshCoordinator.start();
      try {
        await previewRefreshCoordinator.refresh({ force });
      } catch (err) {
        if (force) {
          window.PortalUI.toast(window.PortalAgentPreviewSource.readErrorMessage(err, activePreviewPayload()), "error");
        } else {
          console.debug?.("Preview auto refresh failed", err);
        }
      }
    }

    function previewChangeMatches(detail = {}) {
      if (!previewCanAutoRefresh()) return false;
      if (detail.snapshot_required) return true;
      const payload = activePreviewPayload() || {};
      const domains = new Set(detail.domains || []);
      if (String(payload.source || "") === "workspace_link") {
        return domains.has("resource");
      }
      const residentId = String(payload.resident_id || selectedResidentId() || "");
      const residents = Array.isArray(detail?.changed?.resident)
        ? detail.changed.resident
        : [];
      if (!residentId || !residents.includes(residentId)) return false;
      // Progress frames carry no filesystem change. Keep checking after
      // committed work, including when a notification batch also contains live events.
      const scopes = detail.resident_changes?.[residentId];
      if (!Array.isArray(scopes) || !scopes.length) return true;
      if (scopes.some(scope => !["conversation", "runtime_settings", "family_preferences", "session_restart", "projection"].includes(scope))) return true;
      if (!scopes.includes("conversation")) return false;
      const events = (detail.resident_events || []).filter(event => event.resident_id === residentId);
      return !events.length || events.some(event => !event.live);
    }

    return {
      previewChangeMatches, previewRefreshCoordinator, previewRefreshKey, refreshPreviewIfChanged,
      schedulePreviewRefresh, stopPreviewRefresh,
    };
  }

  return Object.freeze({ createPreviewRefresh, dependencies: DEPENDENCIES });
})();
