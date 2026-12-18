(function () {
  "use strict";

  if (window.PortalEvents) return;

  // With the instruction requests this frame cancelled on purpose
  // (window.PortalInstructionClient), oldest first.
  function withClosedRequests(streams) {
    const requests = window.PortalInstructionClient?.closedRequests?.() || [];
    return [...streams, ...requests].sort((left, right) => String(left.at).localeCompare(String(right.at)));
  }

  if (window.top !== window) {
    const eventNames = [
      "portal:change",
      "portal:events-open",
      "portal:events-ready",
      "portal:events-resubscribed",
      "portal:events-error",
    ];
    const relays = [];
    const interests = new Set();
    let host = null;
    try {
      host = window.top;
      for (const name of eventNames) {
        const relay = event => window.dispatchEvent(
          new CustomEvent(name, { detail: event.detail || {} })
        );
        host.addEventListener(name, relay);
        relays.push([name, relay]);
      }
    } catch {
      host = null;
    }
    const close = () => {
      for (const release of [...interests]) release();
      if (!host) return;
      for (const [name, relay] of relays) host.removeEventListener(name, relay);
      relays.length = 0;
    };
    window.addEventListener("pagehide", event => {
      if (!event.persisted) close();
    });
    function interest(method, id) {
      const stop = host?.PortalEvents?.[method]?.(id);
      const release = () => {
        if (interests.delete(release)) stop?.();
      };
      interests.add(release);
      return release;
    }
    window.PortalEvents = {
      connect: () => host?.PortalEvents?.connect?.(),
      close,
      isConnected: () => !!host?.PortalEvents?.isConnected?.(),
      isLeader: () => false,
      closedStreams: () => withClosedRequests(host?.PortalEvents?.closedStreams?.() || []),
      retry: () => host?.PortalEvents?.retry?.(),
      watchResident: id => interest("watchResident", id),
      watchRepo: id => interest("watchRepo", id),
    };
    return;
  }

  const clientId = `${Date.now().toString(36)}-${Math.random().toString(36).slice(2)}`;
  let streamSequence = 0;
  const streamIdentities = new WeakMap();
  const staleStreamMs = 90_000;
  const watchdogIntervalMs = 5_000;
  const interestLeaseMs = 135_000;
  const handoverTimeoutMs = 30_000;
  const supportsBroadcastChannel = typeof BroadcastChannel === "function";
  const sharedLeadership = !!(supportsBroadcastChannel && navigator.locks?.request);
  let channel = null;
  let source = null;
  let sourceUrl = "";
  let sourceReady = false;
  // A changed subscription opens its stream before the current one closes.
  let nextSource = null;
  let nextSourceUrl = "";
  let handoverTimer = null;
  let connected = false;
  let leader = false;
  let stopped = false;
  let terminalSubscriptionUrl = "";
  let recoveryTimer = null;
  let recoveryProbe = null;
  let lockAbort = null;
  let releaseLeadership = null;
  let reconnectAttempts = 0;
  let hasConnected = false;
  let lastStreamSignalAt = 0;
  let watchdogTimer = null;
  let interestTimer = null;
  let presenceTimer = null;
  const residentInterests = new Map();
  const repoInterests = new Map();
  const peerInterests = new Map();

  function localIds(interests) {
    return stopped || document.hidden ? [] : [...interests.keys()].sort();
  }

  let interestsPending = false;
  function publishInterests() {
    interestsPending = false;
    if (!channel) return;
    post({ type: "interests", residentIds: localIds(residentInterests), repoIds: localIds(repoInterests) });
  }

  // Mounting or replacing a collection changes many references in one turn.
  // Visibility, withdrawal and presence still publish synchronously.
  function interestsChanged() {
    scheduleSubscriptionRefresh();
    if (!channel || stopped || document.hidden || interestsPending) return;
    interestsPending = true;
    Promise.resolve().then(() => { if (interestsPending) publishInterests(); });
  }

  function subscriptionUrl() {
    const residents = new Set(localIds(residentInterests));
    const repos = new Set(localIds(repoInterests));
    if (sharedLeadership) {
      for (const [peer, interest] of peerInterests) {
        if (Date.now() - interest.receivedAt > interestLeaseMs) {
          peerInterests.delete(peer);
          continue;
        }
        for (const repoId of interest.repoIds) repos.add(repoId);
        for (const residentId of interest.residentIds) residents.add(residentId);
      }
    }
    const params = new URLSearchParams({ domains: "execution,resource,resident,lineage,projection,task" });
    if (residents.size) params.set("resident_ids", [...residents].sort().join(","));
    if (repos.size) params.set("repo_ids", [...repos].sort().join(","));
    return `/api/events?${params}`;
  }

  function scheduleSubscriptionRefresh() {
    if (stopped || document.hidden || interestTimer !== null || (sharedLeadership && !leader)) return;
    interestTimer = window.setTimeout(() => {
      interestTimer = null;
      resubscribe();
    }, 150);
  }

  function interestIdsOf(url, parameter) {
    const value = new URL(url, window.location.href).searchParams.get(parameter) || "";
    return value.split(",").filter(Boolean);
  }

  // Streams this page closed on purpose, with why: the browser reports each
  // as a cancelled request (ERR_ABORTED). The instance identity also travels
  // on the request, so diagnostics need not infer causality from URL/time.
  const closedStreams = [];

  function recordClosed(stream, url, reason) {
    if (!stream) return;
    let address = String(url || "");
    try {
      const parsed = new URL(address, window.location.href);
      address = `${parsed.pathname}${parsed.search}`;
    } catch {
      // Keep the address as given.
    }
    const receipt = { url: address, stream_id: streamIdentities.get(stream), reason, at: new Date().toISOString(),
      successor_stream_id: reason === "handover_complete" ? streamIdentities.get(nextSource) : null };
    closedStreams.push(receipt);
    if (closedStreams.length > 200) closedStreams.splice(0, closedStreams.length - 200);
    // Deliver before pagehide disposes this document and its diagnostic buffer.
    window.dispatchEvent(new CustomEvent("portal:connection-closed", { detail: { ...receipt } }));
  }

  function resubscribe() {
    const url = subscriptionUrl();
    if (url === terminalSubscriptionUrl) return;
    if (url === sourceUrl) {
      closeNextSource("subscription_unchanged");
      return;
    }
    if (nextSource && url === nextSourceUrl) return;
    closeNextSource("subscription_changed");
    if (!source || !sourceReady) {
      closeSource("subscription_changed");
      openSource();
      return;
    }
    // The current stream keeps delivering until the new one is ready, so the
    // Residents both streams carry miss nothing and keep their Snapshots.
    nextSourceUrl = url;
    nextSource = createSource(url);
    handoverTimer = window.setTimeout(() => {
      handoverTimer = null;
      restartSource("handover_timeout");
    }, handoverTimeoutMs);
  }

  function completeHandover() {
    const added = parameter => {
      const previous = new Set(interestIdsOf(sourceUrl, parameter));
      return interestIdsOf(nextSourceUrl, parameter).filter(id => !previous.has(id));
    };
    const interests = {added_resident_ids: added("resident_ids"), added_repo_ids: added("repo_ids")};
    if (handoverTimer !== null) window.clearTimeout(handoverTimer);
    handoverTimer = null;
    recordClosed(source, sourceUrl, "handover_complete");
    source?.close();
    source = nextSource;
    sourceUrl = nextSourceUrl;
    nextSource = null;
    nextSourceUrl = "";
    markStreamSignal();
    // Added Residents were read before this stream carried their events.
    publishEvent("portal:events-resubscribed", interests);
  }

  function closeNextSource(reason = "next_stream_closed") {
    if (handoverTimer !== null) window.clearTimeout(handoverTimer);
    handoverTimer = null;
    recordClosed(nextSource, nextSourceUrl, reason);
    nextSource?.close();
    nextSource = null;
    nextSourceUrl = "";
  }

  function restartSource(reason = "restart") {
    closeSource(reason);
    openSource();
  }

  function watchInterest(interests, value, kind) {
    const id = String(value || "").trim();
    if (!id) throw new Error(`${kind}_id required`);
    const owners = interests.get(id) || 0;
    interests.set(id, owners + 1);
    if (!owners) interestsChanged();
    let released = false;
    return () => {
      if (released) return;
      released = true;
      const count = (interests.get(id) || 0) - 1;
      if (count > 0) interests.set(id, count);
      else if (interests.delete(id)) interestsChanged();
    };
  }

  function dispatch(name, detail) {
    window.dispatchEvent(new CustomEvent(name, { detail: detail || {} }));
  }

  function post(message) {
    try {
      channel?.postMessage({ ...message, sender: clientId });
    } catch {
      // This tab can keep using its own stream when cross-tab delivery fails.
    }
  }

  function openChannel() {
    if (channel || !supportsBroadcastChannel) return;
    channel = new BroadcastChannel(window.PortalCompatibility.identifier("events_channel"));
    channel.addEventListener("message", handleChannelMessage);
  }

  function closeChannel() {
    channel?.removeEventListener("message", handleChannelMessage);
    channel?.close();
    channel = null;
  }

  function publishEvent(name, detail) {
    dispatch(name, detail);
    post({ type: "event", name, detail: detail || {} });
  }

  function publishState() {
    post({ type: "state", connected: !!connected });
  }

  function parseEvent(event) {
    try {
      return JSON.parse(event.data || "{}");
    } catch {
      return {};
    }
  }

  function markStreamSignal() {
    lastStreamSignalAt = Date.now();
  }

  function stopWatchdog() {
    if (watchdogTimer === null) return;
    window.clearInterval(watchdogTimer);
    watchdogTimer = null;
  }

  function startWatchdog() {
    if (watchdogTimer !== null) return;
    watchdogTimer = window.setInterval(() => {
      if (stopped || document.hidden || !leader || !source) return;
      if (Date.now() - lastStreamSignalAt < staleStreamMs) return;
      reconnectAttempts += 1;
      publishEvent("portal:events-error", {
        attempt: reconnectAttempts,
        terminal: false,
        reason: "stale_stream",
      });
      restartSource("stale_stream");
    }, watchdogIntervalMs);
  }

  function closeSource(reason = "closed") {
    const ownedSource = !!source;
    if (recoveryTimer !== null || recoveryProbe) terminalSubscriptionUrl = "";
    window.clearTimeout(recoveryTimer);
    recoveryTimer = null;
    recoveryProbe?.abort();
    recoveryProbe = null;
    closeNextSource(reason);
    recordClosed(source, sourceUrl, reason);
    source?.close();
    source = null;
    sourceUrl = "";
    sourceReady = false;
    if (interestTimer !== null) window.clearTimeout(interestTimer);
    interestTimer = null;
    connected = false;
    lastStreamSignalAt = 0;
    stopWatchdog();
    if (ownedSource) publishState();
  }

  function openSource() {
    const url = subscriptionUrl();
    if (
      source
      || stopped
      || url === terminalSubscriptionUrl
      || document.hidden
      || (sharedLeadership && !leader)
    ) return;
    markStreamSignal();
    sourceUrl = url;
    source = createSource(sourceUrl);
    startWatchdog();
  }

  // Native EventSource exposes CLOSED for both an authorization rejection and
  // a 503 while reconnecting. For a previously ready subscription, check the
  // same URL with the same page credentials before replacing the transport.
  function recoverClosedSubscription(url, delay = 1500) {
    const current = () => {
      if (url !== terminalSubscriptionUrl) return false;
      if (!document.hidden && !stopped && leader && url === subscriptionUrl()) return true;
      terminalSubscriptionUrl = "";
      scheduleSubscriptionRefresh();
      return false;
    };
    recoveryTimer = window.setTimeout(async () => {
      recoveryTimer = null;
      if (!current()) return;
      const probe = new AbortController();
      recoveryProbe = probe;
      const deadline = window.setTimeout(() => probe.abort(), 8000);
      let available = false;
      let transient = true;
      try {
        const response = await window.fetch(url, {
          method: "HEAD", headers: { Accept: "text/event-stream" }, credentials: "same-origin",
          cache: "no-store", redirect: "manual", signal: probe.signal,
        });
        available = response.status === 200
          && response.headers.get("content-type")?.split(";")[0].trim().toLowerCase() === "text/event-stream";
        transient = response.status === 408 || response.status === 429 || response.status >= 500;
      } catch {
        // A Web restart may refuse connections before it can return headers.
      } finally {
        window.clearTimeout(deadline);
        probe.abort(); // The live subscription always belongs to EventSource.
      }
      if (recoveryProbe !== probe) return;
      recoveryProbe = null;
      if (!current()) return;
      if (available) {
        terminalSubscriptionUrl = "";
        openSource();
      } else if (transient) {
        recoverClosedSubscription(url, Math.min(delay * 2, 30_000));
      } else {
        publishEvent("portal:events-error", { attempt: reconnectAttempts, terminal: true });
      }
    }, delay);
  }

  function createSource(url) {
    const streamId = `${clientId}-${++streamSequence}`;
    const transportUrl = new URL(url, window.location.href);
    transportUrl.searchParams.set("portal_stream_id", streamId);
    const created = new EventSource(`${transportUrl.pathname}${transportUrl.search}`);
    let receivedReady = false;
    streamIdentities.set(created, streamId);
    created.addEventListener("open", () => {
      if (created !== source) return;
      markStreamSignal();
      reconnectAttempts = 0;
      connected = true;
      publishState();
      publishEvent("portal:events-open", {});
    });
    created.addEventListener("portal-ready", event => {
      if (created !== source && created !== nextSource) return;
      receivedReady = true;
      // This receipt records an actual application-ready event, before a
      // handover closes its predecessor. It never includes the event payload.
      window.dispatchEvent(new CustomEvent("portal:connection-ready", { detail: {
        url: transportUrl.pathname, stream_id: streamId,
        predecessor_stream_id: created === nextSource ? streamIdentities.get(source) : null,
        at: new Date().toISOString(),
      } }));
      if (created === nextSource) {
        completeHandover();
        return;
      }
      if (created !== source) return;
      markStreamSignal();
      const reconnected = hasConnected;
      hasConnected = true;
      sourceReady = true;
      reconnectAttempts = 0;
      connected = true;
      publishState();
      publishEvent("portal:events-ready", {
        ...parseEvent(event),
        ...(reconnected && { snapshot_required: true }),
        reconnected,
      });
    });
    created.addEventListener("portal-change", event => {
      if (created !== source) return;
      markStreamSignal();
      publishEvent("portal:change", parseEvent(event));
    });
    created.addEventListener("heartbeat", () => {
      if (created === source) markStreamSignal();
    });
    created.onerror = () => {
      if (created.readyState === (EventSource.CLOSED ?? 2) && (created === source || created === nextSource)) {
        const recover = created === source && receivedReady;
        terminalSubscriptionUrl = created === nextSource ? nextSourceUrl : sourceUrl;
        reconnectAttempts += 1;
        if (created === nextSource) closeNextSource("terminal_stream_error");
        else closeSource("terminal_stream_error");
        if (recover) recoverClosedSubscription(terminalSubscriptionUrl);
        publishEvent("portal:events-error", { attempt: reconnectAttempts, terminal: !recover });
        return;
      }
      if (created === nextSource) {
        restartSource("next_stream_error");
        return;
      }
      if (created !== source) return;
      // The browser reconnects this stream and its ready asks for a fresh read.
      closeNextSource("stream_error");
      sourceReady = false;
      reconnectAttempts += 1;
      connected = false;
      publishState();
      publishEvent("portal:events-error", {
        attempt: reconnectAttempts,
        terminal: false,
      });
    };
    return created;
  }

  function surrenderLeadership(reason = "leadership_released") {
    lockAbort?.abort();
    lockAbort = null;
    // Withdraw synchronously. A visible page can request the next lock
    // before the previous lock callback returns.
    const release = releaseLeadership;
    releaseLeadership = null;
    leader = false;
    closeSource(reason);
    release?.();
  }

  function seekLeadership() {
    if (stopped || document.hidden) return;
    if (!sharedLeadership || leader) {
      leader = true;
      openSource();
      return;
    }
    if (lockAbort) return;
    const request = lockAbort = new AbortController();
    navigator.locks.request(
      window.PortalCompatibility.identifier("events_leader_lock"),
      { mode: "exclusive", signal: request.signal },
      async () => {
        if (lockAbort !== request) return;
        lockAbort = null;
        if (stopped || document.hidden) return;
        leader = true;
        post({ type: "presence" });
        try {
          openSource();
          await new Promise(resolve => { releaseLeadership = resolve; });
        } catch (error) {
          leader = false;
          closeSource("leadership_released");
          dispatch("portal:events-error", {});
        }
      }
    ).catch(error => {
      if (lockAbort !== request) return;
      lockAbort = null;
      if (error?.name !== "AbortError") dispatch("portal:events-error", {});
    });
  }

  function connect() {
    stopped = false;
    openChannel();
    if (document.hidden) return;
    publishInterests();
    if (sharedLeadership && presenceTimer === null) {
      presenceTimer = window.setInterval(() => {
        publishInterests();
        scheduleSubscriptionRefresh();
      }, 10_000);
    }
    seekLeadership();
    post({ type: "presence" });
  }

  function withdraw() {
    publishInterests();
    if (presenceTimer !== null) window.clearInterval(presenceTimer);
    presenceTimer = null;
  }

  function close() {
    stopped = true;
    withdraw();
    peerInterests.clear();
    surrenderLeadership("page_closed");
    closeChannel();
  }

  function handleChannelMessage(event) {
    const message = event.data || {};
    if (stopped || !message || message.sender === clientId) return;
    if (message.type === "presence") {
      if (document.hidden) return;
      if (leader) publishState();
      publishInterests();
      return;
    }
    if (message.type === "interests") {
      const residentIds = Array.isArray(message.residentIds)
        ? message.residentIds.filter(value => typeof value === "string" && value.trim())
        : [];
      const repoIds = Array.isArray(message.repoIds)
        ? message.repoIds.filter(value => typeof value === "string" && value.trim())
        : [];
      if (residentIds.length || repoIds.length) peerInterests.set(message.sender, { residentIds, repoIds, receivedAt: Date.now() });
      else peerInterests.delete(message.sender);
      scheduleSubscriptionRefresh();
      return;
    }
    if (message.type === "state") {
      if (leader) return;
      const opened = !connected && message.connected;
      connected = !!message.connected;
      if (message.connected) hasConnected = true;
      // A newly joined tab may have missed the leader's original open.
      if (opened) dispatch("portal:events-open", {});
      return;
    }
    if (message.type !== "event" || leader) return;
    if (message.name === "portal:events-open" && connected) return;
    if (message.name === "portal:events-ready" || message.name === "portal:events-open") {
      connected = true;
      hasConnected = true;
    } else if (message.name === "portal:events-error") {
      connected = false;
    }
    dispatch(String(message.name || ""), message.detail || {});
  }

  document.addEventListener("visibilitychange", () => {
    if (stopped) return;
    if (document.hidden) {
      withdraw();
      surrenderLeadership();
    } else {
      connect();
    }
  });
  let restoreConnection = false;
  window.addEventListener("pagehide", event => {
    restoreConnection = event.persisted && !stopped;
    close();
  });
  window.addEventListener("pageshow", event => {
    if (event.persisted && restoreConnection) connect();
    restoreConnection = false;
  });

  window.PortalEvents = {
    connect,
    close,
    watchResident: id => watchInterest(residentInterests, id, "resident"),
    watchRepo: id => watchInterest(repoInterests, id, "repo"),
    closedStreams: () => withClosedRequests(closedStreams.map(item => ({ ...item }))),
    isConnected: () => connected,
    isLeader: () => leader,
    retry: () => {
      terminalSubscriptionUrl = "";
      reconnectAttempts = 0;
      closeSource("retry");
      connect();
    },
  };
  connect();
}());
