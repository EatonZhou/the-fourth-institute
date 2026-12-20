(function () {
  "use strict";

  // Pages submit every HATG ISA instruction to the one instruction address
  // (decision_898b8911a2ff “调用入口”). Streaming instructions answer with
  // Server-Sent Events and resume from the last cursor after a disconnect.
  if (window.PortalInstructionClient) return;

  const SCHEMA = "tfi.hatg-instruction";
  const ENDPOINT = "/api/instructions/execute";

  // Short retries for list and detail reads. Views own cancellation and
  // visibility. A transient failure alone never authorizes replaying a write.
  const readRetryDelays = Object.freeze([600, 1800]);
  const REJECTIONS = new Set([
    "instruction.unauthenticated", "instruction.forbidden", "instruction.not_found", "instruction.invalid_arguments",
  ]);

  function failureKind(error) {
    const status = Number(error?.status || error?.http_status || 0);
    if (REJECTIONS.has(error?.code)) return "rejected";
    if (status === 408 || status === 429) return "transient";
    if (status >= 400 && status < 500) return "rejected";
    if ((status >= 500 && status < 600) || error?.code === "instruction.owner_unavailable"
        || error?.retryable === true) return "transient";
    if (!status && ["NetworkError", "TimeoutError", "TypeError"].includes(error?.name)) return "transient";
    return "other";
  }

  function instructionError(body, status, response) {
    const error = body && typeof body.error === "object" && body.error ? body.error : {};
    const message = error.message || (typeof body?.error === "string" ? body.error : "") || `指令执行失败（HTTP ${status}）`;
    return Object.assign(new Error(window.PortalI18n.message(message, { response, code: error.code || body?.code })), {
      code: String(error.code || body?.code || "instruction.failed"),
      details: error.details || body?.details || {},
      status, http_status: status,
      retryable: error.retryable === true,
      commit_state: error.commit_state || "unknown",
      instructionId: String(body?.instruction_id || body?.call_id || ""),
      body,
    });
  }

  function callBody(instruction, args, options) {
    const body = { schema: SCHEMA, instruction: String(instruction || ""), arguments: args && typeof args === "object" ? args : {} };
    return withCallOptions(body, options);
  }

  function withCallOptions(body, options) {
    if (options.idempotencyKey) body.idempotency_key = String(options.idempotencyKey);
    if (options.expectedVersion !== undefined && options.expectedVersion !== null) body.expected_version = options.expectedVersion;
    return body;
  }

  // An expired login session sends the page to the login page, the same way
  // PortalAPI does (decision_daba6706a788 “登录失效”).
  function sessionExpired() {
    window.location.assign("/login");
    return Object.assign(new Error("登录状态已失效，请重新登录后再试。"), { status: 401 });
  }

  // Requests this page cancels on purpose: a watch it no longer needs (such
  // as a backlog read that took its first batch) or a call its caller gave
  // up. The browser reports each as a cancelled request (ERR_ABORTED);
  // window.PortalEvents.closedStreams() lists them with the page's closed
  // event streams, so a reviewer tells them apart from failures.
  const closedRequests = [];
  const clientId = `${Date.now().toString(36)}-${Math.random().toString(36).slice(2)}`;
  let requestSequence = 0;
  const requestId = () => `${clientId}-${++requestSequence}`;

  // Local, content-free provenance of the reader that actually dispatched an
  // attempt. Joining a cached/in-flight read does not create another receipt.
  // Observation never changes request arguments or the retry/error contract.
  const stateReadReasons = new Set("explicit_read subscription projection viewer-state stream_reset completion payload_omitted focus visibilitychange reconciliation_timer viewer_followup transient_retry panel_visible refresh_timer identity_changed mutation unknown".split(" "));
  function recordStateRead(instruction, observation, transportId) {
    if (instruction !== "ListResidentStates" && !(instruction === "SearchResources" && observation?.consumer === "mailbox_todos")) return;
    try {
      const detail = {
        transport_id: transportId,
        instruction,
        batch_id: /^resident-state-[1-9]\d*$/.test(observation?.batch_id || "") ? observation.batch_id : null,
        consumer: ["inbox", "chat", "state_subscription", "mailbox_todos"].includes(observation?.consumer) ? observation.consumer : "unknown",
        reader_id: /^(state-[1-9][0-9]{0,10}|mailbox-todos-[1-9][0-9]{0,10}|chat-reconciliation)$/.test(observation?.reader_id || "") ? observation.reader_id : null,
        reasons: [...new Set((Array.isArray(observation?.reasons) ? observation.reasons : ["unknown"])
          .slice(0, 32).map(reason => stateReadReasons.has(reason) ? reason : "unknown"))],
        at: new Date().toISOString(),
      };
      window.dispatchEvent(new CustomEvent("portal:state-read", { detail }));
    } catch (_) { /* Telemetry must not affect a business read. */ }
  }

  function recordClosed(instruction, reason, transportId, endpoint = ENDPOINT) {
    const receipt = {
      url: endpoint,
      transport_id: transportId,
      instruction: String(instruction || ""),
      reason: String(reason || "closed"),
      at: new Date().toISOString(),
    };
    closedRequests.push(receipt);
    if (closedRequests.length > 200) closedRequests.splice(0, closedRequests.length - 200);
    window.dispatchEvent(new CustomEvent("portal:connection-closed", { detail: { ...receipt } }));
  }

  function abortReason(signal) {
    const reason = signal?.reason;
    return String(reason?.name || reason?.message || reason || "caller_aborted");
  }

  async function post(body, accept, signal, transportId) {
    return fetch(ENDPOINT, {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json", Accept: accept, "X-Portal-Language": window.PortalI18n.requestLanguage(), "X-Portal-Request-ID": transportId },
      body: JSON.stringify(body),
      signal,
    });
  }

  // A pending projection, in-flight call or temporarily unavailable owner can
  // hide an already committed result. Resolve it with the same business key.
  const SAME_KEY_RETRY = new Set(["instruction.projection_pending", "instruction.in_progress", "instruction.owner_unavailable"]);
  const SAME_KEY_RETRY_DELAYS_MS = [500, 1000, 2000, 3000, 5000, 8000, 10000];

  function waitForRetry(delay, signal) {
    return new Promise((resolve, reject) => {
      if (signal?.aborted) { reject(signal.reason); return; }
      const abort = () => {
        globalThis.clearTimeout(timer);
        signal.removeEventListener("abort", abort);
        reject(signal.reason);
      };
      const timer = globalThis.setTimeout(() => {
        signal?.removeEventListener("abort", abort);
        resolve();
      }, delay);
      signal?.addEventListener("abort", abort, { once: true });
    });
  }

  // Run one non-streaming instruction and return its result object.
  // options.keepalive lets a small call finish while the page unloads.
  async function execute(instruction, args = {}, options = {}) {
    return executeCall(callBody(instruction, args, options), options, ENDPOINT, instruction);
  }

  function executeTool(tool, operation, args = {}, options = {}) {
    const call = withCallOptions({tool, operation, arguments: args}, options);
    return executeCall(call, options, "/api/tools/execute", operation);
  }

  async function executeCall(call, options, endpoint, instruction) {
    for (let attempt = 0; ; attempt += 1) {
      // One identity per HTTP attempt, including retries of one business call.
      const transportId = requestId();
      try { options.onDispatch?.(transportId); } catch (_) { /* Observation is advisory. */ }
      let response, body;
      try {
        const result = await window.PortalAPI.requestResult(endpoint, {
          method: "POST", credentials: "same-origin", body: call,
          headers: { Accept: "application/json", "X-Portal-Request-ID": transportId },
          signal: options.signal, timeoutMs: options.timeoutMs, keepalive: !!options.keepalive,
          ...(options.redirect ? {redirect: options.redirect} : {}), detectLoginRedirect: options.detectLoginRedirect,
        });
        response = result.response;
        body = result.payload;
      } catch (error) {
        if (options.signal?.aborted) recordClosed(instruction, abortReason(options.signal), transportId, endpoint);
        throw error;
      } finally {
        recordStateRead(instruction, options.readObservation, transportId);
      }
      if (response.ok && body?.status === "committed") {
        return body.result ?? {};
      }
      const error = instructionError(body, response.status, response);
      const delay = SAME_KEY_RETRY_DELAYS_MS[attempt];
      const retryKeyed = call.idempotency_key && SAME_KEY_RETRY.has(error.code);
      const retryMailboxRead = call.instruction === "GetMailbox" && call.arguments.resident_id
        && attempt < 2 && error.code === "instruction.owner_unavailable" && error.details.reason === "database.busy"
        && error.retryable && error.commit_state === "not_committed";
      if ((!retryKeyed && !retryMailboxRead) || delay === undefined || options.signal?.aborted) throw error;
      await waitForRetry(delay, options.signal);
    }
  }

  function parseEvents(buffer, onEvent) {
    let rest = buffer;
    let boundary = rest.indexOf("\n\n");
    while (boundary >= 0) {
      const block = rest.slice(0, boundary);
      rest = rest.slice(boundary + 2);
      let name = "message";
      const data = [];
      for (const line of block.split("\n")) {
        if (line.startsWith("event:")) name = line.slice(6).trim();
        else if (line.startsWith("data:")) data.push(line.slice(5).trimStart());
      }
      if (data.length) {
        let value = null;
        try { value = JSON.parse(data.join("\n")); } catch (_error) { value = null; }
        onEvent(name, value);
      }
      boundary = rest.indexOf("\n\n");
    }
    return rest;
  }

  // Subscribe to a streaming instruction (WatchConversationEvents, WatchTriggerPath,
  // WatchLineage). onBatch receives each batch of items; the subscription
  // resumes with after_cursor after a dropped connection until closed.
  function watch(instruction, args = {}, onBatch = () => {}, options = {}) {
    const controller = new AbortController();
    let cursor = args.after_cursor;
    let closed = false;
    let open = false;
    let transportId;
    const done = (async () => {
      let delay = 500;
      while (!closed) {
        const current = { ...args };
        if (cursor !== undefined && cursor !== null && cursor !== "") current.after_cursor = cursor;
        let finished = false;
        try {
          open = true;
          transportId = requestId();
          const response = await post(callBody(instruction, current, options), "text/event-stream", controller.signal, transportId);
          if (response.status === 401) throw sessionExpired();
          if (!response.ok || !response.body) {
            let body = null;
            try { body = await response.json(); } catch (_error) { body = null; }
            throw instructionError(body, response.status, response);
          }
          delay = 500;
          const reader = response.body.getReader();
          const decoder = new TextDecoder();
          let buffer = "";
          let failure = null;
          while (!finished && !failure) {
            const { value, done: ended } = await reader.read();
            if (ended) break;
            buffer = parseEvents(buffer + decoder.decode(value, { stream: true }), (name, data) => {
              if (name === "batch") {
                const items = Array.isArray(data?.items) ? data.items : [];
                const last = items[items.length - 1];
                if (last && last.cursor !== undefined && last.cursor !== null) cursor = last.cursor;
                if (items.length || options.includeEmptyBatches) onBatch(items);
              } else if (name === "end") finished = true;
              else if (name === "error") failure = instructionError({ error: data }, 200, response);
            });
          }
          if (failure) throw failure;
          if (finished) return;
        } catch (error) {
          if (closed || error?.name === "AbortError") return;
          if (error?.status && error.status < 500 && error.status !== 200) throw error;
          if (error?.code && !["instruction.owner_unavailable", "instruction.failed"].includes(error.code)) throw error;
        }
        open = false;
        await new Promise(resolve => globalThis.setTimeout(resolve, delay));
        delay = Math.min(delay * 2, 8000);
      }
    })();
    // A request of the watch is open from its POST until its stream ends.
    done.finally(() => { open = false; }).catch(() => {});
    return {
      done,
      // `reason` says why the page no longer needs the stream.
      close(reason = "watch_closed") {
        if (closed) return;
        closed = true;
        if (open) recordClosed(instruction, reason, transportId);
        controller.abort();
      },
    };
  }

  // Clipboard and edited images can carry a preview URL as their File.name.
  // Send only a local name, never a directory, URL or its query parameters.
  function uploadFileName(name, mediaType) {
    const path = String(name || "").replaceAll("\\", "/");
    const clean = path.includes("/") ? path.split(/[?#]/, 1)[0] : path;
    const leaf = clean.split("/").pop();
    if (leaf.trim() && leaf !== "." && leaf !== ".." && !leaf.includes("\0")
        && !/(?:^|\/)api\/uploads\/upload_[\da-f]+$/i.test(clean)) {
      return leaf;
    }
    const image = /^image\/([a-z0-9]+)(?:;|$)/i.exec(mediaType);
    return image ? "image." + image[1].toLowerCase() : "file";
  }

  // Upload one file: CreateUpload declares it, then its bytes go to the
  // returned data channel. Resolves with the upload record.
  async function upload(file, options = {}) {
    const mediaType = String(options.mediaType || file?.type || "application/octet-stream");
    const fileName = uploadFileName(options.fileName || file?.name, mediaType);
    if (mediaType.trim().toLowerCase().startsWith("image/") && Number(file?.size || 0) === 0) {
      throw new Error("图片内容为空（0 字节），请重新复制图片或选择原始图片文件。");
    }
    const created = await execute("CreateUpload", {
      purpose: String(options.purpose || ""),
      ...(options.target ? { target: String(options.target) } : {}),
      file_name: fileName,
      media_type: mediaType,
      size: Number(file?.size || 0),
    }, { idempotencyKey: `upload:${globalThis.PortalUIPrimitives.randomUUID()}` });
    const receipt = await new Promise((resolve, reject) => {
      const xhr = new XMLHttpRequest();
      xhr.open("PUT", String(created.upload_url || ""), true);
      xhr.withCredentials = true;
      xhr.timeout = Number(options.timeoutMs || 360_000);
      xhr.setRequestHeader("Content-Type", "application/octet-stream");
      xhr.upload.onprogress = event => {
        if (!event.lengthComputable || !event.total || typeof options.onProgress !== "function") return;
        options.onProgress(Math.max(0, Math.min(99, Math.round(event.loaded / event.total * 100))));
      };
      xhr.onerror = () => reject(new Error("上传失败，请检查网络后重试。"));
      xhr.onabort = () => reject(new Error("上传已取消。"));
      xhr.ontimeout = () => reject(new Error("上传超时，请重试。"));
      xhr.onload = () => {
        if (xhr.status === 401) {
          window.location.assign("/login");
          reject(new Error("登录状态已失效，请重新登录后再试。"));
          return;
        }
        if (xhr.status < 200 || xhr.status >= 300) {
          let payload = {};
          try { payload = JSON.parse(xhr.responseText || "{}"); } catch (_error) { payload = {}; }
          reject(instructionError(payload, xhr.status, xhr));
          return;
        }
        let receipt;
        try { receipt = JSON.parse(xhr.responseText); } catch (_) { /* Older upload endpoints. */ }
        resolve(receipt);
      };
      xhr.send(file);
    });
    const uploadId = String(created.upload_id || "");
    const fileReference = { upload_id: uploadId };
    if (options.receiptOnly && receipt?.ready && receipt.upload_id === uploadId && receipt.content_url) {
      return {...receipt, file_reference: fileReference, url: receipt.content_url};
    }
    const metadata = await execute("ReadResource", { address: fileReference, meta_only: true });
    return {
      ...metadata, upload_id: uploadId, file_reference: fileReference,
      url: metadata.content_url, file_name: metadata.name,
      media_type: metadata.content_type, size: metadata.size,
    };
  }

  window.PortalInstructionClient = Object.freeze({
    SCHEMA, ENDPOINT, execute, watch, upload, failureKind, readRetryDelays,
    closedRequests: () => closedRequests.map(item => ({ ...item })),
  });
  window.PortalToolClient = Object.freeze({
    list: (options = {}) => window.PortalAPI.get("/api/tools", options),
    execute: executeTool,
  });
})();
