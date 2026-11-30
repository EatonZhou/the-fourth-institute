// Generated from the matching .mjs by build_portal_classic_scripts.py.
(() => {
  const PortalResidentService = window.PortalResidentService;

window.PortalResidentDiscoveryService ??= (function () {
  "use strict";



  const navigationRequestsByResolver = new WeakMap();
  const resolveDefaultNavigationTarget = residentId => PortalResidentService.navigationTarget(residentId);

  function normalizeNavigationTarget(payload, expectedResidentId) {
    const residentId = String(payload?.resident_id || "").trim();
    const lineageId = String(payload?.lineage_id || "").trim();
    if (
      residentId !== expectedResidentId
      || !/^resident_[0-9a-f]{12}$/.test(residentId)
      || !/^lineage_[0-9a-f]{12}$/.test(lineageId)
    ) {
      const error = new Error("Resident navigation target response is invalid");
      error.status = 502;
      throw error;
    }
    return Object.freeze({ resident_id: residentId, lineage_id: lineageId });
  }

  function createClient(options = {}) {
    const execute = options.execute || window.PortalInstructionClient.execute;
    const resolveTarget = options.resolveNavigationTarget || resolveDefaultNavigationTarget;
    if (typeof resolveTarget !== "function" || typeof execute !== "function") {
      throw new TypeError("PortalResidentDiscoveryService requires Resident navigation and instruction transports");
    }
    if (!navigationRequestsByResolver.has(resolveTarget)) navigationRequestsByResolver.set(resolveTarget, new Map());
    const pendingNavigationTargets = navigationRequestsByResolver.get(resolveTarget);

    return Object.freeze({
      resolveNavigationTarget(residentId) {
        const id = String(residentId || "").trim();
        if (!id) throw new TypeError("resident_id required");
        if (pendingNavigationTargets.has(id)) return pendingNavigationTargets.get(id);
        const request = Promise.resolve().then(() => resolveTarget(id))
          .then(payload => normalizeNavigationTarget(payload, id))
          .finally(() => {
            if (pendingNavigationTargets.get(id) === request) {
              pendingNavigationTargets.delete(id);
            }
          });
        pendingNavigationTargets.set(id, request);
        return request;
      },
      search: payload => execute("SearchResidentDiscoveries", payload),
      recommend: payload => execute("StartResidentRecommendation", payload, { idempotencyKey: window.PortalUIPrimitives.randomUUID() }),
      latestRecommendation: () => execute("GetLatestResidentRecommendation", {}),
      loadRecommendationResult: payload => execute("GetResidentRecommendationResult", payload),
      searchRoutingEvalResidents: payload => execute("SearchRoutingEvalResidents", payload),
      submitRoutingEval: payload => execute("SubmitRoutingEvalCorrection", payload, { idempotencyKey: window.PortalUIPrimitives.randomUUID() }),
    });
  }

  return Object.freeze({ createClient });
})();
})();
