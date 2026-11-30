// Knowledge board: the local query, exact Knowledge ID lookup and semantic search.

function requestedSemanticSearchId() {
  const params = new URLSearchParams(window.location.search);
  return String(params.get("semantic") || params.get("search") || "").trim();
}

function matchesQuery(item, q) {
  if (!q) return true;
  const hay = `${item.title || ""}\n${item.preview || ""}\n${item.kb_id || ""}`.toLowerCase();
  return hay.includes(q.toLowerCase());
}

function looksLikeKnowledgeId(value) {
  return /^[a-z][a-z0-9-]*_[0-9a-f]+$/i.test(String(value || "").trim());
}

async function resolveExactKnowledgeQuery(value) {
  const query = String(value || "").trim();
  const seq = state.exactQuery.seq + 1;
  state.exactQuery = { seq, id: query, status: "", error: "" };
  if (!looksLikeKnowledgeId(query)) return;
  if ((state.raw?.items || []).some(item => String(item.kb_id || "").toLowerCase() === query.toLowerCase())) return;
  state.exactQuery.status = "loading";
  renderAll();
  try {
    const item = await window.PortalInstructionClient.execute("GetKnowledgeItem", { kb_id: query });
    if (seq !== state.exactQuery.seq) return;
    if (!item?.kb_id) throw new Error("服务返回了无效的知识条目");
    if (state.deletedKnowledgeIds.has(item.kb_id)) return;
    const existing = (state.raw?.items || []).filter(entry => entry.kb_id !== item.kb_id);
    state.raw = { ...(state.raw || {}), items: [item, ...existing] };
    state.indexPaging.total = Math.max(state.indexPaging.total, state.raw.items.length);
    state.exactQuery = { seq, id: query, status: "resolved", error: "" };
    renderAll();
  } catch (error) {
    if (seq !== state.exactQuery.seq) return;
    state.exactQuery = { seq, id: query, status: "error", error: error.status === 404 ? "未找到这个 Resource ID" : error.message || String(error) };
    renderAll();
  }
}

function activeSemanticSearchHasResults() {
  const active = state.semanticSearch?.activeJob?.();
  return !!active && Number(active.result_count || 0) > 0;
}

function initSemanticSearch() {
  if (state.semanticSearch) return state.semanticSearch;
  state.semanticSearch = window.PortalSemanticSearch.create({
    input: el.q,
    button: el.semanticBtn,
    panel: el.semanticPanel,
    identity: el.semanticIdentity,
    operations: window.PortalSemanticSearch.catalogOperations("knowledge"),
    initialActiveId: state.activeSemanticSearchId,
    projectionScope: "knowledge",
    identityOptions: {
      titleId: "knowledgeSemanticSearchTitle",
      idId: "knowledgeSemanticSearchId",
    },
    onStart: () => {
      state.query = "";
      state.activeSemanticSearchId = "";
      el.q.value = "";
      saveKnowledgeUiState();
      renderAll();
    },
    onActiveChange: searchId => {
      state.activeSemanticSearchId = String(searchId || "");
      if (searchId) {
        state.query = "";
        el.q.value = "";
      }
      saveKnowledgeUiState();
      if (semanticSearchReady) loadIndex().catch(alertError);
    },
    onError: alertError,
  });
  return state.semanticSearch;
}
