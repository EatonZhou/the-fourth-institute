(function () {
  "use strict";

  if (window.PortalResidentProtocol) return;

  const stores = new Map();
  let actorRevision = 0;
  const MAX_CACHED_RESIDENTS = 32;
  const resumeSnapshots = new Map();
  const RESUME_TTL_MS = 5 * 60 * 1000;

  // The last subscriber releases the store's private JSON tree. Charge a
  // bounded estimate for strings and container slots without building a
  // second representation of the history. Skip unusually deep responses.
  function resumeCost(value, budget, depth = 0) {
    if (depth > 64) return Infinity;
    if (value == null || typeof value !== "object") {
      return typeof value === "string" ? 8 + value.length : 8;
    }
    let cost = 24;
    for (const key in value) {
      if (!Object.hasOwn(value, key)) continue;
      cost += 8 + key.length + resumeCost(value[key], budget - cost, depth + 1);
      if (cost > budget) return Infinity;
    }
    return cost;
  }

  function retainSnapshot(store) {
    resumeSnapshots.delete(store.residentId);
    if (!store.snapshot) return;
    // Navigation can interrupt the background read of a restored snapshot.
    // Keep that window reusable, without extending its original expiry.
    const at = store.snapshot.cache_restored ? store.resumeSnapshotAt : Date.now();
    if (!Number.isFinite(at) || Date.now() - at >= RESUME_TTL_MS) return;
    const saved = { snapshot: store.snapshot, limit: store.snapshotHistoryLimit,
      historyWindow: store.historyWindow, at };
    const cost = resumeCost(saved, 2_000_000);
    if (!Number.isFinite(cost)) return;
    resumeSnapshots.set(store.residentId, { ...saved, cost });
    let size = [...resumeSnapshots.values()].reduce((sum, entry) => sum + entry.cost, 0);
    while (resumeSnapshots.size > 8 || size > 4_000_000) {
      const key = resumeSnapshots.keys().next().value;
      size -= resumeSnapshots.get(key).cost;
      resumeSnapshots.delete(key);
    }
  }

  // The same durable reply can answer several facade requests. Its body and
  // primary association follow the incoming record; pagination/events only add
  // associations, and must not discard those learned from another page.
  function mergeMessageAssociations(previous, incoming) {
    const result = clone(incoming);
    const key = incoming?.family_context ? 'family_context' : 'family_reply';
    if (!previous?.[key] || !incoming?.[key]) return result;
    // A corrected response owner supersedes cached placement. Only pages of
    // the same delivered input/group can contribute additional associations.
    const input = incoming[key].response_input_message_id;
    if (input && input !== previous[key].response_input_message_id) return result;
    const ids = [previous[key], incoming[key]].flatMap(reply => [
      reply.request_message_id, ...(Array.isArray(reply.request_message_ids) ? reply.request_message_ids : []),
    ]).filter(id => typeof id === "string" && id);
    result[key].request_message_ids = [...new Set(ids)];
    return result;
  }

  function mergeInputState(previous, incoming, { authoritative = false } = {}) {
    if (!previous) return clone(incoming);
    // Delivery and execution advance independently. In particular, pagination
    // must not replace a newer work event with the same old delivery timestamp.
    const next = clone(incoming);
    const result = authoritative || String(next.updated_at || "") >= String(previous.updated_at || "")
      ? next : clone(previous);
    const before = previous.work, work = next.work;
    if (!before) {
      if (work) result.work = work;
      return result;
    }
    const oldTime = Date.parse(before.updated_at), newTime = Date.parse(work?.updated_at);
    const ended = ["completed", "failed", "cancelled"].includes(before.state);
    const sameExecution = before.execution_id && before.execution_id === work?.execution_id
      && String(before.provider_turn_id || "") === String(work?.provider_turn_id || "");
    const unknown = !work || work.state === "unknown";
    const stale = Number.isFinite(oldTime) && Number.isFinite(newTime) && newTime < oldTime;
    const resurrects = sameExecution && ended && ["running", "queued"].includes(work?.state);
    // An ordered event may revoke proof with unknown. A history page/receipt
    // without an event cursor cannot revoke or revive an already loaded fact.
    const unordered = !authoritative && (unknown || before.state === "unknown" || !sameExecution);
    result.work = clone((stale && !unknown) || resurrects || unordered ? before : (work || { state: "unknown", kind: "unknown", delivery: "unknown", updated_at: "" }));
    return result;
  }

  async function currentActorResponse(request) {
    const requestActorRevision = actorRevision;
    const response = await request;
    if (requestActorRevision !== actorRevision) {
      throw new DOMException("Resident identity changed", "AbortError");
    }
    return response;
  }

  function touchStore(store) {
    stores.delete(store.residentId);
    stores.set(store.residentId, store);
    scheduleTrim();
  }

  // Let callers acquire their references before reclaiming idle stores.
  // A whole roster needs at most one oldest-first pass per turn.
  let trimScheduled = false;
  function scheduleTrim() {
    if (trimScheduled || stores.size <= MAX_CACHED_RESIDENTS) return;
    trimScheduled = true;
    Promise.resolve().then(() => {
      for (const item of stores.values()) {
        if (stores.size <= MAX_CACHED_RESIDENTS) break;
        if (!item.refCount && !item.stateRefCount && !item.inputListeners.size
            && !item.stateReadCount && !item.stateLoading && !item.loading && !item.submissions.size) {
          item.dispose();
        }
      }
      trimScheduled = false;
    });
  }

  function submissionReceiptId(acknowledgement, residentId) {
    const parts = [acknowledgement, acknowledgement?.message, acknowledgement?.input_state];
    const ids = parts.map(part => String(part?.message_id || "").trim()).filter(Boolean);
    if (acknowledgement?.resident_id !== residentId || !ids.length
      || ids.some(id => id !== ids[0])
      || parts.some(part => part?.resident_id && part.resident_id !== residentId)) {
      throw new Error("Resident input acknowledgement target mismatch");
    }
    return ids[0];
  }

  // Local submissions belong to the shared Resident store, separately from
  // server messages/cursors. Editors can clear immediately without owning a
  // second copy of delivery, retry or ordering rules.
  function sendInput(payload, options = {}) {
    return residentStore(payload.resident_id).submit(payload, options);
  }

  async function prepareInputCredentials(payload, credentials, expectedRecipient = payload.resident_id) {
    const service = window.PortalResidentService;
    const { resident_id, message } = payload;
    const receipt = await currentActorResponse(service.prepareInput(payload));
    const matchesInput = receipt?.resident_id === resident_id && receipt?.message_id === message.message_id;
    const recipient = receipt?.credential_recipient_id;
    const messageId = receipt?.credential_message_id;
    if (!matchesInput || !["prepared", "released"].includes(receipt.status)
      || !recipient || recipient !== expectedRecipient || messageId !== message.message_id) {
      throw new Error(window.PortalI18n.t("无法确认这条授权回答的准备状态"));
    }
    if (receipt.status === "released") return;
    for (const credential of credentials) {
      const loan = await currentActorResponse(service.createInputCredential({
        a: credential.a, resource_id: credential.resource_id, principal_id: recipient, message_id: messageId,
      }));
      if (loan?.state !== "pending" || loan.lifetime !== "task" || loan.principal_id !== recipient
        || loan.message_id !== messageId || loan.a !== credential.a || loan.resource_id !== credential.resource_id) {
        throw new Error(window.PortalI18n.t("无法确认这条回答的任务凭证"));
      }
    }
  }

  function acceptControlAcknowledgement(acknowledgement) {
    stores.get(String(acknowledgement?.resident_id || "").trim())?.acceptAcknowledgement(acknowledgement);
    return acknowledgement;
  }

  async function controlAcknowledgement(request) {
    return acceptControlAcknowledgement(await currentActorResponse(request));
  }

  function injectInput(payload) {
    return controlAcknowledgement(window.PortalResidentService.injectInput(payload));
  }

  function cancelInput(payload) {
    return controlAcknowledgement(window.PortalResidentService.cancelInput(payload));
  }

  function clearMailbox(payload) {
    return controlAcknowledgement(window.PortalResidentService.clearMailbox(payload));
  }

  // Mailbox organization (decision_15f7df737ed5): merge, split and reorder waiting messages.
  function mergeMailboxItems(payload) {
    return currentActorResponse(window.PortalResidentService.mergeMailboxItems(payload));
  }

  function splitMailboxItem(payload) {
    return currentActorResponse(window.PortalResidentService.splitMailboxItem(payload));
  }

  function reorderMailbox(payload) {
    return currentActorResponse(window.PortalResidentService.reorderMailbox(payload));
  }

  // The Mailbox tab: read what waits and what ran, and put a stopped or failed round back.
  function loadMailbox(residentId) {
    return currentActorResponse(window.PortalResidentService.mailbox(residentId));
  }

  function requeueMessage(payload) {
    return currentActorResponse(window.PortalResidentService.requeueMessage(payload));
  }

  function loadMessage(residentId, messageId, options = {}) {
    return currentActorResponse(window.PortalResidentService.message(residentId, messageId, options));
  }

  function loadSentPrompt(residentId, messageId) {
    return currentActorResponse(window.PortalResidentService.sentPrompt(residentId, messageId));
  }

  function previewPromptInjection(residentId, turn) {
    return currentActorResponse(window.PortalResidentService.promptInjectionPreview(residentId, turn));
  }

  function clone(value) {
    return value == null ? value : JSON.parse(JSON.stringify(value));
  }

  function isTransientSyncError(error) {
    const status = Number(error?.status || 0);
    return error?.code === "conversation_history_changed"
      || status === 408 || status === 429 || (status >= 500 && status <= 599)
      || (!status && (error instanceof TypeError || ["NetworkError", "TimeoutError", "AbortError"].includes(error?.name)));
  }

  let activeStreams = 0;
  let streamsPaused = false;
  function handlePortalReady(event) {
    for (const store of [...stores.values()]) {
      if (store.streamStarted) store.onPortalReady(event);
    }
  }

  function handlePortalResubscribed(event) {
    const added = new Set(event?.detail?.added_resident_ids || []);
    for (const store of [...stores.values()]) {
      if (store.streamStarted && added.has(store.residentId)) store.onStreamExtended();
    }
  }

  function handlePortalChange(event) {
    const detail = event?.detail || {};
    if (detail.snapshot_required) {
      handlePortalReady(event);
      return;
    }
    // Partition once in arrival order. Neither a Chat nor an input observer
    // needs to walk the events for every other Resident in the envelope.
    const byResident = new Map();
    for (const item of Array.isArray(detail.resident_events) ? detail.resident_events : []) {
      const id = String(item?.resident_id || "").trim();
      if (!stores.get(id)?.streamStarted) continue;
      if (!byResident.has(id)) byResident.set(id, []);
      byResident.get(id).push(item);
    }
    const residentIds = new Set(byResident.keys());
    for (const [residentId, scopes] of Object.entries(detail.resident_changes || {})) {
      if (Array.isArray(scopes) && (scopes.includes("identity") || scopes.includes("projection"))) {
        residentIds.add(residentId);
      }
    }
    for (const residentId of Object.keys(detail.projection_changes?.["resident-view-state"] || {})) {
      residentIds.add(residentId);
    }
    const viewerStateChangedForActor = Boolean(detail.projection_changes?.["resident-view-state"]?.current);
    if (viewerStateChangedForActor) {
      for (const residentId of stores.keys()) residentIds.add(residentId);
    }
    for (const residentId of residentIds) {
      const store = stores.get(residentId);
      if (store?.streamStarted) store.onPortalChange({ ...detail, resident_events: byResident.get(residentId) || [] });
    }
  }

  let stateReconciliationTimer = null;

  function updateVisibility(event) {
    if (event.type === "pageshow" && !event.persisted && !streamsPaused) return;
    streamsPaused = event.type === "pagehide" || document.hidden;
    if (!streamsPaused) reconcileSubscribedStates(event);
  }

  function reconcileSubscribedStates(event) {
    if (streamsPaused || document.hidden) return;
    const reason = event?.type === "focus" ? "focus"
      : event?.type === "visibilitychange" ? "visibilitychange" : "reconciliation_timer";
    const chatOnly = [];
    for (const store of stores.values()) {
      if (reason !== "reconciliation_timer") {
        for (const listener of store.inputListeners) listener({ snapshot_required: true });
      }
      if (store.refCount && store.snapshotOnResume) {
        store.snapshotOnResume = false;
        store.refreshSnapshotInBackground();
        if (!store.stateRefCount) continue;
      }
      if (store.recoveryRequested) store.scheduleRecovery(0);
      // Preserve state projections' existing grouped refresh and retry contract.
      if (store.stateRefCount) store.invalidateState(reason);
      else if (store.refCount) chatOnly.push(store);
    }
    // Reconcile Chat-only views in the same batch after an interrupted event stream.
    if (chatOnly.length) loadResidentStateSnapshots(chatOnly.map(store => store.residentId), {
      force: true, includeViewerState: false,
      readObservation: { consumer: "chat", reader_id: "chat-reconciliation", reasons: [reason] },
    }).catch(error => chatOnly.forEach(store => store.emitError(error)));
  }

  function retainEventStream(store) {
    if ((store.refCount || store.stateRefCount || store.inputListeners.size) && !store.releaseConversationInterest) {
      store.releaseConversationInterest = window.PortalEvents?.watchResident?.(store.residentId) || null;
    }
    if (!store.refCount && !store.stateRefCount && !store.inputListeners.size && store.releaseConversationInterest) {
      store.releaseConversationInterest();
      store.releaseConversationInterest = null;
    }
    if (store.streamStarted) return;
    store.streamStarted = true;
    activeStreams += 1;
    if (activeStreams !== 1) return;
    window.addEventListener("portal:change", handlePortalChange);
    window.addEventListener("portal:events-ready", handlePortalReady);
    window.addEventListener("portal:events-resubscribed", handlePortalResubscribed);
    streamsPaused = document.visibilityState === "hidden";
    document.addEventListener("visibilitychange", updateVisibility);
    window.addEventListener("pagehide", updateVisibility);
    window.addEventListener("pageshow", updateVisibility);
    window.addEventListener("focus", reconcileSubscribedStates);
    stateReconciliationTimer = window.setInterval(reconcileSubscribedStates, 120_000);
  }

  function releaseEventStream(store) {
    store.releaseConversationInterest?.();
    store.releaseConversationInterest = null;
    if (!store.streamStarted) return;
    store.streamStarted = false;
    activeStreams = Math.max(0, activeStreams - 1);
    if (activeStreams) return;
    window.removeEventListener("portal:change", handlePortalChange);
    window.removeEventListener("portal:events-ready", handlePortalReady);
    window.removeEventListener("portal:events-resubscribed", handlePortalResubscribed);
    document.removeEventListener("visibilitychange", updateVisibility);
    window.removeEventListener("pagehide", updateVisibility);
    window.removeEventListener("pageshow", updateVisibility);
    window.removeEventListener("focus", reconcileSubscribedStates);
    window.clearInterval(stateReconciliationTimer);
    stateReconciliationTimer = null;
  }

  function executionGate(value = {}) {
    const intake = String(value?.intake_state || "").trim().toLowerCase();
    const gate = value?.execution_gate || {};
    if (intake === "open") return { ...gate, state: "open", reason: "" };
    if (intake === "closed") {
      const reason = gate.state === "closed" && gate.reason === "quota_threshold"
        ? "quota_threshold" : "intake_closed";
      return { ...gate, state: "closed", reason };
    }
    return { state: "unknown", reason: "intake_unknown" };
  }

  function executionGateView(value = {}) {
    const gate = executionGate(value);
    const t = text => window.PortalI18n.t(text);
    const reasons = {
      intake_closed: "已关闭接单",
      intake_unknown: "状态未知",
      quota_threshold: "额度达到关闭阈值，已关闭接单",
    };
    const label = gate.state === "closed" ? "CLOSED" : gate.state === "unknown" ? t("执行状态未确认") : "";
    const reasonText = gate.state === "open" ? "" : t(reasons[gate.reason] || "执行保护状态尚未确认");
    return { ...gate, label, reasonText, text: label ? `${label} · ${reasonText}` : "" };
  }

  function mergeEventState(incoming) {
    const next = clone(incoming || {});
    next.execution_gate = executionGate(next);
    return next;
  }

  function mergeEventControls(incoming, state) {
    const next = clone(incoming || {});
    if (state?.intake_state === "open" && next.can_send === true && state.execution_gate?.state === "closed") {
      next.send_hint = "";
    }
    return next;
  }

  function finalizationFailureText(state) {
    if (state?.work_state !== "finalization_failed") return "";
    return [window.PortalI18n.t("收尾失败"), state.error].filter(Boolean).join(" · ");
  }

  function stateView(value = {}) {
    const source = value && typeof value === "object" ? value : {};
    const rawWorkState = String(source.work_state || "idle").trim().toLowerCase();
    const workState = ["queued", "running", "stopping", "finalization_failed"].includes(rawWorkState)
      ? rawWorkState
      : "idle";
    const intakeState = executionGate(source).state;
    const activeMessageId = String(source.active_message_id || "").trim();
    const rawWorkPhase = String(source.work_phase || "").trim().toLowerCase();
    const workPhase = ["starting_session", "waiting_capacity", "waiting_dispatch", "waiting_quota", "finalizing", "family_routing", "family_waiting"].includes(rawWorkPhase)
      ? rawWorkPhase
      : "";
    const familyState = source.family_activity?.work_state;
    const displayWorkState = workState !== "finalization_failed" && ["idle", "queued", "running"].includes(familyState)
      ? familyState : workState;
    return {
      ...source,
      execution_gate: executionGate(source),
      work_state: workState,
      status: displayWorkState === "stopping" ? "running" : displayWorkState,
      intake_state: intakeState,
      active_message_id: activeMessageId,
      work_phase: workPhase,
      queued_count: Math.max(0, Number(source.queued_count || 0)),
      display_work_state: displayWorkState,
      queued: displayWorkState === "queued",
      working: ["running", "stopping"].includes(displayWorkState),
    };
  }

  class ResidentStore {
    constructor(residentId) {
      this.residentId = String(residentId || "").trim();
      this.snapshot = null;
      this.queueReceiptRevision = 0;
      this.snapshotHistoryLimit = 0;
      this.cursor = null;
      this.loading = null;
      this.loadingForce = false;
      this.recovering = false;
      this.recoveryLoading = null;
      this.recoveryRequested = false;
      this.recoveryTimer = null;
      this.recoveryRetryMs = 1000;
      this.snapshotRetryTimer = null;
      this.snapshotRetryMs = 1000;
      this.snapshotOnResume = false;
      this.listeners = new Set();
      this.consumerObservations = new Map();
      this.refCount = 0;
      this.reloadRequested = false;
      this.pendingEvents = [];
      this.pendingLiveEvents = [];
      this.pendingAcknowledgements = [];
      this.streamStarted = false;
      this.releaseConversationInterest = null;
      this.historyLoading = null;
      this.historyWindow = null;
      this.historyRemoved = new Set();
      this.conversationRevision = 0;
      this.subscriptionRevision = 0;
      this.stateProjection = null;
      this.stateControls = null;
      this.viewerState = null;
      this.stateCursor = null;
      this.stateListeners = new Map();
      this.inputListeners = new Set();
      this.messageProjectionKey = {};
      this.stateRefCount = 0;
      this.pendingStateEvents = [];
      this.stateSnapshotLoaded = false;
      this.stateSnapshotUnavailable = false;
      this.stateLoading = null;
      this.stateReadCount = 0;
      this.submissions = new Map();
      this.submissionTimer = null;
    }

    submissionSnapshot() {
      if (!this.snapshot) return null;
      const snapshot = clone(this.snapshot);
      // Mailbox acceptance is not delivery into the conversation. Only the
      // server history supplies message rows; waiting inputs stay in queue.
      if (this.submissions.size) snapshot.local_submissions = [...this.submissions.values()].map(entry => ({
        ...clone(entry.preview), local_delivery: { state: entry.state, error: entry.error || "" },
      }));
      return snapshot;
    }

    submit(payload, { prepare, preview = {} } = {}) {
      const id = String(payload.message?.message_id || "");
      if (!id) return Promise.reject(new Error("message_id required"));
      const existing = this.submissions.get(id);
      if (existing) return existing.promise;
      const entry = { payload: clone(payload), prepare, state: "sending", settled: false,
        preview: { ...clone(payload.message), created_at: new Date().toISOString(), ...clone(preview) } };
      // Bind admission retries to the original request, even when the server
      // normalizes its message ID. The Service otherwise generates a new key.
      if (!String(entry.payload.idempotency_key || "").trim()) {
        entry.payload.idempotency_key = `portal-deliver:${this.residentId}:${id}`;
      }
      entry.promise = new Promise((resolve, reject) => { entry.resolve = resolve; entry.reject = reject; });
      this.submissions.set(id, entry);
      this.emit({ type: "submission", snapshot: this.snapshot });
      this.pumpSubmissions();
      return entry.promise;
    }

    settleSubmission(entry, acknowledgement, error = null) {
      if (entry.settled) return;
      window.clearTimeout(entry.confirmationDeadline);
      entry.settled = true;
      if (error) {
        error.localSubmission = true;
        entry.reject(error);
      } else entry.resolve(acknowledgement);
      queueMicrotask(() => this.pumpSubmissions());
    }

    reconcileSubmissions() {
      if (!this.snapshot) return;
      for (const [id, entry] of this.submissions) {
        const messageId = entry.receiptMessageId || id;
        const message = this.snapshot.messages?.find(item => item.message_id === messageId);
        const input = this.snapshot.input_states?.find(item => item.message_id === messageId);
        const queued = this.snapshot.queue?.items?.find(item => item.message_id === messageId);
        if (!message && !input && !queued) continue;
        this.settleSubmission(entry, { resident_id: this.residentId,
          ...(message ? { message } : {}), ...(input ? { input_state: input } : {}) });
        if (message || queued || ["cancelled", "failed", "completed"].includes(input?.state)) {
          this.submissions.delete(id);
        } else {
          entry.state = "accepted";
          entry.error = "";
        }
      }
    }

    pumpSubmissions() {
      const entry = [...this.submissions.values()].find(item => !item.settled);
      if (!entry || entry.started) return;
      entry.started = true;
      const revision = actorRevision;
      // Preparation can be async; reserve its position before awaiting it.
      Promise.resolve().then(async () => {
        if (entry.prepare) await entry.prepare(entry.payload, clone(this.snapshot));
        entry.prepared = true;
        if (revision !== actorRevision) return;
        entry.dispatched = true;
        return currentActorResponse(window.PortalResidentService.sendInput(entry.payload));
      }).then(result => {
        if (revision !== actorRevision || !result) return;
        // Only this request's verified receipt can associate a local ID with
        // a normalized server ID. Keep the request payload/key for retries;
        // reconcile and display use the committed identity from here on.
        entry.receiptMessageId = submissionReceiptId(result, this.residentId);
        entry.preview.message_id = entry.receiptMessageId;
        entry.state = "accepted";
        this.settleSubmission(entry, result);
        acceptControlAcknowledgement(result);
        this.emit({ type: "submission", snapshot: this.snapshot });
      }).catch(error => {
        if (revision !== actorRevision || entry.settled) return;
        const status = Number(error?.status || 0);
        const uncertain = entry.dispatched && (!status || status === 408 || status >= 500);
        entry.state = uncertain ? "confirming" : "failed";
        entry.error = String(error.message || error);
        if (uncertain) {
          entry.confirmationDeadline = window.setTimeout(() => {
            if (entry.settled || revision !== actorRevision) return;
            entry.state = "unconfirmed";
            this.settleSubmission(entry, null, new Error(window.PortalI18n.t("发送结果未确认，可重试原消息")));
            this.emit({ type: "submission", snapshot: this.snapshot });
          }, 30000);
          this.scheduleSubmissionCheck();
        }
        else this.settleSubmission(entry, null, error);
        this.emit({ type: "submission", snapshot: this.snapshot });
      });
    }

    scheduleSubmissionCheck() {
      if (this.submissionTimer !== null || !this.refCount) return;
      this.submissionTimer = window.setTimeout(() => {
        this.submissionTimer = null;
        this.checkSubmissions();
      }, 2000);
    }

    async checkSubmissions() {
      const revision = actorRevision;
      for (const [id, entry] of this.submissions) {
        if (entry.state !== "confirming" || entry.checking) continue;
        entry.checking = true;
        try {
          const input = await window.PortalResidentService.inputState(this.residentId, id);
          if (revision !== actorRevision || this.submissions.get(id) !== entry) return;
          if (input?.message_id !== id) throw new Error("Input identity mismatch");
          this.acceptAcknowledgement({ resident_id: this.residentId, input_state: input });
          // The input lookup proves receipt; obtain its authoritative queue and
          // conversation projection rather than inventing either locally.
          this.load({ force: true }).catch(() => {});
        } catch (_) {
          // The server can commit a different message ID. Resolve that identity
          // from this actor's original mutation receipt, without sending again.
          if (revision !== actorRevision || this.submissions.get(id) !== entry) return;
          try {
            const receipt = await window.PortalResidentService.deliveryExecution(entry.payload.idempotency_key);
            if (revision !== actorRevision || this.submissions.get(id) !== entry) return;
            if (receipt.instruction !== "DeliverMessage" || receipt.status !== "committed") continue;
            const refs = receipt.references;
            entry.receiptMessageId = submissionReceiptId(refs, this.residentId);
            entry.preview.message_id = entry.receiptMessageId;
            entry.state = "accepted";
            this.settleSubmission(entry, refs);
            this.emit({ type: "submission", snapshot: this.snapshot });
            this.load({ force: true }).catch(() => {});
          } catch {
            // An unavailable receipt is inconclusive. The deadline enables an
            // explicit retry with the original payload and idempotency key.
          }
        } finally { entry.checking = false; }
      }
      if ([...this.submissions.values()].some(entry => entry.state === "confirming")) this.scheduleSubmissionCheck();
    }

    retrySubmission(id) {
      const entry = this.submissions.get(id);
      if (!entry || !["failed", "unconfirmed"].includes(entry.state)) return Promise.resolve();
      this.submissions.delete(id);
      return this.submit(entry.payload, { preview: entry.preview, prepare: entry.prepared ? null : entry.prepare });
    }

    dismissSubmission(id) {
      if (!["failed", "unconfirmed"].includes(this.submissions.get(id)?.state)) return;
      this.submissions.delete(id);
      this.emit({ type: "submission", snapshot: this.snapshot });
    }

    subscribe(listener) {
      const alreadyAttached = this.refCount > 0;
      this.listeners.add(listener);
      this.refCount += 1;
      touchStore(this);
      this.startStream();
      if (alreadyAttached && this.snapshot) {
        listener({ type: "snapshot", snapshot: this.submissionSnapshot() });
      }
      if ([...this.submissions.values()].some(entry => entry.state === "confirming")) this.scheduleSubmissionCheck();
      return () => {
        if (!this.listeners.delete(listener)) return;
        this.refCount = Math.max(0, this.refCount - 1);
        if (!this.refCount) {
          retainSnapshot(this);
          this.subscriptionRevision += 1;
          window.clearTimeout(this.submissionTimer);
          this.submissionTimer = null;
          this.resetConversationRequests();
          this.snapshot = null;
          this.cursor = null;
          this.pendingEvents = [];
          this.pendingLiveEvents = [];
          this.pendingAcknowledgements = [];
          if (!this.stateRefCount && !this.inputListeners.size) this.stopStream();
          else this.startStream();
        }
      };
    }

    dispose() {
      resumeSnapshots.delete(this.residentId);
      this.subscriptionRevision += 1;
      this.resetConversationRequests();
      this.stopStream();
      stores.delete(this.residentId);
    }

    resetHistoryWindow() {
      this.conversationRevision += 1;
      this.historyWindow = null;
      this.historyLoading = null;
      this.historyRemoved.clear();
    }

    resetConversationRequests() {
      this.resetHistoryWindow();
      this.snapshotHistoryLimit = 0;
      if (this.recoveryTimer !== null) window.clearTimeout(this.recoveryTimer);
      if (this.snapshotRetryTimer !== null) window.clearTimeout(this.snapshotRetryTimer);
      if (this.projectionRefreshTimer) window.clearTimeout(this.projectionRefreshTimer);
      this.recoveryTimer = null;
      this.snapshotRetryTimer = null;
      this.projectionRefreshTimer = null;
      this.snapshotRetryMs = 1000;
      this.snapshotOnResume = false;
      this.recoveryLoading = null;
      this.recoveryRequested = false;
      this.recovering = false;
      this.recoveryRetryMs = 1000;
      this.loading = null;
      this.loadingForce = false;
      this.reloadRequested = false;
      this.historyLoading = null;
    }

    subscribeState(listener, includeViewerState) {
      this.stateListeners.set(listener, includeViewerState);
      this.stateRefCount += 1;
      this.startStream();
      if (this.stateProjection && this.stateSnapshotLoaded) {
        listener({
          type: "snapshot",
          resident_id: this.residentId,
          state: this.stateProjection,
          cursor: Number(this.stateCursor || 0),
        });
      }
      return () => {
        if (!this.stateListeners.delete(listener)) return;
        this.stateRefCount = Math.max(0, this.stateRefCount - 1);
        if (!this.refCount && !this.stateRefCount && !this.inputListeners.size) this.stopStream();
        if (!this.refCount && !this.stateRefCount) this.stateSnapshotLoaded = false;
      };
    }

    emit(value) {
      if (value.snapshot) {
        // A full replacement, acknowledgement or local submission can change
        // message associations even without a message event. Never reuse those.
        if (!["event", "state_snapshot"].includes(value.type)
          || this.pendingAcknowledgements.length || this.submissions.size) this.messageProjectionKey = {};
        this.reconcileSubmissions();
        value = { ...value, messageProjectionKey: this.messageProjectionKey, snapshot: this.submissionSnapshot() };
      }
      for (const listener of this.listeners) {
        try {
          listener(value);
        } catch (error) {
          console.error(window.PortalI18n.t("Resident protocol subscriber failed"), error);
        }
      }
    }

    emitError(error) {
      if ([401, 403, 404].includes(Number(error?.status)) || error?.code === "resident.deleted") {
        resumeSnapshots.delete(this.residentId);
        this.snapshot = null;
        this.resetHistoryWindow();
      }
      this.emit({ type: "error", error });
    }

    emitState(value) {
      if (!this.stateListeners.size) return;
      // Only internal projections subscribe here. State is replaced as a
      // unit. Copy at the public listener/read boundary, once per result.
      const update = {
        ...value,
        resident_id: this.residentId,
        state: this.stateProjection || {},
        cursor: Number(this.stateCursor || 0),
      };
      for (const [listener, includeViewerState] of this.stateListeners) {
        if (value.reason === "viewer-state" && !includeViewerState) continue;
        try {
          listener(update);
        } catch (error) {
          console.error(window.PortalI18n.t("Resident state subscriber failed"), error);
        }
      }
    }

    acceptStateSnapshot(state, cursor, viewerState, controls, latestInput) {
      const nextCursor = Number(cursor || 0);
      const older = Number.isFinite(this.stateCursor) && nextCursor < this.stateCursor;
      if (!older) {
        this.stateProjection = mergeEventState(state);
        if (latestInput !== undefined) this.latestInputStatus = latestInput?.state || "";
        if (controls) this.stateControls = mergeEventControls(controls, state);
        if (this.snapshot && controls && nextCursor >= this.cursor) {
          this.snapshot.state = clone(this.stateProjection);
          this.snapshot.controls = clone(this.stateControls);
          this.emit({ type: "state_snapshot", snapshot: this.snapshot });
        }
      }
      // Reading a conversation changes its viewer row independently of the
      // execution stream. Neither sequence can order the other one's results.
      if (typeof viewerState?.unread === "boolean"
        && Number(viewerState.read_revision ?? 0) >= Number(this.viewerState?.read_revision ?? 0)) {
        this.viewerState = clone(viewerState);
      }
      this.stateCursor = older ? this.stateCursor : nextCursor;
      this.stateSnapshotLoaded = true;
      this.stateSnapshotUnavailable = false;
      const pending = this.pendingStateEvents;
      this.pendingStateEvents = [];
      for (const event of pending) {
        const eventCursor = Number(event?.cursor || 0);
        if (eventCursor <= this.stateCursor) continue;
        this.applyStateEvent(event);
      }
      // A missed final SSE event has no successor to expose its gap. The
      // normal state calibration still carries the conversation high-water
      // mark: recover from the Chat cursor without advancing it past messages.
      if (this.snapshot && this.cursor != null && nextCursor > this.cursor) {
        this.scheduleRecovery(0);
      }
      this.emitState({ type: "snapshot" });
    }

    acceptUnavailableStateSnapshot() {
      // ListResidentStates omits targets that are not visible. Absence does not
      // establish deletion or idle state; clear only this state projection.
      this.stateSnapshotLoaded = false;
      this.stateSnapshotUnavailable = true;
      this.latestInputStatus = "";
      this.stateProjection = null;
      this.stateControls = null;
      this.viewerState = null;
      this.stateCursor = null;
      this.pendingStateEvents = [];
      this.emitState({ type: "unavailable" });
    }

    applyStateEvent(event, { emit = true } = {}) {
      if (String(event?.event_type || "") !== "resident.state.changed") return;
      if (!Number.isFinite(this.stateCursor)) {
        this.pendingStateEvents.push(clone(event));
        return;
      }
      const cursor = Number(event?.cursor || 0);
      if (!Number.isSafeInteger(cursor) || cursor < 0) {
        this.emitState({ type: "invalid", reason: "invalid_cursor" });
        return;
      }
      if (cursor <= this.stateCursor) return;
      if (
        event?.payload_omitted === true || !event?.payload?.state
          || typeof event.payload.state !== "object"
      ) {
        this.emitState({ type: "invalid", reason: "payload_omitted" });
        return;
      }
      if (this.stateProjection?.family_activity && !event.payload.state.family_activity) {
        // Canonical events describe the facade's own queue, not the Family.
        this.scheduleProjectionRefresh();
        return;
      }
      this.stateCursor = cursor;
      this.stateProjection = mergeEventState(event?.payload?.state);
      if (event.payload.input_state?.state) this.latestInputStatus = event.payload.input_state.state;
      this.stateControls = mergeEventControls(event.payload.controls, event.payload.state);
      if (emit) this.emitState({ type: "event", event: clone(event) });
    }

    invalidateState(reason) {
      if (reason === "viewer-state" && ![...this.stateListeners.values()].includes(true)) {
        // A viewer receipt never changes the execution controls. A later
        // Mailbox reader must fetch its viewer row before displaying it.
        this.viewerState = null;
        return;
      }
      this.stateSnapshotLoaded = false;
      if (this.stateRefCount) this.emitState({ type: "invalid", reason });
    }

    async load({ force = false, historyLimit, resume = false } = {}) {
      const subscriptionRevision = this.subscriptionRevision;
      await window.PortalIdentity?.load?.();
      // Initial Identity.load itself emits identity-changed. Establish the
      // actor/window generation after it settles, but never revive a released
      // subscription that happened to be waiting for that same initialization.
      if (subscriptionRevision !== this.subscriptionRevision) throw new DOMException("Resident request superseded", "AbortError");
      const requestConversationRevision = this.conversationRevision;
      // Serialize page admission with snapshot replacement. A successful page
      // expands the user's window before recovery determines its lower bound.
      if (this.historyLoading) {
        const revision = this.conversationRevision, actor = actorRevision;
        await this.historyLoading.catch(() => {});
        if (revision !== this.conversationRevision || actor !== actorRevision) throw new DOMException("Resident request superseded", "AbortError");
      }
      // Identity initialization can resume a reader and an internal recovery
      // together. Reuse that reader's depth after the identity wait settles;
      // only an explicit request for more history expands the shared snapshot.
      historyLimit ??= this.loadingHistoryLimit || this.snapshotHistoryLimit || 200;
      const saved = resumeSnapshots.get(this.residentId);
      resumeSnapshots.delete(this.residentId);
      if (resume && !force && !this.snapshot && saved && Date.now() - saved.at < RESUME_TTL_MS) {
        if (saved.limit >= historyLimit) {
          this.snapshot = saved.snapshot;
          this.resumeSnapshotAt = saved.at;
          this.snapshot.cache_restored = true;
          // Cached capabilities are not current authorization. Keep the
          // restored body readable while waiting for fresh controls.
          this.snapshot.controls = { can_send: false, can_stop: false };
          this.snapshotHistoryLimit = saved.limit;
          this.historyWindow = saved.historyWindow;
          this.cursor = Number(this.snapshot.cursor || 0);
          // The opting-in Panel starts authoritative refresh after installing
          // its subscription, including its unavailable-target handler.
        }
      }
      if (this.snapshot && !force && this.snapshotHistoryLimit >= historyLimit) return clone(this.snapshot);
      if (this.loading) {
        if (historyLimit > this.loadingHistoryLimit) {
          await this.loading;
          return this.load({ force, historyLimit });
        }
        if (force && !this.loadingForce) this.reloadRequested = true;
        return this.loading;
      }
      this.loadingHistoryLimit = historyLimit;
      this.loadingForce = force;
      this.recovering = this.loadingForce;
      const requestActorRevision = actorRevision;
      const current = () => requestActorRevision === actorRevision
        && requestConversationRevision === this.conversationRevision && this.loading === request;
      const readSnapshot = async () => {
        // Pages are separate reads, so their boundary can disappear mid-walk.
        // Restart from a fresh head, retaining the user's opaque window. Never
        // install a partial walk or retry an authorization/target error.
        for (let attempt = 0; ; attempt++) {
          const snapshot = await window.PortalResidentService.snapshot(this.residentId, { historyLimit });
          if (!current()) throw new DOMException("Resident request superseded", "AbortError");
          if (String(snapshot?.resident?.resident_id || "") !== this.residentId) {
            throw new Error("Resident Snapshot target mismatch");
          }
          if (!this.refCount) return snapshot;
          try {
            return await this.restoreHistoryWindow(snapshot, current);
          } catch (error) {
            if (!current()) throw new DOMException("Resident request superseded", "AbortError");
            if (error?.code !== "conversation_history_changed" || attempt >= 2) throw error;
          }
        }
      };
      const request = Promise.resolve()
        .then(async () => {
          let snapshot, revision;
          do {
            revision = this.queueReceiptRevision;
            snapshot = await readSnapshot();
            if (!current()) throw new DOMException("Resident request superseded", "AbortError");
            // A queue receipt can be unversioned. A read started before that
            // receipt cannot establish the post-action queue, even at equal cursor.
          } while (revision !== this.queueReceiptRevision);
          if (String(snapshot?.resident?.resident_id || "") !== this.residentId) {
            throw new Error("Resident Snapshot target mismatch");
          }
          if (!this.refCount) return clone(snapshot);
          if (!current()) throw new DOMException("Resident request superseded", "AbortError");
          if (this.historyWindow && this.historyWindow.source !== String(snapshot.family_history?.resident_id || "")) this.historyWindow = null;
          // Keep the loaded Chat head if a full response predates events already applied.
          if (this.snapshot && Number(snapshot.cursor) < this.cursor) {
            snapshot = this.snapshot;
          } else {
            this.snapshotHistoryLimit = historyLimit;
          }
          this.snapshot = clone(snapshot);
          if (this.snapshotRetryTimer !== null) window.clearTimeout(this.snapshotRetryTimer);
          this.snapshotRetryTimer = null;
          this.snapshotRetryMs = 1000;
          this.cursor = Number(snapshot?.cursor || 0);
          if (this.cursor < this.stateCursor) {
            this.snapshot.state = clone(this.stateProjection);
            this.snapshot.controls = clone(this.stateControls || {});
          } else {
            this.snapshot.state = mergeEventState(snapshot.state);
            this.snapshot.controls = mergeEventControls(snapshot.controls, snapshot.state);
            this.stateControls = clone(this.snapshot.controls);
          }
          this.acceptStateSnapshot(this.snapshot.state, this.cursor, undefined, undefined,
            this.snapshot.input_states?.at(-1));
          this.reapplyAcknowledgements();
          touchStore(this);
          const pending = this.pendingEvents;
          this.pendingEvents = [];
          for (const event of pending) {
            const eventCursor = Number(event?.cursor || 0);
            if (eventCursor <= this.cursor) continue;
            if (event?.payload_omitted === true || eventCursor !== this.cursor + 1) {
              this.recoveryRequested = true;
              break;
            }
            this.applyEvent(event);
          }
          // Live events that arrived while this Snapshot loaded are at least as new.
          const live = this.pendingLiveEvents;
          this.pendingLiveEvents = [];
          for (const event of live) this.applyLivePayload(event);
          this.recovering = false;
          this.emit({ type: "snapshot", snapshot: this.snapshot });
          return clone(this.snapshot);
        })
        .catch(error => {
          if (requestActorRevision !== actorRevision || this.loading !== request) throw error;
          this.recovering = false;
          this.emitError(error);
          throw error;
        })
        .finally(() => {
          if (this.loading !== request) return;
          this.loading = null;
          this.loadingForce = false;
          if (!this.reloadRequested) return;
          this.reloadRequested = false;
          this.load({ force: true, historyLimit }).catch(() => {});
        });
      this.loading = request;
      request.finally(() => {
        if (requestActorRevision === actorRevision && this.recoveryRequested) this.scheduleRecovery(0);
      }).catch(() => {});
      return request;
    }

    stopStream() {
      releaseEventStream(this);
      scheduleTrim();
    }

    startStream() {
      if (!this.refCount && !this.stateRefCount && !this.inputListeners.size) return;
      retainEventStream(this);
    }

    onPortalReady(event) {
      if (event?.detail?.snapshot_required !== true) return;
      if (streamsPaused) {
        if (this.refCount) this.snapshotOnResume = true;
        return;
      }
      for (const listener of this.inputListeners) listener({ snapshot_required: true });
      this.invalidateState("stream_reset");
      if (!this.refCount) return;
      this.refreshSnapshotInBackground();
    }

    // The stream carries this Resident's events only from now on; what happened
    // since its Snapshot comes from the event log.
    onStreamExtended() {
      if (streamsPaused) return;
      for (const listener of this.inputListeners) listener({ snapshot_required: true });
      if (this.stateRefCount) this.invalidateState("subscription");
      if (this.refCount) this.scheduleRecovery(0);
    }

    scheduleProjectionRefresh() {
      if ((!this.refCount && !this.stateRefCount) || this.projectionRefreshTimer) return;
      // A member's live activity arrives in bursts; one reload covers each burst.
      this.projectionRefreshTimer = window.setTimeout(() => {
        this.projectionRefreshTimer = null;
        this.invalidateState("projection");
        // The in-flight response may predate this member's progress. Forced
        // loads share that request, so remember to fetch again after it settles.
        if (this.loading) this.reloadRequested = true;
        this.refreshSnapshotInBackground();
      }, 400);
    }

    refreshSnapshotInBackground() {
      if (!this.refCount) return;
      if (streamsPaused) {
        this.snapshotOnResume = true;
        return;
      }
      const requestActorRevision = actorRevision;
      this.load({ force: true }).catch(error => {
        if (requestActorRevision !== actorRevision || !this.refCount
          || !isTransientSyncError(error) || this.snapshotRetryTimer !== null) return;
        const delay = this.snapshotRetryMs;
        this.snapshotRetryMs = Math.min(delay * 2, 10000);
        this.snapshotRetryTimer = window.setTimeout(() => {
          this.snapshotRetryTimer = null;
          this.refreshSnapshotInBackground();
        }, delay);
      });
    }

    onPortalChange(detail) {
      if (streamsPaused) {
        // BroadcastChannel can still deliver another tab's events. A cursor
        // check repairs the log, but identity and Family changes need a snapshot.
        const scopes = detail.resident_changes?.[this.residentId];
        if (this.refCount && (scopes?.includes("identity") || scopes?.includes("projection")
          || detail.resident_events.some(item => item.event_type === "conversation.context.cleared"))) {
          this.snapshotOnResume = true;
        }
        return;
      }
      for (const listener of this.inputListeners) listener(detail);
      if (detail.projection_changes?.["resident-view-state"]?.[this.residentId]
        || detail.projection_changes?.["resident-view-state"]?.current) {
        this.invalidateState("viewer-state");
      }
      if (detail.resident_changes?.[this.residentId]?.includes("identity") && this.refCount) {
        this.refreshSnapshotInBackground();
      }
      // A Family facade shows its members' replies (decision_44cf587c1721):
      // they change when a member works on a relayed message.
      if (detail.resident_changes?.[this.residentId]?.includes("projection")) {
        this.scheduleProjectionRefresh();
      }
      for (let event of detail.resident_events) {
        if (event.live === true) {
          this.applyLiveEvent(event);
          continue;
        }
        if (event.event_type === "resident.input.state.changed") {
          const inputState = String(event.payload?.input_state?.state || "");
          if (["completed", "failed", "cancelled"].includes(inputState)) {
            this.invalidateState("completion");
          }
          // A facade message closes when the Router relays it; its member appears in the projection.
          if (this.snapshot?.family_facade) this.scheduleProjectionRefresh();
        }
        if (event.event_type === "resident.state.changed") {
          const controls = event.payload?.controls;
          const completeControls = controls
            && typeof controls.can_send === "boolean"
            && typeof controls.can_stop === "boolean"
            && typeof controls.disabled_reason === "string"
            && typeof controls.send_hint === "string";
          if (!completeControls || !event.payload?.state) event = { ...event, payload: undefined, payload_omitted: true };
        }
        if (this.refCount || this.stateRefCount) this.applyStateEvent(event);
        // State and Chat are projections of the same ordered event stream,
        // but either Snapshot may be loading independently.
        if (!this.refCount) continue;
        if (this.cursor != null && Number(event.cursor) <= this.cursor) continue;
        if (event.event_type === "conversation.context.cleared" && Number(event.cursor) > (this.cursor ?? -1)) {
          // In particular, a cleared AMA facade no longer exposes personal
          // history. Cancel pages based on that obsolete continuation first.
          this.resetHistoryWindow();
          if (this.loading) this.reloadRequested = true;
          this.refreshSnapshotInBackground();
        }
        if (
          !this.snapshot
          || this.cursor == null
          || this.recovering
          || event?.payload_omitted === true
        ) {
          this.pendingEvents.push(clone(event));
          if (this.snapshot && this.cursor != null) {
            this.scheduleRecovery(event?.payload_omitted === true ? 0 : 250);
          }
          continue;
        }
        try {
          this.applyEvent(event);
        } catch (_error) {
          this.pendingEvents.push(clone(event));
          this.scheduleRecovery(0);
        }
      }
    }

    // A live event carries current observation state (activities). It is not
    // in the event log and never moves the cursor.
    applyLiveEvent(event) {
      if (!this.refCount) return;
      if (event?.payload_omitted === true) {
        this.refreshSnapshotInBackground();
        return;
      }
      if (!this.snapshot || this.cursor == null || this.loading) {
        this.pendingLiveEvents.push(clone(event));
        return;
      }
      this.applyLivePayload(event);
      this.emit({ type: "event", event: clone(event), snapshot: this.snapshot });
    }

    applyLivePayload(event) {
      if (String(event?.event_type || "") === "resident.activity.changed") {
        this.snapshot.activities = clone(event?.payload?.activities || []);
      }
    }

    scheduleRecovery(delay = 250) {
      if (!this.refCount) return;
      this.recoveryRequested = true;
      if (streamsPaused || !this.snapshot || this.cursor == null || this.loading || this.recoveryLoading) return;
      const wait = Math.max(0, Number(delay || 0));
      if (this.recoveryTimer !== null) {
        if (wait > 0) return;
        window.clearTimeout(this.recoveryTimer);
        this.recoveryTimer = null;
      }
      this.recoveryTimer = window.setTimeout(() => {
        this.recoveryTimer = null;
        if (!streamsPaused) this.recoverEvents().catch(() => {});
      }, wait);
    }

    recoverEvents() {
      if (!this.snapshot || this.cursor == null) return this.load({ force: true });
      if (this.loading) {
        this.recoveryRequested = true;
        return this.loading;
      }
      if (this.recoveryLoading) {
        this.recoveryRequested = true;
        return this.recoveryLoading;
      }
      this.recoveryRequested = false;
      this.recovering = true;
      const afterCursor = Number(this.cursor || 0);
      const requestActorRevision = actorRevision;
      let retryDelay = 0;
      const isCurrent = () => requestActorRevision === actorRevision && this.recoveryLoading === request;
      const request = window.PortalResidentService.events(this.residentId, {
        afterCursor,
        limit: 500,
      })
        .then(payload => {
          if (!isCurrent()) throw new DOMException("Resident request superseded", "AbortError");
          if (String(payload?.resident_id || "") !== this.residentId) {
            throw new Error("Resident Event recovery target mismatch");
          }
          const events = (Array.isArray(payload?.events) ? payload.events : [])
            .slice()
            .sort((left, right) => Number(left?.cursor || 0) - Number(right?.cursor || 0));
          const highWatermark = Number(payload?.high_watermark ?? payload?.cursor ?? 0);
          let expectedCursor = this.cursor;
          for (const event of events) {
            const cursor = Number(event?.cursor || 0);
            if (cursor <= expectedCursor) continue;
            if (cursor !== expectedCursor + 1 || event?.payload_omitted === true) {
              this.recoveryRequested = false;
              return this.load({ force: true });
            }
            expectedCursor = cursor;
          }
          if (expectedCursor === this.cursor && highWatermark > this.cursor) {
            this.recoveryRequested = false;
            return this.load({ force: true });
          }
          for (const event of events) {
            const eventCursor = Number(event?.cursor || 0);
            if (eventCursor <= this.cursor) continue;
            this.applyStateEvent(event, { emit: false });
            try {
              this.applyEvent(event, { emit: false });
            } catch (_error) {
              this.recoveryRequested = false;
              return this.load({ force: true });
            }
          }
          const pendingCursor = this.pendingEvents.reduce(
            (latest, event) => Math.max(latest, Number(event?.cursor || 0)),
            0,
          );
          this.pendingEvents = [];
          if (highWatermark > this.cursor || pendingCursor > this.cursor) {
            this.recoveryRequested = true;
          }
          touchStore(this);
          this.emitState({ type: "recovery" });
          this.emit({ type: "recovery", snapshot: this.snapshot });
          return clone(this.snapshot);
        })
        .then(value => {
          if (isCurrent()) this.recoveryRetryMs = 1000;
          return value;
        })
        .catch(error => {
          if (!isCurrent()) throw error;
          const transient = isTransientSyncError(error);
          this.recoveryRequested = transient;
          if (transient) {
            retryDelay = this.recoveryRetryMs;
            this.recoveryRetryMs = Math.min(this.recoveryRetryMs * 2, 10000);
          }
          this.emitError(error);
          throw error;
        })
        .finally(() => {
          if (this.recoveryLoading !== request) return;
          this.recoveryLoading = null;
          this.recovering = false;
          if (this.recoveryRequested) this.scheduleRecovery(retryDelay);
        });
      this.recoveryLoading = request;
      return request;
    }

    acceptAcknowledgement(value) {
      const acknowledgement = value && typeof value === "object" ? value : {};
      if (String(acknowledgement.resident_id || "") !== this.residentId) return;
      if (acknowledgement.queue && acknowledgement.cursor == null) this.queueReceiptRevision++;
      if (!this.snapshot) {
        if (acknowledgement.state && typeof acknowledgement.state === "object") {
          this.acceptStateSnapshot(acknowledgement.state, acknowledgement.cursor, undefined, acknowledgement.controls);
        }
        return;
      }
      const cursor = Number(acknowledgement.cursor ?? this.cursor);
      if (cursor < this.cursor) return;
      if (Number.isFinite(cursor) && cursor > this.cursor) {
        const messageId = String(acknowledgement.message_id || acknowledgement.input_state?.message_id || "");
        this.pendingAcknowledgements = this.pendingAcknowledgements.filter(item => (
          item.cursor !== cursor
          || String(item.message_id || item.input_state?.message_id || "") !== messageId
        ));
        this.pendingAcknowledgements.push({ ...clone(acknowledgement), cursor });
        this.pendingAcknowledgements.sort((left, right) => left.cursor - right.cursor);
      }
      this.applyAcknowledgedProjection(acknowledgement);
      this.reapplyAcknowledgements();
      if (acknowledgement.state && typeof acknowledgement.state === "object") {
        this.acceptStateSnapshot(acknowledgement.state, cursor, undefined, acknowledgement.controls);
      }
      this.emit({
        type: "acknowledgement",
        acknowledgement: clone(acknowledgement),
        snapshot: this.snapshot,
      });
    }

    reapplyAcknowledgements() {
      // A receipt describes a newer committed projection, not a contiguous
      // event history. Replay older events without rolling controls back or
      // advancing the message cursor past events that have not arrived yet.
      this.pendingAcknowledgements = this.pendingAcknowledgements.filter(
        acknowledgement => acknowledgement.cursor > this.cursor,
      );
      for (const acknowledgement of this.pendingAcknowledgements) {
        this.applyAcknowledgedProjection(acknowledgement);
      }
    }

    applyAcknowledgedProjection(acknowledgement) {
      this.historyMergeIndexes?.delete(this.snapshot);
      if (acknowledgement.state && typeof acknowledgement.state === "object" && Number(acknowledgement.cursor ?? this.cursor) >= this.stateCursor) {
        this.snapshot.controls = mergeEventControls(acknowledgement.controls, acknowledgement.state);
        this.snapshot.state = mergeEventState(acknowledgement.state);
      }
      const inputState = acknowledgement.input_state;
      if (inputState?.message_id) {
        if (!Array.isArray(this.snapshot.input_states)) this.snapshot.input_states = [];
        const next = clone(inputState);
        const index = this.snapshot.input_states.findIndex(
          item => String(item?.message_id || "") === String(next.message_id)
        );
        if (index < 0) this.snapshot.input_states.push(next);
        else this.snapshot.input_states[index] = mergeInputState(this.snapshot.input_states[index], next);
      }
      if (acknowledgement.queue && typeof acknowledgement.queue === "object") {
        this.snapshot.queue = clone(acknowledgement.queue);
      }
      const acceptedMessage = acknowledgement.message;
      const acceptedInputState = String(inputState?.state || "").trim().toLowerCase();
      if (acceptedMessage?.message_id && acceptedInputState !== "queued") {
        const messageId = String(acceptedMessage.message_id);
        const index = this.snapshot.messages.findIndex(
          message => String(message?.message_id || "") === messageId,
        );
        if (index < 0) this.snapshot.messages.push(clone(acceptedMessage));
        else this.snapshot.messages[index] = clone(acceptedMessage);
      }
    }

    applyEvent(event, { emit = true } = {}) {
      this.historyMergeIndexes?.delete(this.snapshot);
      if (!this.snapshot || this.cursor == null) {
        throw new Error("Resident Event arrived before Snapshot");
      }
      const cursor = Number(event?.cursor || 0);
      if (cursor !== this.cursor + 1) {
        throw new Error(
          `Resident Event cursor gap: expected ${this.cursor + 1}, received ${cursor}`
        );
      }
      const payload = event?.payload && typeof event.payload === "object"
        ? event.payload
        : {};
      // Only these two mutations leave every message-projection dependency
      // (messages, input work, receiving queue, Family policy) untouched.
      if (!["resident.state.changed", "resident.runtime_settings.changed"].includes(event?.event_type)) {
        this.messageProjectionKey = {};
      }
      switch (String(event?.event_type || "")) {
        case "conversation.message.appended":
          if (!payload.message?.message_id) throw new Error("Message append is incomplete");
          {
            const messageId = String(payload.message.message_id);
            const index = this.snapshot.messages.findIndex(
              message => String(message?.message_id || "") === messageId,
            );
            if (index < 0) this.snapshot.messages.push(clone(payload.message));
            else this.snapshot.messages[index] = mergeMessageAssociations(this.snapshot.messages[index], payload.message);
          }
          break;
        case "conversation.message.updated": {
          const messageId = String(payload.message_id || payload.message?.message_id || "");
          const index = this.snapshot.messages.findIndex(
            message => String(message?.message_id || "") === messageId
          );
          if (payload.removed === true && this.historyLoading) this.historyRemoved.add(messageId);
          // A fresh page may already omit a deletion buffered during recovery.
          if (index < 0 && payload.removed === true) break;
          if (index < 0) throw new Error(`Message update target is absent: ${messageId}`);
          if (payload.removed === true) this.snapshot.messages.splice(index, 1);
          else if (payload.message?.message_id) this.snapshot.messages[index] = mergeMessageAssociations(this.snapshot.messages[index], payload.message);
          else throw new Error("Message update is incomplete");
          break;
        }
        case "conversation.context.cleared":
          if (this.snapshot.inheritance && payload.context_cleared === true) {
            this.snapshot.inheritance = { ...this.snapshot.inheritance, context_cleared: true };
          }
          break;
        case "resident.state.changed":
          if (cursor < this.stateCursor) break;
          this.snapshot.controls = mergeEventControls(payload.controls, payload.state);
          this.snapshot.state = mergeEventState(payload.state);
          break;
        case "resident.input.state.changed": {
          const next = clone(payload.input_state || {});
          const missingWork = !Object.prototype.hasOwnProperty.call(next, "work");
          if (missingWork) next.work = { state: "unknown", kind: "unknown", delivery: "unknown", updated_at: "" };
          const index = this.snapshot.input_states.findIndex(
            item => item?.message_id === next.message_id
          );
          if (index < 0) this.snapshot.input_states.push(next);
          else this.snapshot.input_states[index] = mergeInputState(this.snapshot.input_states[index], next, { authoritative: true });
          if (missingWork) {
            // Legacy delivery events cannot certify execution. Reuse the
            // coalesced formal snapshot recovery, including in-flight reads.
            this.scheduleProjectionRefresh();
          }
          break;
        }
        case "resident.queue.changed":
          this.snapshot.queue = clone(payload.queue || { resident_id: this.residentId, items: [] });
          break;
        case "resident.runtime_settings.changed":
          this.snapshot.runtime_settings = clone(payload.runtime_settings || {});
          break;
        default:
          break;
      }
      this.cursor = cursor;
      this.snapshot.cursor = cursor;
      this.reapplyAcknowledgements();
      if (emit) {
        this.emit({ type: "event", event: clone(event), snapshot: this.snapshot });
      }
    }

    mergeHistoryPage(snapshot, page, removed = new Set(), { defer = false } = {}) {
      if (String(page?.resident_id || "") !== this.residentId) throw new Error("Resident message page target mismatch");
      const current = snapshot.messages || [];
      this.historyMergeIndexes ||= new WeakMap();
      let index = this.historyMergeIndexes.get(snapshot);
      if (!index || index.messages !== snapshot.messages || index.inputs !== snapshot.input_states) {
        index = { messages: snapshot.messages, inputs: snapshot.input_states,
          prepend: [],
          existing: new Map(current.map(message => [String(message?.message_id || ""), message])),
          inputById: new Map((snapshot.input_states || []).map(input => [input.message_id, input])) };
      }
      const existing = index.existing;
      const older = [];
      for (const message of Array.isArray(page.messages) ? page.messages : []) {
        const id = String(message?.message_id || "");
        if (!id || removed.has(id)) continue;
        if (existing.has(id)) {
          existing.set(id, mergeMessageAssociations(message, existing.get(id)));
        } else {
          const detached = clone(message);
          existing.set(id, detached);
          older.push(detached);
        }
      }
      // Existing private rows are owned by this store, not public snapshots.
      // Only new page rows and association changes need detached copies.
      index.prepend.push(older);
      const inputs = index.inputById;
      for (const input of page.input_states || []) {
        if (!removed.has(input.message_id)) inputs.set(input.message_id, mergeInputState(inputs.get(input.message_id), input));
      }
      this.historyMergeIndexes.set(snapshot, index);
      snapshot.next_page_token = String(page.next_page_token || "");
      if (!defer) this.finalizeHistoryMerge(snapshot);
      return snapshot;
    }

    finalizeHistoryMerge(snapshot) {
      const index = this.historyMergeIndexes?.get(snapshot);
      if (!index) return snapshot;
      // A multi-page restore builds its window once. Public page reads still
      // materialize before emitting, without copying existing message bodies.
      snapshot.messages = [...index.prepend.reverse().flat(), ...(snapshot.messages || [])]
        .map(message => index.existing.get(String(message.message_id || "")));
      snapshot.input_states = [...index.inputById.values()];
      index.prepend = [];
      index.messages = snapshot.messages;
      index.inputs = snapshot.input_states;
      return snapshot;
    }

    async restoreHistoryWindow(snapshot, current) {
      const expanded = this.historyWindow;
      if (!expanded || !snapshot.next_page_token
        || expanded.source !== String(snapshot.family_history?.resident_id || "")) return snapshot;
      const result = clone(snapshot);
      // Continuations are opaque (including the AMA personal-history boundary).
      // Ask the saved continuation for the first still-visible row OUTSIDE the
      // expanded window. This sentinel bounds the fresh walk even if the old
      // boundary row was deleted or new messages changed the page alignment.
      const read = async (pageToken, limit) => {
        const page = await window.PortalResidentService.conversationMessages(this.residentId, { pageToken, limit });
        if (!current()) throw new DOMException("Resident request superseded", "AbortError");
        if (String(page?.resident_id || "") !== this.residentId) throw new Error("Resident message page target mismatch");
        return page;
      };
      let sentinel = "", probe = expanded.floor;
      const probed = new Set();
      while (probe && !sentinel) {
        if (probed.has(probe)) throw new Error("Conversation page did not advance");
        probed.add(probe);
        // Filters can produce empty pages. After the cheap one-row probe,
        // cross those pages in normal batches, not one request per hidden row.
        const page = await read(probe, probed.size === 1 ? 1 : expanded.limit);
        sentinel = String(page.messages?.at(-1)?.message_id || "");
        probe = String(page.next_page_token || "");
      }
      // The default head can already cover more than the former window after
      // filtering/deletion. Keep that authoritative head without shrinking it.
      if (sentinel && result.messages.some(message => message.message_id === sentinel)) return result;
      const visited = new Set();
      while (result.next_page_token) {
        const token = String(result.next_page_token);
        if (visited.has(token)) throw new Error("Conversation page did not advance");
        visited.add(token);
        const page = await read(token, expanded.limit);
        const boundary = sentinel ? (page.messages || []).findIndex(message => message.message_id === sentinel) : -1;
        if (boundary >= 0) {
          const messages = page.messages.slice(boundary + 1);
          const ids = new Set(messages.map(message => message.message_id));
          this.mergeHistoryPage(result, { ...page, messages,
            input_states: (page.input_states || []).filter(input => ids.has(input.message_id)),
            next_page_token: expanded.floor }, new Set(), { defer: true });
          return this.finalizeHistoryMerge(result);
        }
        this.mergeHistoryPage(result, page, new Set(), { defer: true });
      }
      // A concurrent deletion of the sentinel invalidates this read, not the
      // user's boundary. Never silently replace it with all remaining history.
      if (sentinel) throw Object.assign(new Error("Conversation history changed during refresh"), {
        code: "conversation_history_changed",
      });
      return this.finalizeHistoryMerge(result);
    }

    async loadOlder({ limit = 200 } = {}) {
      const revision = this.conversationRevision, requestActorRevision = actorRevision;
      if (this.loading) await this.loading;
      if (revision !== this.conversationRevision || requestActorRevision !== actorRevision) throw new DOMException("Resident request superseded", "AbortError");
      const pageToken = String(this.snapshot?.next_page_token || "").trim();
      if (!pageToken) return clone(this.snapshot);
      if (this.historyLoading) return this.historyLoading;
      this.historyRemoved.clear();
      const request = window.PortalResidentService.conversationMessages(this.residentId, {
        pageToken,
        limit,
      }).then(page => {
        if (requestActorRevision !== actorRevision || this.historyLoading !== request) {
          throw new DOMException("Resident request superseded", "AbortError");
        }
        if (String(page?.resident_id || "") !== this.residentId) {
          throw new Error("Resident message page target mismatch");
        }
        this.mergeHistoryPage(this.snapshot, page, this.historyRemoved);
        this.historyWindow = { floor: this.snapshot.next_page_token, limit,
          source: String(this.snapshot.family_history?.resident_id || "") };
        this.emit({ type: "history", snapshot: this.snapshot });
        return clone(this.snapshot);
      }).finally(() => {
        if (this.historyLoading === request) { this.historyLoading = null; this.historyRemoved.clear(); }
      });
      this.historyLoading = request;
      return request;
    }

  }

  async function loadResidentStateSnapshots(residentIds, { force = false, includeViewerState = true, readObservation } = {}) {
    await window.PortalIdentity?.load?.();
    const requestActorRevision = actorRevision;
    const ids = [...new Set((residentIds || []).map(String).map(value => value.trim()).filter(Boolean))];
    // A list can replace/destroy its subscription while the read is in flight.
    // Retain this batch's stores until its result (including unread) is consumed;
    // the idle LRU must not turn that result into another missing-state request.
    const selected = new Map(ids.map(residentId => {
      const store = residentStore(residentId);
      store.stateReadCount += 1;
      return [residentId, store];
    }));
    try {
      const waits = new Set();
      const missing = [];
      for (const residentId of ids) {
        const store = selected.get(residentId);
        if (store.stateLoading) {
          waits.add(store.stateLoading);
        } else if (force || !store.stateSnapshotLoaded || (includeViewerState && !store.viewerState)) {
          missing.push(residentId);
        }
      }
      if (missing.length) {
        const request = window.PortalResidentService.loadStates(missing, { includeViewerState, readObservation })
          .then(response => {
            if (requestActorRevision !== actorRevision) throw new DOMException("Resident identity changed", "AbortError");
            if (!Array.isArray(response?.states)) {
              throw new Error("Resident State Snapshot states are invalid");
            }
            const received = new Set();
            const requested = new Set(missing);
            for (const item of response.states) {
              const residentId = String(item?.resident_id || "").trim();
              if (!requested.has(residentId)) continue;
              if (!item?.state || typeof item.state !== "object") {
                throw new Error("Resident State Snapshot state is invalid");
              }
              if (includeViewerState && typeof item?.viewer_state?.unread !== "boolean") {
                throw new Error("Resident State Snapshot viewer state is invalid");
              }
              received.add(residentId);
              selected.get(residentId).acceptStateSnapshot(item.state, Number(item?.cursor || 0),
                item.viewer_state, item.controls, item.latest_input_state || null);
            }
            const absent = missing.filter(residentId => !received.has(residentId));
            for (const residentId of absent) selected.get(residentId).acceptUnavailableStateSnapshot();
          })
          .finally(() => {
            for (const residentId of missing) {
              const store = selected.get(residentId);
              if (store.stateLoading === request) store.stateLoading = null;
            }
          });
        for (const residentId of missing) selected.get(residentId).stateLoading = request;
        waits.add(request);
      }
      await Promise.all([...waits]);
      if (requestActorRevision !== actorRevision) throw new DOMException("Resident identity changed", "AbortError");
      // A cheaper state-only batch may have been in flight when an Inbox view
      // requested unread state. Fetch that missing projection after it settles.
      if (includeViewerState) {
        const withoutViewer = ids.filter(residentId => {
          const store = selected.get(residentId);
          return !store.stateSnapshotUnavailable && !store.viewerState;
        });
        if (withoutViewer.length) {
          await loadResidentStateSnapshots(withoutViewer, { includeViewerState: true,
            readObservation: { ...readObservation, reasons: [...(readObservation?.reasons || []), "viewer_followup"] },
          });
        }
      }
      const states = Object.create(null);
      for (const [id, store] of selected) {
        if (!store.stateSnapshotUnavailable) states[id] = store.stateProjection || {};
      }
      return states;
    } finally {
      for (const store of selected.values()) store.stateReadCount -= 1;
      scheduleTrim();
    }
  }

  let stateReaderSequence = 0;
  class ResidentStateProjection {
    constructor(residentIds, { includeViewerState = true, consumer = "state_subscription", delivery = "snapshot" } = {}) {
      this.residentIds = [...new Set(
        (Array.isArray(residentIds) ? residentIds : [])
          .map(value => String(value || "").trim())
          .filter(Boolean)
      )];
      this.states = {};
      this.residentIdSet = new Set(this.residentIds);
      this.delivery = delivery;
      this.includeViewerState = includeViewerState;
      this.readConsumer = consumer;
      this.readerId = `state-${++stateReaderSequence}`;
      this.reloadReasons = new Set();
      this.reloadResidentIds = new Set();
      this.retryResidentIds = new Set();
      this.loadingResidentIds = new Set();
      this.reloadScheduled = false;
      this.loading = null;
      this.loadingForce = false;
      this.reloadRequested = false;
      this.listener = null;
      this.subscriptions = [];
      this.batching = false;
      this.retryTimer = null;
      this.retryDelayMs = 1000;
    }

    emit(value) {
      try {
        // Delta consumers receive isolated changed rows; notification consumers
        // deliberately read no rows. The default remains a complete snapshot.
        const delta = this.delivery === "delta" && Array.isArray(value.changedResidentIds);
        const rows = delta ? Object.fromEntries(value.changedResidentIds
          .filter(id => Object.hasOwn(this.states, id)).map(id => [id, this.states[id]])) : this.states;
        this.listener?.({ ...value, replace: !delta,
          ...(this.delivery === "notification" ? {} : { states: clone(rows) }) });
      } catch (error) {
        console.error(window.PortalI18n.t("Resident state subscriber failed"), error);
      }
    }

    async load({ force = false, reasons = ["explicit_read"], residentIds = this.residentIds } = {}) {
      const requested = residentIds === this.residentIds ? this.residentIdSet : new Set(residentIds);
      const targets = this.residentIds.filter(id => requested.has(id) || this.retryResidentIds.has(id));
      reasons = [...new Set(Array.isArray(reasons) ? reasons.slice(0, 32) : ["unknown"])];
      if (this.loading) {
        if (force && (!this.loadingForce || targets.some(id => !this.loadingResidentIds.has(id)))) {
          this.reloadRequested = true;
          reasons.forEach(reason => this.reloadReasons.add(reason));
          targets.forEach(id => this.reloadResidentIds.add(id));
        }
        const loading = this.loading;
        // A forced read queued behind an older snapshot is not finished when
        // that old snapshot settles. Its finally starts the requested refresh.
        const followRefresh = () => force && this.loading && this.loading !== loading ? this.loading : loading;
        return loading.then(followRefresh, followRefresh);
      }
      if (this.retryTimer !== null) window.clearTimeout(this.retryTimer);
      this.retryTimer = null;
      this.retryResidentIds.clear();
      this.loadingResidentIds = new Set(targets);
      this.batching = true;
      this.batchChanges = this.delivery === "delta" && targets.length < this.residentIds.length
        ? new Set(targets) : null;
      const loading = loadResidentStateSnapshots(targets, {
        force, includeViewerState: this.includeViewerState,
        readObservation: { consumer: this.readConsumer, reader_id: this.readerId, reasons: [...reasons] },
      })
        .then(states => {
          this.retryDelayMs = 1000;
          // A target's invalidation does not invalidate its peers. Preserve
          // their current projections, including updates received during this read.
          for (const residentId of targets) {
            if (Object.hasOwn(states, residentId)) this.states[residentId] = states[residentId];
            else delete this.states[residentId];
          }
          this.batching = false;
          const changed = this.batchChanges;
          this.batchChanges = null;
          this.emit({ type: "snapshot", ...(changed ? { changedResidentIds: [...changed] } : {}) });
          return this.states;
        }).catch(error => {
          this.batching = false;
          this.batchChanges = null;
          this.emit({ type: "error", error });
          this.scheduleRetry(error, reasons, targets);
          throw error;
        }).finally(() => {
          if (this.loading !== loading) return;
          this.loading = null;
          this.loadingForce = false;
          this.loadingResidentIds.clear();
          this.reloadInvalidated();
        });
      this.loading = loading;
      this.loadingForce = force;
      return loading;
    }

    reloadInvalidated() {
      if (streamsPaused || !this.reloadRequested || !this.listener) return;
      this.reloadRequested = false;
      const reasons = [...this.reloadReasons], residentIds = [...this.reloadResidentIds];
      this.reloadReasons.clear();
      this.reloadResidentIds.clear();
      this.load({ force: true, reasons, residentIds }).catch(() => {});
    }

    scheduleRetry(error, reasons, residentIds) {
      const transient = isTransientSyncError(error);
      if (!this.listener || !transient || this.retryTimer !== null) return;
      residentIds.forEach(id => this.retryResidentIds.add(id));
      this.retryTimer = window.setTimeout(() => {
        this.retryTimer = null;
        if (!streamsPaused && this.listener) this.load({ force: true, reasons: [...reasons, "transient_retry"], residentIds }).catch(() => {});
      }, this.retryDelayMs);
      this.retryDelayMs = Math.min(this.retryDelayMs * 2, 10000);
    }

    start(listener, options = {}) {
      this.listener = listener;
      // subscribeState replays a cached row synchronously. Expose a coherent
      // roster once, instead of every successively longer prefix.
      this.batching = true;
      this.subscriptions = this.residentIds.map(residentId => {
        const store = residentStore(residentId);
        const unsubscribe = store.subscribeState(update => this.onStateUpdate(update), this.includeViewerState);
        const releaseObservation = observeConsumer(store, "state", { consumer: this.readConsumer });
        return () => { releaseObservation(); unsubscribe(); };
      });
      this.batching = false;
      if (Object.keys(this.states).length) this.emit({ type: "snapshot" });
      if (options.load !== false) this.load({ ...options, reasons: ["subscription"] }).catch(() => {});
      return this;
    }

    destroy() {
      if (this.retryTimer !== null) window.clearTimeout(this.retryTimer);
      this.retryTimer = null;
      this.reloadRequested = false;
      this.reloadReasons.clear();
      this.reloadResidentIds.clear();
      this.retryResidentIds.clear();
      this.subscriptions.forEach(unsubscribe => unsubscribe());
      this.subscriptions = [];
      this.listener = null;
    }

    onStateUpdate(update) {
      const residentId = String(update?.resident_id || "");
      if (!residentId || !this.residentIdSet.has(residentId)) return;
      if (update?.type === "invalid") {
        if (update.reason === "identity") delete this.states[residentId];
        this.reloadRequested = true;
        this.reloadReasons.add(update.reason || "unknown");
        this.reloadResidentIds.add(residentId);
        if (this.loading || this.reloadScheduled) return;
        // Focus/visibility invalidates every subscribed store synchronously.
        // Collect that set before dispatching, retaining one grouped read.
        this.reloadScheduled = true;
        Promise.resolve().then(() => {
          this.reloadScheduled = false;
          if (!this.loading) this.reloadInvalidated();
        });
        return;
      }
      if (update.type === "unavailable") delete this.states[residentId];
      else this.states[residentId] = update?.state || {};
      this.batchChanges?.add(residentId);
      if (!this.batching) this.emit({ type: update.type, event: clone(update?.event), changedResidentIds: [residentId] });
    }
  }

  function residentStore(residentId) {
    const key = String(residentId || "").trim();
    if (!key) throw new Error("resident_id required");
    let store = stores.get(key);
    if (!store) {
      store = new ResidentStore(key);
      stores.set(key, store);
    }
    touchStore(store);
    return store;
  }

  let consumerSequence = 0;
  function observeConsumer(store, scope, options = {}) {
    const id = `consumer-${++consumerSequence}`;
    const consumer = ["chat", "family_member", "inbox", "state_subscription"].includes(options.consumer)
      ? options.consumer : "unknown";
    const element = typeof Element !== "undefined" && options.observationRoot instanceof Element
      ? options.observationRoot : null;
    store.consumerObservations.set(id, { id, scope, consumer, element });
    return () => store.consumerObservations.delete(id);
  }

  function acquire(residentId, listener, options = {}) {
    const key = String(residentId || "").trim();
    if (!key) throw new Error("resident_id required");
    const store = residentStore(key);
    const unsubscribe = store.subscribe(listener);
    const releaseObservation = observeConsumer(store, "conversation", options);
    if (options.load !== false) store.load(options).catch(() => {});
    return {
      residentId: key,
      load: options => store.load(options),
      loadOlder: options => store.loadOlder(options),
      acceptAcknowledgement: value => store.acceptAcknowledgement(value),
      snapshot: () => store.submissionSnapshot(),
      destroy: () => { releaseObservation(); unsubscribe(); },
    };
  }

  function acquireStates(residentIds, listener, options = {}) {
    const collection = new ResidentStateProjection(residentIds, options);
    collection.start(listener, options);
    return {
      load: options => collection.load(options).then(clone),
      states: () => clone(collection.states),
      destroy: () => collection.destroy(),
    };
  }

  // One-off views may join a live reader without starting a new stream. Never
  // use the idle LRU as a substitute for a current, authorized state read.
  async function liveState(residentId) {
    const id = String(residentId || "").trim();
    const store = stores.get(id);
    if (!store || (!store.refCount && !store.stateRefCount)) return null;
    const revision = actorRevision;
    if (store.stateLoading) await store.stateLoading;
    if (revision !== actorRevision) throw new DOMException("Resident identity changed", "AbortError");
    if (stores.get(id) !== store || (!store.refCount && !store.stateRefCount)
        || !store.stateSnapshotLoaded) return null;
    return clone(store.stateProjection);
  }

  function stateSnapshot(residentId, {viewerOnly = false} = {}) {
    const store = stores.get(String(residentId || "").trim());
    return {
      resident_id: String(residentId || "").trim(),
      ready: Boolean(store?.stateSnapshotLoaded),
      ...(store?.stateSnapshotLoaded && store.latestInputStatus ? {latest_input_status: store.latestInputStatus} : {}),
      cursor: store?.stateCursor ?? null,
      state: !viewerOnly && store?.stateProjection ? stateView(clone(store.stateProjection)) : null,
      viewer_state: store?.viewerState ? clone(store.viewerState) : null,
    };
  }

  // Inspect existing consumers without acquiring a subscription, loading data,
  // or keeping an otherwise idle Resident store alive.
  function subscriptionSnapshot(residentId) {
    const id = String(residentId || "").trim();
    const store = stores.get(id);
    return Object.freeze({
      resident_id: id,
      conversation_consumers: store?.refCount || 0,
      state_consumers: store?.stateRefCount || 0,
      input_consumers: store?.inputListeners.size || 0,
      stream_active: Boolean(store?.streamStarted),
      consumers: Object.freeze([...(store?.consumerObservations.values() || [])].map(item => {
        const element = item.element;
        let visible = null;
        if (element && !element.isConnected) visible = false;
        else if (element && typeof element.checkVisibility === "function") {
          visible = element.checkVisibility({ checkOpacity: true, checkVisibilityCSS: true });
        }
        return Object.freeze({ id: item.id, scope: item.scope, consumer: item.consumer,
          connected: element ? element.isConnected : null, visible });
      })),
    });
  }

  function invalidateViewerState(residentId) {
    stores.get(String(residentId || "").trim())?.invalidateState("viewer-state");
  }

  function resetActorState() {
    actorRevision += 1;
    resumeSnapshots.clear();
    const activeStores = [...stores.values()];
    for (const store of activeStores) {
      for (const listener of store.inputListeners) listener({ identity_changed: true });
      window.clearTimeout(store.submissionTimer);
      store.submissionTimer = null;
      for (const entry of store.submissions.values()) {
        store.settleSubmission(entry, null, new DOMException("Resident identity changed", "AbortError"));
      }
      store.submissions.clear();
      store.resetConversationRequests();
      store.snapshot = null;
      store.cursor = null;
      store.loading = null;
      store.pendingEvents = [];
      store.pendingLiveEvents = [];
      store.pendingAcknowledgements = [];
      store.stateProjection = null;
      store.latestInputStatus = "";
      store.stateControls = null;
      store.viewerState = null;
      store.stateCursor = null;
      store.stateLoading = null;
      store.pendingStateEvents = [];
      store.stateSnapshotLoaded = false;
      store.stateSnapshotUnavailable = false;
    }
    for (const store of activeStores) {
      store.emitState({ type: "invalid", reason: "identity" });
      // All previous-actor data and requests were cleared above. Join any read
      // resuming with the new identity instead of queuing a second snapshot.
      if (!store.refCount) continue;
      if (streamsPaused) store.snapshotOnResume = true;
      else store.load().catch(() => {});
    }
  }

  function watchInputState(residentId, messageId, listener, options = {}) {
    const targetResidentId = String(residentId || "").trim();
    if (!targetResidentId) throw new Error("resident_id required");
    const targetMessageId = String(messageId || "").trim();
    if (!targetMessageId) throw new Error("message_id required");
    if (typeof listener !== "function") throw new TypeError("listener required");
    let lastSignature = "";
    let active = true;
    const requestActorRevision = actorRevision;
    const emitInputState = inputState => {
      if (!active || !inputState) return;
      const signature = JSON.stringify(inputState);
      if (signature === lastSignature) return;
      lastSignature = signature;
      listener({
        type: "input-state",
        resident_id: targetResidentId,
        message_id: targetMessageId,
        input_state: clone(inputState),
      });
    };
    const store = residentStore(targetResidentId);
    let pending = null, dirty = false, version = 0, cursor = null;
    const current = () => active && requestActorRevision === actorRevision;
    const load = () => {
      if (!current()) return Promise.resolve();
      if (pending) { dirty = true; return pending; }
      const started = version;
      pending = Promise.resolve().then(() => current() && started === version
        ? window.PortalResidentService.inputState(targetResidentId, targetMessageId) : null)
        .then(value => { if (current() && started === version) emitInputState(value); return value; })
        .catch(error => {
          if (current() && started === version) { lastSignature = ""; listener({ type: "error", error }); }
        })
        .finally(() => {
          pending = null;
          if (!dirty) return;
          dirty = false;
          if (current() && !streamsPaused) load();
        });
      return pending;
    };
    const changed = detail => {
      if (detail.identity_changed && active) {
        active = false;
        store.inputListeners.delete(changed);
        releaseObservation();
        if (!store.refCount && !store.stateRefCount && !store.inputListeners.size) store.stopStream();
        listener({ type: "error", error: new DOMException("Resident identity changed", "AbortError") });
        return;
      }
      if (!current()) return;
      const facets = detail.resident_changes?.[targetResidentId] || [];
      let refresh = detail.snapshot_required || facets.includes("identity") || facets.includes("projection");
      for (const event of detail.resident_events || []) {
        if (event.live) continue;
        const next = Number(event.cursor);
        if (!Number.isSafeInteger(next) || next < 0) {
          refresh = true;
          continue;
        }
        if (cursor !== null && next <= cursor) continue;
        // A group receipt or split can affect a member without naming it.
        // Resolve the grouped projection once after processing the batch.
        if ((cursor !== null && next > cursor + 1) || event.payload_omitted ||
          ["resident.input.state.changed", "resident.queue.changed", "conversation.context.cleared"].includes(event.event_type)) {
          refresh = true;
        }
        cursor = next;
      }
      if (refresh) { version++; load(); }
    };
    store.inputListeners.add(changed);
    const releaseObservation = observeConsumer(store, "input", options);
    store.startStream();
    load();
    return {
      residentId: targetResidentId,
      messageId: targetMessageId,
      load,
      destroy() {
        active = false;
        store.inputListeners.delete(changed);
        releaseObservation();
        if (!store.refCount && !store.stateRefCount && !store.inputListeners.size) store.stopStream();
      },
    };
  }

  async function loadSnapshot(residentId, options = {}) {
    const subscription = acquire(residentId, () => {}, { load: false });
    try {
      return await subscription.load(options);
    } finally {
      subscription.destroy();
    }
  }

  window.PortalResidentProtocol = Object.freeze({
    acquire,
    acquireStates,
    clearMailbox,
    mergeMailboxItems,
    splitMailboxItem,
    reorderMailbox,
    loadMailbox,
    requeueMessage,
    prepareInputCredentials,
    loadMessage,
    loadSentPrompt,
    previewPromptInjection,
    cancelInput,
    injectInput,
    loadSnapshot,
    sendInput,
    retrySubmission: (residentId, messageId) => residentStore(residentId).retrySubmission(messageId),
    dismissSubmission: (residentId, messageId) => residentStore(residentId).dismissSubmission(messageId),
    respondUserInput: payload => window.PortalResidentService.respondUserInput(payload),
    isTransientSyncError,
    stateView,
    finalizationFailureText,
    executionGateView,
    liveState,
    stateSnapshot,
    subscriptionSnapshot,
    invalidateViewerState,
    watchInputState,
    mergeMessageAssociations,
  });
  window.addEventListener(window.PortalIdentity?.eventName || "portal:identity-changed", resetActorState);
})();
