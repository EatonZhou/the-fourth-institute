export default (() => {
  "use strict";


  // The Residents list snapshot: reading and refreshing it, applying it and
  // the shortcut Residents to the workbench state, waiting for the first
  // ready snapshot, and holding snapshots back while a change is under way.

  const DEPENDENCIES = Object.freeze([
    "currentAgentChatPanel", "refreshOpenResidentRegistrationOptions", "renderAgentList",
    "residentService", "state", "subscribeResidentSidebar",
  ]);

  function createSidebarSnapshot(dependencies) {
    const missing = DEPENDENCIES.filter(name => dependencies?.[name] === undefined);
    if (missing.length) throw new Error(`PortalLineageWorkbenchSidebarSnapshot is missing: ${missing.join(", ")}`);
    const {
      currentAgentChatPanel, refreshOpenResidentRegistrationOptions, renderAgentList,
      residentService, state, subscribeResidentSidebar,
    } = dependencies;

    const residentSidebarRefreshCoordinator = window.PortalRefreshCoordinator.create({
      key: () => String(state.me || "").toLowerCase(),
      interval: 120000,
      initialDelay: () => 1000 + Math.floor(Math.random() * 1000),
      hiddenInterval: 300000,
      pauseWhenHidden: true,
      repairInterval: false,
      shouldRefresh: () => !!state.me,
      fetch: fetchResidentSidebarSnapshot,
      apply: applyResidentSidebarSnapshot,
      subscribe: subscribeResidentSidebar,
      onError: () => {},
    });

    // Only compare incoming data. Including the previous Lineages makes a
    // second identical snapshot look different after every catalog change.
    function residentSidebarSignature(residents, lineages) {
      return JSON.stringify([lineages, residents.map(item => [
        item.resident_id, item.title || "", item.lineage_id || "", String(item.created_by || ""),
        item.last_token_usage_at || "", item.last_user_actor || "",
        item.unread_signature || null, item.conversation_signature || "",
        item.allows, item.last_interaction_at, item.updated_at, item.created_at,
      ])]);
    }

    // The navigation lists every Lineage and Resident the user can access;
    // favorites only add the "我的收藏" view.
    function applyResidentSidebarResidents(lineages, viewChanged) {
      const uniqueResidents = new Map();
      for (const source of [state.sidebarNavigationResidents, state.sidebarShortcutResidents]) {
        for (const item of source) {
          const residentId = String(item?.resident_id || "");
          if (!residentId) continue;
          uniqueResidents.set(residentId, { ...uniqueResidents.get(residentId), ...item });
        }
      }
      const nextResidents = [...uniqueResidents.values()];
      const nextLineages = Array.isArray(lineages) ? lineages : [];
      const nextSignature = residentSidebarSignature(nextResidents, nextLineages);
      if (nextSignature !== state.residentSidebarSignature || state.lineages.length !== nextLineages.length) {
        state.residentSidebarSignature = nextSignature;
        state.lineages = nextLineages;
        state.residents = nextResidents;
      } else if (!viewChanged) {
        return false;
      }
      renderAgentList({ includeFavorites: true });
      return true;
    }

    async function fetchResidentSidebarSnapshot(options = {}) {
      return window.PortalLineageCatalogs.residents({
        values: {},
        force: options.force === true,
        load: values => residentService.list(values),
      });
    }

    function applyAccountSelection(data) {
      if (data?.account_selection
        && JSON.stringify(data.account_selection) !== JSON.stringify(state.accountSelection)) {
        state.accountSelection = data.account_selection;
        refreshOpenResidentRegistrationOptions();
      }
    }

    function applyRecommendation(data) {
      const resident = data?.recommendation_resident || null;
      const status = data?.recommendation_status || "unavailable";
      const changed = state.recommendationStatus !== status
        || JSON.stringify(state.recommendationResident) !== JSON.stringify(resident);
      state.recommendationResident = resident;
      state.recommendationStatus = status;
      return changed;
    }

    function applyResidentSidebarSnapshotNow(payload) {
      const data = payload && typeof payload === "object" ? payload : {};
      const wasReady = state.residentSidebarReady;
      state.residentSidebarReady = data.ready !== false;
      state.residentSidebarError = String(data.error || "");
      applyAccountSelection(data);
      if (!state.residentSidebarReady) return false;

      const hierarchy = data.principal_hierarchy || { projects: [], user_residents: [] };
      const hierarchyChanged = JSON.stringify(state.principalHierarchy) !== JSON.stringify(hierarchy);
      state.principalHierarchy = hierarchy;
      const recommendationChanged = Object.hasOwn(data, "recommendation_resident") && applyRecommendation(data);
      state.sidebarNavigationResidents = Array.isArray(data.residents) ? data.residents : [];
      return applyResidentSidebarResidents(data.lineages, !wasReady || hierarchyChanged || recommendationChanged);
    }

    function applyResidentSidebarShortcuts(data) {
      state.sidebarShortcutResidents = Array.isArray(data?.residents) ? data.residents : [];
      applyAccountSelection(data);
      const recommendationChanged = applyRecommendation(data);
      applyResidentSidebarResidents(state.lineages, recommendationChanged);
      if (recommendationChanged) currentAgentChatPanel()?.refreshView?.();
    }

    function applyResidentSidebarSnapshot(payload) {
      if (state.residentSidebarMutationDepth > 0) {
        state.residentSidebarDeferredSnapshot = payload;
        return false;
      }
      return applyResidentSidebarSnapshotNow(payload);
    }

    async function waitForResidentSidebarProjection(initialPayload, loadSeq) {
      let payload = initialPayload;
      while (loadSeq === state.loadAllSeq) {
        applyResidentSidebarSnapshot(payload);
        if (state.residentSidebarReady) return true;
        const retryAfterMs = Math.max(
          250,
          Math.min(2000, Number(payload?.retry_after_ms) || 500),
        );
        await new Promise(resolve => window.setTimeout(resolve, retryAfterMs));
        if (loadSeq !== state.loadAllSeq) return false;
        payload = await fetchResidentSidebarSnapshot({ force: true });
      }
      return false;
    }

    function beginResidentSidebarMutation() {
      state.residentSidebarMutationDepth += 1;
    }

    function endResidentSidebarMutation(options = {}) {
      state.residentSidebarMutationDepth = Math.max(0, state.residentSidebarMutationDepth - 1);
      if (state.residentSidebarMutationDepth > 0) return false;
      const pending = state.residentSidebarDeferredSnapshot;
      state.residentSidebarDeferredSnapshot = null;
      if (!pending) return false;
      const preservedResidents = Array.isArray(options.preserveResidents)
        ? options.preserveResidents.filter(item => item?.resident_id)
        : [];
      if (!preservedResidents.length) return applyResidentSidebarSnapshotNow(pending);
      const data = pending && typeof pending === "object" ? pending : {};
      const pendingResidents = Array.isArray(data.residents) ? data.residents : [];
      const pendingIds = new Set(pendingResidents.map(item => String(item?.resident_id || "")));
      return applyResidentSidebarSnapshotNow({
        ...data,
        residents: [
          ...preservedResidents.filter(item => !pendingIds.has(String(item.resident_id || ""))),
          ...pendingResidents,
        ],
      });
    }

    return {
      applyResidentSidebarShortcuts, beginResidentSidebarMutation, endResidentSidebarMutation,
      fetchResidentSidebarSnapshot, residentSidebarRefreshCoordinator, waitForResidentSidebarProjection,
    };
  }

  return Object.freeze({ createSidebarSnapshot, dependencies: DEPENDENCIES });
})();
