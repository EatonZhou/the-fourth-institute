export default (() => {
  "use strict";


  // Which Resident at the top of the Resident list: the recommendation request,
  // its progress and result, the recommended Residents' cards and conversations,
  // forks it advises, and the request state the page keeps
  // across reloads.
  const DEPENDENCIES = Object.freeze([
    "appendChatWorkspaceDraft", "currentLineageWorkbench", "esc",
    "lineageSidebarRootByResidentId", "openResidentForkCreateModal",
    "registeredLineageIdForResident", "renderAgentList", "renderRegisteredResidentItem",
    "residentDiscovery", "residentSidebarPendingText", "selectResident", "state",
    "writeLineageUiState", "writeLineageUiStateSoon",
  ]);

  function compactWhichResidentResult(result) {
    if (!result || typeof result !== "object" || Array.isArray(result)) return null;
    const recommendations = (Array.isArray(result.recommendations) ? result.recommendations : [])
      .slice(0, 8)
      .map(item => ({
        resident_id: String(item?.resident_id || ""),
        title: String(item?.title || ""),
        lineage_id: String(item?.lineage_id || ""),
        lineage_title: String(item?.lineage_title || ""),
        reason: String(item?.reason || ""),
        confidence: String(item?.confidence || ""),
        recommended_action: ["open", "fork"].includes(item?.recommended_action) ? item.recommended_action : "open",
        summary: { current_focus: String(item?.summary?.current_focus || "") },
      }))
      .filter(item => item.resident_id);
    const fork = result.fork_advice && typeof result.fork_advice === "object"
      ? result.fork_advice : {};
    return {
      schema: String(result.schema || ""),
      query: String(result.query || ""),
      summary: String(result.summary || ""),
      fallback: result.fallback === true,
      fallback_reason: String(result.fallback_reason || ""),
      recommendation_source: String(result.recommendation_source || ""),
      recommendations,
      fork_advice: {
        recommended: fork.recommended === true,
        source_resident_id: String(fork.source_resident_id || ""),
        source_title: String(fork.source_title || ""),
        source_lineage_id: String(fork.source_lineage_id || ""),
        source_lineage_title: String(fork.source_lineage_title || ""),
        reason: String(fork.reason || ""),
        suggested_title: String(fork.suggested_title || ""),
      },
    };
  }

  function createWhichResident(dependencies) {
    const missing = DEPENDENCIES.filter(name => dependencies?.[name] === undefined);
    if (missing.length) throw new Error(`PortalLineageWorkbenchWhichResident is missing: ${missing.join(", ")}`);
    const {
      appendChatWorkspaceDraft, currentLineageWorkbench, esc, lineageSidebarRootByResidentId,
      openResidentForkCreateModal, registeredLineageIdForResident, renderAgentList,
      renderRegisteredResidentItem, residentDiscovery, residentSidebarPendingText,
      selectResident, state, writeLineageUiState, writeLineageUiStateSoon,
    } = dependencies;

    let whichResidentInputWatch = null;

    const retryTimers = new Map();

    function clearRetry(kind) {
      if (!retryTimers.has(kind)) return;
      window.clearTimeout(retryTimers.get(kind));
      retryTimers.delete(kind);
    }

    function stopObservation() {
      clearRetry("watch");
      clearRetry("result");
      whichResidentInputWatch?.destroy?.();
      whichResidentInputWatch = null;
    }

    function resetRequest() {
      stopObservation();
      clearRetry("latest");
      clearRetry("cancelled");
    }

    function temporaryReadFailure(error) {
      const status = Number(error?.status);
      if ([401, 403, 404, 410].includes(status)) return false;
      return !status || status >= 500 || [408, 429].includes(status) || error?.retryable === true;
    }

    function whichResidentPanelHtml() {
      const finder = state.whichResident;
      const recommendations = Array.isArray(finder.result?.recommendations)
        ? finder.result.recommendations : [];
      const fork = finder.result?.fork_advice || {};
      const forkSourceId = String(fork.source_resident_id || "").trim();
      const forkSource = recommendations.find(item => item.resident_id === forkSourceId) || {};
      const forkSourceTitle = String(fork.source_title || forkSource.title || forkSourceId).trim();
      // The editable draft is not the query owned by an accepted request.
      const submittedQuery = String(finder.result?.query || finder.submittedQuery || "");
      const requestHtml = finder.requestId || finder.messageId || submittedQuery
        ? window.PortalI18n.html`<div class="whichResidentRequest" aria-label="推荐请求">
              ${finder.requestId ? window.PortalI18n.html`<div>请求 ID：<code>${esc(finder.requestId)}</code></div>` : ""}
              ${finder.messageId ? window.PortalI18n.html`<div>消息 ID：<code>${esc(finder.messageId)}</code></div>` : ""}
              <div>状态：${esc(finder.inputStatus || window.PortalI18n.t("提交中"))}</div>
              <div>已提交查询：${esc(submittedQuery || window.PortalI18n.t("历史查询未保存"))}</div>
            </div>`
        : "";
      const fallbackHtml = finder.result?.fallback
        ? window.PortalI18n.html`<div class="whichResidentStatus" role="status"><strong>目录检索回退</strong>：${esc(finder.result.summary || window.PortalI18n.t("推荐能力当前不可接单；以下候选未经过模型分析。"))}</div>`
        : "";
      const resultHtml = finder.busy
        ? window.PortalI18n.html`<div class="whichResidentStatus">${finder.error ? esc(finder.error) : window.PortalI18n.t("正在分析候选 Resident…")}</div>`
        : finder.error
          ? window.PortalI18n.html`<div class="whichResidentStatus error">${esc(finder.error)}</div>`
          : recommendations.length || (fork.recommended && forkSourceId)
            ? window.PortalI18n.html`${fallbackHtml}${recommendations.length && !finder.result?.fallback ? window.PortalI18n.t('<div class="whichResidentStatus">置信度是模型对职责匹配的判断，不代表统计概率。</div>') : ""}<div class="whichResidentResults">${recommendations.map(item => {
                  const recommendedAction = ["open", "fork"].includes(item.recommended_action) ? item.recommended_action : "open";
                  const confidence = String(item.confidence || "").toLowerCase();
                  const confidenceLabel = finder.result?.fallback ? window.PortalI18n.t("未评估（目录检索）")
                    : confidence === "high" ? window.PortalI18n.t("高") : confidence === "medium" ? window.PortalI18n.t("中")
                    : confidence === "low" ? window.PortalI18n.t("低") : window.PortalI18n.t("未提供");
                  return window.PortalI18n.html`
                  <article class="whichResidentResult">
                    <div><strong>${esc(item.title || item.resident_id)}</strong><small>${esc(item.lineage_title || item.lineage_id || item.resident_id)}</small></div>
                    <small class="whichResidentConfidence">置信度：${esc(confidenceLabel)}</small>
                    <p>${esc(item.reason || item.summary?.current_focus || "")}</p>
                    <div class="whichResidentActions">
                      <button type="button" class="${recommendedAction === "open" ? "recommended" : ""}" data-which-resident-open-id="${esc(item.resident_id)}">打开${recommendedAction === "open" ? window.PortalI18n.t("（推荐）") : ""}</button>
                      <button type="button" class="${recommendedAction === "fork" ? "recommended" : ""}" data-fork-source-resident-id="${esc(item.resident_id)}">创建分支${recommendedAction === "fork" ? window.PortalI18n.t("（推荐）") : ""}</button>
                    </div>
                  </article>`;
                }).join("")}</div>
                ${fork.recommended && forkSourceId ? window.PortalI18n.html`<div class="whichResidentForkAdvice">
                  <strong>建议从 ${esc(forkSourceTitle)} 创建分支</strong>
                  <small>${esc(fork.source_lineage_title || fork.source_lineage_id || forkSource.lineage_title || forkSource.lineage_id || forkSourceId)}</small>
                  <span>${esc(fork.reason || "")}</span>
                  ${fork.suggested_title ? window.PortalI18n.html`<span>建议分支：${esc(fork.suggested_title)}</span>` : ""}
                  <div class="whichResidentAdviceActions">
                    <button type="button" class="recommended" data-fork-source-resident-id="${esc(forkSourceId)}">创建分支（推荐）</button>
                  </div>
                </div>` : ""}`
            : finder.result
              ? window.PortalI18n.markup('<div class="whichResidentStatus">当前可访问摘要中没有足够匹配的 Resident。</div>')
              : window.PortalI18n.markup('<div class="whichResidentStatus">描述你要处理的问题、组件或目标。</div>');
      return window.PortalI18n.html`<section class="whichResidentPanel residentQuestionCard" aria-label="推荐选择">
          ${finder.result?.summary && !finder.result?.fallback ? window.PortalI18n.html`<p>${esc(finder.result.summary)}</p>` : ""}
          ${resultHtml}
          ${requestHtml ? window.PortalI18n.html`<details class="whichResidentRequestDetails"><summary>请求详情</summary>${requestHtml}</details>` : ""}
        </section>`;
    }

    const recommendationChatPanels = new Map();

    function whichResidentCardHtml() {
      const resident = state.recommendationResident;
      if (!resident && !state.residentSidebarReady) {
        const pending = residentSidebarPendingText("推荐服务");
        return renderRegisteredResidentItem({ title: "Which Resident" }, {
          asResident: true, glyph: "?", meta: pending, unavailable: true, busy: !state.residentSidebarError,
        });
      }
      if (!resident) {
        const denied = state.recommendationStatus === "denied";
        return renderRegisteredResidentItem({ title: "Which Resident" }, {
          asResident: true, glyph: "?", unavailable: true, locked: denied,
          meta: denied ? window.PortalI18n.t("没有访问权限") : window.PortalI18n.t("推荐服务暂不可用"),
        });
      }
      return renderRegisteredResidentItem({ ...resident, title: window.PortalI18n.t("Which Resident") }, {
        asResident: true, glyph: "?", meta: window.PortalI18n.t("帮你找合适的 Resident"),
      });
    }

    function recommendationConversationView(target, panel) {
      if (!state.recommendationResident || target.resident_id !== state.recommendationResident.resident_id) return null;
      recommendationChatPanels.set(panel.instanceId(), panel);
      return {
        messageActions: false,
        // The Resident's reply is presented only once the recommendation it produced is shown.
        readReceipt: () => {
          const request = state.whichResident;
          if (request.busy) return false;
          return request.inputStatus === "completed" ? !!request.result
            : ["failed", "cancelled"].includes(request.inputStatus) && !!request.error;
        },
        project: contract => {
          const request = state.whichResident;
          const query = request.result?.query || request.submittedQuery || "";
          const requestId = request.messageId || request.requestId || "resident-discovery-welcome";
          return { ...contract, title: window.PortalI18n.t("Which Resident"), subtitle: window.PortalI18n.t("描述任务，选择协作者或创建分支。"),
            messages: [
              ...(query ? [{ id: requestId, message_id: requestId, role: "user", content: query }] : []),
              { id: `${requestId}:result`, role: "agent", name: window.PortalI18n.t("Which Resident"),
                content: request.error || request.result?.summary || "描述你要处理的问题、组件或目标。",
                recommendation_view: { html: whichResidentPanelHtml() } },
            ],
            composer: { ...contract.composer, placeholder: window.PortalI18n.t("描述你要处理的任务"), can_attach: false,
              refs_enabled: false, can_auto: false,
              can_send: contract.composer?.can_send !== false && !request.busy,
              disabled_reason: request.busy
                ? "正在寻找合适的 Resident，请等待本次推荐完成。"
                : contract.composer?.disabled_reason || "" },
          };
        },
        renderMessageBody: item => item.recommendation_view?.html,
        onMessagesRendered: root => bindWhichResidentControls(root),
        send: async (payload, options, activePanel) => {
          if (state.whichResident.busy || activePanel.workspace.state.composer.can_send === false) return null;
          const query = String(payload.text || payload.plainText || "").trim();
          return activePanel.workspace.submit(async () => {
            const sent = await runWhichResident(query);
            if (!sent) throw new Error(state.whichResident.error || "推荐请求未能提交");
            return sent;
          }, {
            payload,
            historyText: String(payload.plainText || query).trim(),
            rememberHistory: options.rememberHistory,
            clear: options.clear,
            focus: options.focus,
            clearRefsOnSuccess: true,
          });
        },
      };
    }

    function refreshRecommendationChats() {
      for (const [id, panel] of recommendationChatPanels) {
        if (currentLineageWorkbench()?.getPanel(id) !== panel) { recommendationChatPanels.delete(id); continue; }
        if (panel.target().resident_id !== state.recommendationResident?.resident_id) continue;
        const focused = panel.workspace.els.messages.contains(document.activeElement) ? document.activeElement : null;
        const name = focused?.name;
        const cursor = focused?.selectionStart;
        panel.refreshView();
        if (name) {
          const input = panel.workspace.els.messages.querySelector(`[name="${CSS.escape(name)}"]`);
          input?.focus();
          if (typeof cursor === "number") input?.setSelectionRange?.(cursor, cursor);
        }
      }
    }

    async function runWhichResident(query, { recoveryRetry = false } = {}) {
      const clean = String(query || "").trim();
      if (!clean || state.whichResident.busy) return;
      resetRequest();
      const previousId = state.whichResident.requestId || "";
      const requestSeq = Number(state.whichResident.requestSeq || 0) + 1;
      state.whichResident = {
        ...state.whichResident,
        query: recoveryRetry ? state.whichResident.query : clean,
        submittedQuery: clean,
        busy: true,
        requestSeq,
        retryCount: recoveryRetry ? Number(state.whichResident.retryCount || 0) : 0,
        requestId: "",
        result: null,
        error: "",
        residentId: "",
        messageId: "",
        inputStatus: "",
        resultLoading: false,
      };
      persistWhichResidentState({ immediate: true });
      renderAgentList();
      let awaitingReceipt = true;
      try {
        const started = await residentDiscovery.recommend({
          query: clean,
          limit: 5,
        });
        if (requestSeq !== state.whichResident.requestSeq) return;
        awaitingReceipt = false;
        // A retry can recover a previously admitted workflow. Its receipt
        // cannot acknowledge a different query now in the composer.
        if (started?.query && started.query !== clean) {
          throw new Error(window.PortalI18n.t("已找回上一次推荐请求。本次查询尚未提交，内容已保留在输入框中。"));
        }
        if (started?.status === "failed") {
          state.whichResident.requestId = String(started.request_id || "");
          throw new Error(started.error || "Resident 推荐请求失败");
        }
        if (started?.result) {
          state.whichResident = {
            ...state.whichResident,
            busy: false,
            requestId: String(started.request_id || ""),
            result: started.result,
            inputStatus: "completed",
          };
        } else {
          bindWhichResidentInputWatch(started, requestSeq);
        }
      } catch (error) {
        if (requestSeq !== state.whichResident.requestSeq) return;
        // A lost submission receipt may already have a workflow. Check it by
        // reading latest, never by issuing another recommendation.
        const unconfirmed = awaitingReceipt && temporaryReadFailure(error);
        state.whichResident = {
          ...state.whichResident,
          busy: unconfirmed,
          result: null,
          error: error.message || String(error),
          inputStatus: unconfirmed ? "unconfirmed" : "failed",
          previousId,
        };
        if (unconfirmed) retryLatest(requestSeq);
      }
      persistWhichResidentState({ immediate: true });
      renderAgentList();
      return !["failed", "unconfirmed"].includes(state.whichResident.inputStatus);
    }

    function stopUnavailableWhichResident(error, requestSeq) {
      if (temporaryReadFailure(error) || requestSeq !== Number(state.whichResident.requestSeq || 0)) return false;
      resetRequest();
      state.whichResident = {
        ...state.whichResident,
        busy: false,
        resultLoading: false,
        requestSeq: requestSeq + 1,
        inputStatus: "unavailable",
        error: `原查询无法读取，已停止自动重试；可修改查询后重新提交：${error.message || String(error)}`,
      };
      persistWhichResidentState({ immediate: true });
      renderAgentList();
      return true;
    }

    function scheduleWhichResidentRetry(kind, requestSeq, retry, delay = 2000) {
      if (retryTimers.has(kind) || requestSeq !== Number(state.whichResident.requestSeq || 0)) return;
      retryTimers.set(kind, window.setTimeout(() => {
        retryTimers.delete(kind);
        if (requestSeq !== Number(state.whichResident.requestSeq || 0)) return;
        retry();
      }, delay));
    }

    function retryLatest(requestSeq, current = () => true) {
      scheduleWhichResidentRetry("latest", requestSeq, () => {
        if (current()) void restoreLatestWhichResident(current);
      });
    }

    function retryWhichResidentResult(requestSeq) {
      scheduleWhichResidentRetry("result", requestSeq, () => {
        loadWhichResidentResult(requestSeq).catch(() => {});
      });
    }

    function retryCancelledWhichResident(requestSeq) {
      if (requestSeq !== state.whichResident.requestSeq || Number(state.whichResident.retryCount || 0) >= 1) return false;
      const query = String(state.whichResident.submittedQuery || "").trim();
      if (!query) return false;
      resetRequest();
      const retrySeq = requestSeq + 1;
      state.whichResident = {
        ...state.whichResident,
        requestSeq: retrySeq,
        busy: true,
        resultLoading: false,
        inputStatus: "retrying",
        error: "推荐任务被停止，正在重新提交一次",
        retryCount: 1,
      };
      persistWhichResidentState({ immediate: true });
      renderAgentList();
      scheduleWhichResidentRetry("cancelled", retrySeq, () => {
        if (state.whichResident.inputStatus !== "retrying") return;
        state.whichResident.busy = false;
        runWhichResident(query, { recoveryRetry: true }).catch(() => {});
      }, 1000);
      return true;
    }

    async function loadWhichResidentResult(requestSeq) {
      const finder = state.whichResident;
      if (
        requestSeq !== finder.requestSeq
        || !finder.busy
        || finder.resultLoading
        || !finder.residentId
        || !finder.messageId
      ) return;
      finder.resultLoading = true;
      try {
        const payload = await residentDiscovery.loadRecommendationResult({
          resident_id: finder.residentId,
          message_id: finder.messageId,
        });
        if (requestSeq !== state.whichResident.requestSeq || !state.whichResident.busy) return;
        const resultStatus = String(payload?.status || "").trim().toLowerCase();
        if (resultStatus === "cancelled" && retryCancelledWhichResident(requestSeq)) return;
        if (["failed", "cancelled", "unavailable", "missing"].includes(resultStatus)) {
          state.whichResident = {
            ...state.whichResident,
            busy: false,
            resultLoading: false,
            result: null,
            inputStatus: resultStatus,
            error: String(payload?.error || payload?.input_state?.error?.message || `Resident 推荐已${resultStatus === "cancelled" ? "取消" : "失败"}`),
          };
          stopObservation();
          return;
        }
        if (resultStatus !== "completed" || !payload.result) {
          if (state.whichResident.inputStatus === "completed" || payload?.input_state?.state === "completed"
              || resultStatus === "completed") retryWhichResidentResult(requestSeq);
          return;
        }
        state.whichResident = {
          ...state.whichResident,
          busy: false,
          resultLoading: false,
          result: payload.result,
          requestId: String(payload.request_id || state.whichResident.requestId || ""),
          error: "",
          inputStatus: "completed",
        };
        stopObservation();
      } catch (error) {
        if (requestSeq !== state.whichResident.requestSeq || !state.whichResident.busy) return;
        if (stopUnavailableWhichResident(error, requestSeq)) return;
        state.whichResident = {
          ...state.whichResident,
          busy: true,
          resultLoading: false,
          result: null,
          error: `推荐结果读取暂不可用，正在重试：${error.message || String(error)}`,
        };
        retryWhichResidentResult(requestSeq);
      } finally {
        if (requestSeq === state.whichResident.requestSeq) {
          state.whichResident.resultLoading = false;
          persistWhichResidentState({ immediate: true });
          renderAgentList();
        }
      }
    }

    function bindWhichResidentInputWatch(handle, requestSeq) {
      const residentId = String(handle?.resident_id || state.whichResident.residentId || "").trim();
      const messageId = String(handle?.message_id || state.whichResident.messageId || "").trim();
      if (!residentId || !messageId) throw new Error("Resident 推荐未返回消息身份");
      clearRetry("watch");
      whichResidentInputWatch?.destroy?.();
      state.whichResident.residentId = residentId;
      state.whichResident.messageId = messageId;
      state.whichResident.requestId = String(handle?.request_id || state.whichResident.requestId || "");
      state.whichResident.inputStatus = String(handle?.status || handle?.inputStatus || "queued");
      whichResidentInputWatch = window.PortalResidentProtocol.watchInputState(
        residentId,
        messageId,
        update => {
          if (requestSeq !== state.whichResident.requestSeq || !state.whichResident.busy) return;
          if (update.type === "error") {
            if (stopUnavailableWhichResident(update.error, requestSeq)) return;
            state.whichResident.error = `状态读取暂不可用，正在重试：${update.error?.message || String(update.error || "未知错误")}`;
            scheduleWhichResidentRetry("watch", requestSeq, () => {
              bindWhichResidentInputWatch(state.whichResident, requestSeq);
            });
            persistWhichResidentState({ immediate: true });
            renderAgentList();
            return;
          }
          const inputState = update.input_state;
          if (!inputState) return;
          clearRetry("watch");
          const status = String(inputState.state || "");
          if (status === "cancelled" && retryCancelledWhichResident(requestSeq)) return;
          state.whichResident.inputStatus = status;
          state.whichResident.error = "";
          if (["failed", "cancelled", "missing", "unavailable"].includes(status)) {
            stopObservation();
            state.whichResident.busy = false;
            state.whichResident.resultLoading = false;
            state.whichResident.error = String(inputState.error?.message || `Resident 推荐已${status === "cancelled" ? "取消" : "失败"}`);
          } else if (status === "completed") {
            stopObservation();
            loadWhichResidentResult(requestSeq).catch(() => {});
          }
          persistWhichResidentState({ immediate: true });
          renderAgentList();
        },
        { historyLimit: 1 },
      );
      persistWhichResidentState({ immediate: true });
      if (state.whichResident.inputStatus === "queued" && !retryTimers.has("result")) {
        loadWhichResidentResult(requestSeq).catch(() => {});
      }
    }

    async function restoreLatestWhichResident(current = () => true) {
      const unconfirmed = state.whichResident.inputStatus === "unconfirmed";
      if ((state.whichResident.busy && !state.whichResident.messageId && !unconfirmed && state.whichResident.inputStatus !== "retrying")
        || retryTimers.has("cancelled")) return;
      // A submission that failed before the server recorded it is newer than anything
      // the server's latest record holds: keep its query and error.
      if (!state.whichResident.requestId && state.whichResident.submittedQuery
        && ["failed", "unavailable"].includes(String(state.whichResident.inputStatus || ""))) return;
      const observedRequestSeq = Number(state.whichResident.requestSeq || 0);
      const isCurrent = () => current() && observedRequestSeq === Number(state.whichResident.requestSeq || 0);
      clearRetry("latest");
      let latest;
      try {
        latest = await residentDiscovery.latestRecommendation();
      } catch (error) {
        if (!isCurrent()) return;
        if (temporaryReadFailure(error)) {
          retryLatest(observedRequestSeq, current);
        } else if (unconfirmed || state.whichResident.inputStatus === "retrying") {
          stopUnavailableWhichResident(error, observedRequestSeq);
        }
        return;
      }
      if (!isCurrent()) return;
      // The server records every accepted request, so a different request ID there is
      // newer than the result this page last showed (for example one sent from another tab).
      const latestRequestId = String(latest?.request_id || "");
      const finder = state.whichResident;
      const submittedQuery = String(latest?.query || latest?.result?.query || "");
      if (unconfirmed && (!latestRequestId || latestRequestId === finder.previousId || submittedQuery !== finder.submittedQuery)) {
        // The read recovered only older history. Preserve this submission's error and draft.
        finder.busy = false;
        finder.inputStatus = "failed";
        persistWhichResidentState({ immediate: true });
        renderAgentList();
        return;
      }
      // A newer draft belongs to the editor, even when another tab has
      // submitted a different query or this snapshot predates full-text storage.
      const query = finder.query && finder.query !== finder.submittedQuery
        ? finder.query : submittedQuery || finder.query || "";
      const failed = latest?.status === "failed";
      if (failed || (latest?.status === "completed" && latest.result)) {
        resetRequest();
        state.whichResident = {
          ...finder,
          query,
          submittedQuery,
          requestId: latestRequestId,
          requestSeq: observedRequestSeq + 1,
          residentId: "",
          messageId: "",
          busy: false,
          resultLoading: false,
          inputStatus: latest.status,
          result: failed ? null : latest.result,
          error: failed ? String(latest.error || "Resident 推荐请求失败") : "",
        };
        persistWhichResidentState({ immediate: true });
        renderAgentList();
        return;
      }
      const residentId = String(latest?.resident_id || "").trim();
      const messageId = String(latest?.message_id || "").trim();
      if (!residentId || !messageId) {
        if (finder.inputStatus === "retrying" || unconfirmed) {
          finder.busy = false;
          finder.inputStatus = "missing";
          finder.error = "未找到原推荐请求，已停止自动重试。";
          persistWhichResidentState({ immediate: true });
          renderAgentList();
        }
        return;
      }
      if (
        residentId === String(state.whichResident.residentId || "")
        && messageId === String(state.whichResident.messageId || "")
      ) {
        if (submittedQuery && finder.submittedQuery !== submittedQuery) {
          finder.query = query;
          finder.submittedQuery = submittedQuery;
          persistWhichResidentState({ immediate: true });
          renderAgentList();
        }
        if (finder.inputStatus === "retrying" && finder.submittedQuery) {
          finder.busy = false;
          await runWhichResident(finder.submittedQuery, { recoveryRetry: true });
        }
        return;
      }
      const requestSeq = observedRequestSeq + 1;
      resetRequest();
      state.whichResident = {
        ...state.whichResident,
        query,
        submittedQuery,
        retryCount: unconfirmed ? finder.retryCount : 0,
        requestId: String(latest.request_id || ""),
        busy: true,
        requestSeq,
        residentId,
        messageId,
        inputStatus: String(latest.status || "queued"),
        resultLoading: false,
        result: null,
        error: "",
      };
      persistWhichResidentState({ immediate: true });
      renderAgentList();
      bindWhichResidentInputWatch(latest, requestSeq);
    }

    const boundRecommendationCards = new WeakSet();

    function whichResidentDetailsKey(finder = state.whichResident) {
      return finder.requestId ? `request:${finder.requestId}`
        : finder.residentId && finder.messageId ? `message:${finder.residentId}:${finder.messageId}` : "";
    }

    function bindWhichResidentControls(root) {
      const card = root.querySelector(".whichResidentPanel");
      if (!card || boundRecommendationCards.has(card)) return;
      boundRecommendationCards.add(card);
      const details = card.querySelector('.whichResidentRequestDetails');
      if (details) {
        const requestKey = whichResidentDetailsKey();
        details.open = !!requestKey && state.whichResident.detailsRequestKey === requestKey
          && state.whichResident.detailsOpen === true;
        details.addEventListener('toggle', () => {
          if (details.isConnected && requestKey && whichResidentDetailsKey() === requestKey) {
            state.whichResident.detailsRequestKey = requestKey;
            state.whichResident.detailsOpen = details.open;
            persistWhichResidentState({ immediate: true });
          }
        });
      }
      root.querySelectorAll("[data-which-resident-open-id]").forEach(button => {
        button.addEventListener("click", () => openWhichResidentRecommendation(
          button.dataset.whichResidentOpenId || "",
        ).catch(error => window.PortalUI.toast(error.message || error, "error")));
      });
      root.querySelectorAll("[data-fork-source-resident-id]").forEach(button => {
        button.addEventListener("click", () => openWhichResidentFork(
          button.dataset.forkSourceResidentId || "",
        ).catch(error => window.PortalUI.toast(error.message || error, "error")));
      });
    }

    async function openWhichResidentFork(residentId) {
      const id = String(residentId || "").trim();
      const forkAdvice = state.whichResident.result?.fork_advice || {};
      const recommendation = state.whichResident.result?.recommendations?.find(item => item.resident_id === id)
        || (forkAdvice.source_resident_id === id ? {
          resident_id: id,
          title: forkAdvice.source_title || id,
          lineage_id: forkAdvice.source_lineage_id || "",
          lineage_title: forkAdvice.source_lineage_title || "",
        } : {});
      const exactResident = state.residents.find(item => String(item?.resident_id || "").trim() === id) || null;
      const sourceRoot = lineageSidebarRootByResidentId(id);
      const source = exactResident || sourceRoot || { resident_id: id, title: recommendation.title || id };
      const lineageId = String(recommendation.lineage_id || "").trim()
        || registeredLineageIdForResident(source)
        || registeredLineageIdForResident(sourceRoot);
      if (!id) throw new Error("缺少要创建分支的 Resident");
      if (!lineageId) {
        throw new Error("这个 Resident 不属于可写入 HATG 的 Lineage，无法创建分支");
      }
      await openResidentForkCreateModal(
        { ...source, resident_id: id, title: recommendation.title || source.title || id },
        {
          draftText: recommendationQuery(),
          intent: "lineage",
          lineageId,
        },
      );
    }

    function recommendationQuery() {
      const finder = state.whichResident;
      return String(finder.result?.query || finder.submittedQuery || finder.query || "").trim();
    }

    async function openWhichResidentRecommendation(residentId) {
      const query = recommendationQuery();
      const opened = await selectResident(residentId, {
        forceView: true,
        revealInGraph: true,
      });
      if (opened) appendChatWorkspaceDraft(query);
      return opened;
    }

    function persistWhichResidentState({ immediate = false } = {}) {
      const finder = state.whichResident || {};
      const payload = {
        version: 10,
        query: String(finder.query || ""),
        submitted_query: String(finder.submittedQuery || ""),
        result: compactWhichResidentResult(finder.result),
        request_id: String(finder.requestId || ""),
        previous_id: finder.inputStatus === "unconfirmed" ? finder.previousId : undefined,
        resident_id: String(finder.residentId || ""),
        message_id: String(finder.messageId || ""),
        details_request_key: String(finder.detailsRequestKey || ""),
        details_open: finder.detailsOpen === true,
        input_status: String(finder.inputStatus || ""),
        retry_count: Number(finder.retryCount || 0),
        error: String(finder.error || ""),
        busy: finder.busy === true,
        saved_at: new Date().toISOString(),
      };
      const patch = { whichResident: payload };
      if (immediate) writeLineageUiState(patch);
      else writeLineageUiStateSoon(patch);
    }

    let whichResidentStateHydrated = false;

    function restoreWhichResidentState(saved) {
      if (whichResidentStateHydrated) return;
      whichResidentStateHydrated = true;
      const restored = saved && typeof saved === "object" && !Array.isArray(saved)
        ? saved
        : {};
      // Earlier caches shortened model output. Recover it from the original
      // message under the current viewer's permissions, without re-submitting.
      const reloadResult = restored.version < 10 && restored.result && restored.resident_id && restored.message_id;
      const restoredResult = reloadResult ? null : compactWhichResidentResult(restored.result);
      const restoredStatus = String(restored.input_status || "");
      state.whichResident = {
        ...state.whichResident,
        query: String(restored.query || ""),
        submittedQuery: String(restored.submitted_query || restored.result?.query || ""),
        busy: !restoredResult && !["failed", "cancelled", "unavailable", "missing"].includes(restoredStatus)
          && Boolean(restored.resident_id && restored.message_id),
        result: restoredResult,
        requestId: String(restored.request_id || ""),
        previousId: String(restored.previous_id || ""),
        error: String(restored.error || ""),
        residentId: String(restored.resident_id || ""),
        messageId: String(restored.message_id || ""),
        detailsRequestKey: String(restored.details_request_key || ""),
        detailsOpen: restored.details_open === true,
        inputStatus: reloadResult ? "queued" : restoredStatus,
        retryCount: Number(restored.retry_count || 0),
        resultLoading: false,
      };
      if (restoredStatus === "unconfirmed") {
        state.whichResident.busy = true;
        return;
      }
      if ((restoredStatus === "retrying" || (restoredStatus === "cancelled" && state.whichResident.retryCount < 1))
          && state.whichResident.submittedQuery) {
        // Another tab may already have retried. Wait for the latest receipt
        // before resuming the one retry of this exact message.
        state.whichResident.busy = true;
        state.whichResident.inputStatus = "retrying";
        state.whichResident.retryCount = 1;
        return;
      }
      if (state.whichResident.busy) {
        const requestSeq = Number(state.whichResident.requestSeq || 0) + 1;
        state.whichResident.requestSeq = requestSeq;
        window.setTimeout(() => {
          if (requestSeq !== state.whichResident.requestSeq || state.whichResident.result) return;
          try {
            bindWhichResidentInputWatch(state.whichResident, requestSeq);
          } catch (error) {
            state.whichResident.busy = false;
            state.whichResident.error = error.message || String(error);
            renderAgentList();
          }
        }, 0);
      }
    }

    return Object.freeze({
      whichResidentCardHtml, recommendationConversationView, refreshRecommendationChats,
      restoreLatestWhichResident, bindWhichResidentControls, restoreWhichResidentState,
    });
  }

  return Object.freeze({
    createWhichResident, dependencies: DEPENDENCIES,
  });
})();
