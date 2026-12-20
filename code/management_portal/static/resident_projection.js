(function () {
  "use strict";

  if (window.PortalResidentProjection) return;

  const entries = new Map();
  // Callers own their copies. Remember which read a mounted view has
  // already applied without comparing or serializing its contents again.
  const origins = new WeakMap();
  // The size limit applies to completed values. Evicting a pending read
  // would start a second request for each row beyond the LRU budget.
  const inFlight = new Map();
  let actorRevision = 0;
  const invalidationGenerations = new Map();
  const subscribers = new Map();
  const pendingNotifications = new Map();
  let notificationSequence = 0;
  const retryTimers = new Map();
  const retryDelays = new Map();
  const MAX_CACHED_RESIDENTS = 32;
  const MAX_INVALIDATION_GENERATIONS = 256;
  let globalInvalidationGeneration = 0;

  function clone(value) {
    if (value == null) return value;
    const copy = JSON.parse(JSON.stringify(value));
    origins.set(copy, origins.get(value) || value);
    return copy;
  }

  function keyFor(residentId) {
    return String(residentId || "").trim();
  }

  function clearRetry(key) {
    if (retryTimers.has(key)) window.clearTimeout(retryTimers.get(key));
    retryTimers.delete(key);
    retryDelays.delete(key);
  }

  function scheduleRetry(key, error) {
    const status = Number(error?.status || 0);
    const transient = status === 408 || status === 429 || (status >= 500 && status <= 599)
      || (!status && (error instanceof TypeError || ["NetworkError", "TimeoutError", "AbortError"].includes(error?.name)));
    if (!transient || !subscribers.has(key) || retryTimers.has(key)) return;
    const delay = retryDelays.get(key) || 1000;
    retryDelays.set(key, Math.min(delay * 2, 10000));
    retryTimers.set(key, window.setTimeout(() => {
      retryTimers.delete(key);
      scheduleNotification(key);
    }, delay));
  }

  function generationFor(key) {
    return `${globalInvalidationGeneration}:${invalidationGenerations.get(key) || 0}`;
  }

  function touch(key, entry) {
    entries.delete(key);
    entries.set(key, entry);
    if (entries.size > MAX_CACHED_RESIDENTS) entries.delete(entries.keys().next().value);
  }

  function peek(residentId) {
    const key = keyFor(residentId);
    const entry = entries.get(key);
    if (!entry?.value) return null;
    touch(key, entry);
    return clone(entry.value);
  }

  function load(residentId, options = {}) {
    const key = keyFor(residentId);
    if (!key) return Promise.reject(new Error("resident id required"));
    if (inFlight.has(key)) return inFlight.get(key).then(clone);
    if (!options.force && entries.has(key)) return Promise.resolve(peek(key));
    const actor = actorRevision;
    const requestGeneration = generationFor(key);
    const request = window.PortalResidentService.projection({ residentId: key, readObservation: {
      consumer: "projection_cache", generation: requestGeneration,
      notification_id: options.notification?.id || null,
      triggers: options.notification?.triggers || ["explicit_load"],
      triggers_omitted: options.notification?.omitted || 0,
    } }).then(value => {
      if (actor !== actorRevision) throw new DOMException("Resident identity changed", "AbortError");
      if (String(value?.resident_id || "") !== key) {
        throw new Error("Resident projection target mismatch");
      }
      // An invalidation detached this read. Its successor may have already
      // finished. Do not override it or force an extra refresh.
      if (inFlight.get(key) !== request) {
        // A late automatic read must not start another transport after its
        // owner paused. The invalidation already queued the next generation.
        if (options.notification && (hidden() || !subscribers.has(key))) throw new DOMException("Projection paused", "AbortError");
        return load(key);
      }
      clearRetry(key);
      touch(key, { value });
      return value;
    }).finally(() => {
      if (inFlight.get(key) === request) inFlight.delete(key);
    });
    inFlight.set(key, request);
    return request.then(clone);
  }

  function invalidate(residentId, reason = "explicit_invalidate") {
    const key = keyFor(residentId);
    if (key) {
      clearRetry(key);
      const nextGeneration = (invalidationGenerations.get(key) || 0) + 1;
      invalidationGenerations.delete(key);
      invalidationGenerations.set(key, nextGeneration);
      while (invalidationGenerations.size > MAX_INVALIDATION_GENERATIONS) {
        invalidationGenerations.delete(invalidationGenerations.keys().next().value);
      }
      entries.delete(key);
      inFlight.delete(key);
      scheduleNotification(key, reason);
    } else {
      for (const retryKey of retryTimers.keys()) clearRetry(retryKey);
      retryDelays.clear();
      globalInvalidationGeneration += 1;
      invalidationGenerations.clear();
      entries.clear();
      inFlight.clear();
      for (const residentKey of subscribers.keys()) scheduleNotification(residentKey, reason);
    }
  }

  const hidden = () => window.document?.visibilityState === "hidden";
  window.document?.addEventListener("visibilitychange", () => {
    if (hidden()) return;
    for (const [key, notification] of pendingNotifications) deliver(key, notification);
  });

  function scheduleNotification(key, reason = "transient_retry") {
    if (!subscribers.has(key)) return;
    const allowed = new Set(["explicit_invalidate", "identity", "session_restart", "unbound_runtime", "family_preferences",
      "snapshot_required", "reconnected", "identity_changed", "subscription", "transient_retry"]);
    const trigger = allowed.has(reason) ? reason : "unknown";
    const existing = pendingNotifications.get(key);
    if (existing) {
      if (existing.triggers.length < 32) existing.triggers.push(trigger);
      else existing.omitted += 1;
      return;
    }
    const notification = { id: `projection-notify-${++notificationSequence}`, triggers: [trigger], omitted: 0 };
    pendingNotifications.set(key, notification);
    if (!hidden()) deliver(key, notification);
  }

  function deliver(key, notification) {
    queueMicrotask(async () => {
      if (pendingNotifications.get(key) !== notification || hidden()) return;
      pendingNotifications.delete(key);
      if (!subscribers.has(key)) return;
      const actor = actorRevision;
      const generation = generationFor(key);
      let update;
      try { update = { detail: await load(key, { notification }) }; }
      catch (error) {
        if (actor !== actorRevision || generation !== generationFor(key)) return;
        scheduleRetry(key, error);
        update = { error };
      }
      if (actor !== actorRevision || generation !== generationFor(key)) return;
      for (const listener of subscribers.get(key) || []) {
        try { listener(update.error ? update : { detail: clone(update.detail) }); }
        catch (error) { console.error(window.PortalI18n.t("Resident projection subscriber failed"), error); }
      }
    });
  }

  function subscribe(residentId, listener, { applied } = {}) {
    const key = keyFor(residentId);
    if (!key || typeof listener !== "function") throw new Error("Resident projection subscriber required");
    if (!subscribers.has(key)) subscribers.set(key, new Set());
    subscribers.get(key).add(listener);
    // Close the gap if the read was invalidated, replaced or refreshed
    // while waiting for the conversation. Existing subscribers need no replay
    // when this view already holds the current projection.
    const current = entries.get(key)?.value;
    if (!current || inFlight.has(key) || origins.get(applied) !== current) {
      scheduleNotification(key, "subscription");
    }
    return () => {
      const listeners = subscribers.get(key);
      listeners?.delete(listener);
      if (!listeners?.size) {
        subscribers.delete(key);
        pendingNotifications.delete(key);
        clearRetry(key);
      }
    };
  }

  window.addEventListener("portal:change", event => {
    const detail = event?.detail || {};
    for (const [key, scopes] of Object.entries(detail.resident_changes || {})) {
      if (!Array.isArray(scopes)) continue;
      const projection = entries.get(key)?.value;
      const reason = ["identity", "session_restart", "family_preferences"].find(scope => scopes.includes(scope));
      if (reason) {
        invalidate(key, reason);
      } else if (projection && scopes.includes("runtime") && !String(projection.provider_session?.id || "").trim()) {
        // Only a real Provider session can become bound while work starts.
        // A Family facade stays sessionless throughout its lifetime.
        const facade = projection.resident?.family?.role === "facade" || !!projection.family_facade?.family_id;
        if (!facade) invalidate(key, "unbound_runtime");
      }
    }
    if (detail.snapshot_required) invalidate(undefined, "snapshot_required");
  });
  window.addEventListener("portal:events-ready", event => {
    if (event?.detail?.reconnected) invalidate(undefined, "reconnected");
  });
  const resetAccess = () => { actorRevision++; invalidate(undefined, "identity_changed"); };
  window.addEventListener(window.PortalIdentity?.eventName || "portal:identity-changed", resetAccess);
  window.addEventListener("portal:permissions-changed", resetAccess);

  window.PortalResidentProjection = { load, peek, invalidate, subscribe };
})();
