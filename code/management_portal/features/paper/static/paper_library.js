(() => {
  "use strict";

  if (window.PortalPaperLibrary) return;

  // The Library's data: the query with its filters, loading and loading more,
  // semantic search, the collection a semantic search, Collector job or CCF
  // list selects (its Papers and Chat scope), and the Markdown export.
  const DEPENDENCIES = Object.freeze([
    "$", "activeChatPaperId", "activeChatWorkspaceId", "alertError", "ccfCollectionChatScope",
    "ccfCollectionPapers", "ccfPaperAuthors", "ccfVenueYearLabel", "currentCcfEntry", "currentCcfVenue",
    "currentPaperIdentityReady", "esc", "isSemanticSearchReady", "loadChatHistory", "loadDetail", "paperApi",
    "renderAssistantContext", "renderChat", "renderCollectorJobs", "renderTree", "renderWorkspace", "state",
    "syncFavoriteButtons", "updateChatComposerState", "writeUiState",
  ]);

  function createLibrary(dependencies) {
    const missing = DEPENDENCIES.filter(name => dependencies?.[name] === undefined);
    if (missing.length) throw new Error(`PortalPaperLibrary is missing: ${missing.join(", ")}`);
    const {
      $, activeChatPaperId, activeChatWorkspaceId, alertError, ccfCollectionChatScope, ccfCollectionPapers,
      ccfPaperAuthors, ccfVenueYearLabel, currentCcfEntry, currentCcfVenue, currentPaperIdentityReady, esc,
      isSemanticSearchReady, loadChatHistory, loadDetail, paperApi, renderAssistantContext, renderChat,
      renderCollectorJobs, renderTree, renderWorkspace, state, syncFavoriteButtons, updateChatComposerState, writeUiState,
    } = dependencies;

    let baseCatalog = null;
    let catalogActor = "";
    let pendingKeyword = null;
    const searchText = new WeakMap();

    // Firefox dispatches click after pointerup. Keep the pressed result in
    // the DOM through that dispatch when a search response changes row order.
    function finishResultPress(signal) {
      if (!document.querySelector("#workspaceMain .paperRow:active, #folderTree [data-paper-id]:active")) return;
      return new Promise(resolve => {
        const listeners = new AbortController();
        const finish = () => {
          listeners.abort();
          setTimeout(resolve, 0);
        };
        const options = {capture: true, signal: listeners.signal};
        for (const event of ["pointerup", "pointercancel", "blur", "pagehide"]) {
          window.addEventListener(event, finish, options);
        }
        window.addEventListener("pointermove", event => {
          if (!event.buttons) finish();
        }, options);
        signal.addEventListener("abort", finish, options);
        if (signal.aborted) finish();
      });
    }

    // Preview ordinary keyword searches from the current principal's hydrated
    // rows while the server resolves analysis/summary matches and final rank.
    function keywordPreview(catalog, query) {
      const needle = query.trim().toLowerCase();
      const papers = catalog.papers.filter(paper => {
        if (!searchText.has(paper)) {
          const fields = ["id", "title", "authors", "venue", "year", "session", "tags",
            "workload", "platform", "architecture", "optimization", "abstract"];
          searchText.set(paper, fields.map(field => paper[field] || "").join("\n").toLowerCase());
        }
        return searchText.get(paper).includes(needle);
      });
      const matches = new Set(papers.map(row => row.id));
      function prune(nodes) {
        return nodes.flatMap(node => {
          const children = prune(node.children);
          const rows = node.papers.filter(row => matches.has(row.id));
          const count = rows.length + children.reduce((n, child) => n + child.count, 0);
          return count ? [{...node, papers: rows, children, count}] : [];
        });
      }
      return {...catalog, papers, folders: prune(catalog.folders),
        summary: {...catalog.summary, visible_count: papers.length}};
    }

    function libraryQuery() {
      delete state.filters.favorite;
      const params = new URLSearchParams({ compact: "1", preview_limit: "100" });
      const route=window.PortalPaperNavigation?.current?.current;
      if (state.query) params.set("q", state.query);
      if (state.mode === "library" && state.activeSemanticSearchId
          && (activeSemanticSearchHasResults() || !isSemanticSearchReady() || route?.kind==='search'&&route.id===state.activeSemanticSearchId)) params.set("semantic", state.activeSemanticSearchId);
      if (state.mode === "library" && !params.has("semantic") && (activeCollectorJobHasResults() || route?.kind==='collector'&&route.id===state.activeCollectorJobId)) params.set("collector", state.activeCollectorJobId);
      if (state.mode === "today") params.set("registered", "today");
      ["year", "venue", "tag", "project"].forEach(key => {
        const value = state.filters[key];
        if (value) params.set(key, value);
      });
      const suffix = params.toString();
      return `/paper/api/library${suffix ? `?${suffix}` : ""}`;
    }

    function activeSemanticSearchHasResults() {
      const active = state.semanticSearch?.activeJob?.();
      return !!active && Number(active.result_count || 0) > 0;
    }

    function activeCollectorJobHasResults() {
      if (!state.activeCollectorJobId) return false;
      const active = (state.collectorJobs || []).find(job => job.job_id === state.activeCollectorJobId);
      return !!active && Number(active.result_count || active.registered_count || 0) > 0;
    }

    function isCollectionMode(mode = state.mode) {
      return mode === "library" || mode === "today";
    }

    function isCcfCollectionMode(mode = state.mode) {
      return state.leftFace === "ccf" && mode === "library";
    }

    function hashString(text) {
      let hash = 0;
      for (let index = 0; index < text.length; index += 1) {
        hash = ((hash << 5) - hash + text.charCodeAt(index)) | 0;
      }
      return Math.abs(hash).toString(36);
    }

    function collectionChatScope() {
      if (isCcfCollectionMode()) return ccfCollectionChatScope();
      const summary = state.library?.summary || {};
      const semantic = summary.semantic_search || null;
      const collection = summary.paper_collection || null;
      const filters = {};
      Object.entries(state.filters || {}).forEach(([key, value]) => {
        const text = String(value || "").trim();
        if (text) filters[key] = text;
      });
      const payload = {
        mode: state.mode === "today" ? "today" : "library",
        query: String(state.query || "").trim(),
        filters,
        semantic_search_id: state.activeSemanticSearchId || "",
        collector_job_id: state.activeCollectorJobId || "",
      };
      const label = semantic
        ? window.PortalI18n.text`Semantic search: ${semantic.query || state.query || window.PortalI18n.t("current search")}`
        : collection
          ? window.PortalI18n.text`Paper collection: ${collection.direction || window.PortalI18n.t("current collection")}`
          : state.mode === "today"
            ? window.PortalI18n.t("Today")
            : window.PortalI18n.t("Paper Library");
      const summaryText = String(
        semantic?.query_interpretation
        || semantic?.notes
        || collection?.summary
        || collection?.error
        || (state.mode === "today" ? window.PortalI18n.t("Papers registered today.") : window.PortalI18n.t("Current paper library view."))
      ).trim();
      return { payload, label, summaryText, key: `paper-collection:${payload.mode}:${hashString(JSON.stringify(payload))}` };
    }

    function collectionPaperIds() {
      if (isCcfCollectionMode()) {
        return ccfCollectionPapers()
          .map(paper => String(paper.registered_paper_id || "").trim())
          .filter(Boolean)
          .slice(0, 120);
      }
      return (state.library?.papers || []).slice(0, 120).map(paper => String(paper.id || "").trim()).filter(Boolean);
    }

    function collectionItems() {
      if (!isCcfCollectionMode()) return [];
      return ccfCollectionPapers().slice(0, 120).map(paper => ({
        title: String(paper.title || "").trim(),
        authors: ccfPaperAuthors(paper),
        venue: ccfVenueYearLabel(currentCcfVenue(), currentCcfEntry() || state.ccfSelectedYear),
        year: String(currentCcfEntry()?.year || paper.year || "").trim(),
        doi: String(paper.doi || "").trim(),
        url: String(paper.url || paper.ee || paper.dblp_url || "").trim(),
        dblp_key: String(paper.key || paper.dblp_key || "").trim(),
        registered_paper_id: String(paper.registered_paper_id || "").trim(),
      }));
    }

    function collectionVisibleCount() {
      if (isCcfCollectionMode()) return ccfCollectionPapers().length;
      return state.library?.summary?.visible_count ?? collectionPaperIds().length;
    }

    async function loadLibrary({ keepDetail = true, hydrateDetail = true, startup = false, fromSearch = false } = {}) {
      pendingKeyword?.abort();
      pendingKeyword = null;
      const requestSeq = ++state.libraryRequestSeq;
      const favoriteRevision = state.favoriteRevision;
      const faceBefore = state.leftFace;
      const modeBefore = state.mode;
      // The catalog owns the sidebar. A paper may finish opening (or the user
      // may select another one) while this read is pending; retain that view.
      const preservesDetailView = () => keepDetail && state.detail?.paper
        && faceBefore === "library" && state.leftFace === faceBefore && state.mode === modeBefore && !isCollectionMode()
        && state.selectedId === state.detail.paper.id;
      state.libraryLoading = true;
      const header = $("libraryMeta");
      const renderHeaderError = error => {
        if (state.leftFace !== "library" || !header) return;
        header.replaceChildren();
        const retry = document.createElement('button');
        retry.type = 'button';
        retry.className = 'portalButton is-compact';
        retry.textContent = window.PortalI18n.t('刷新');
        retry.addEventListener('click', () => loadLibrary({keepDetail, hydrateDetail, startup}).catch(alertError));
        header.append(`${window.PortalI18n.t('错误')}: ${error.message || error} `, retry);
      };
      if (header && state.leftFace === "library") header.textContent = window.PortalI18n.t('Loading...');
      let firstPayload;
      const initialQuery = libraryQuery();
      const requestedHistory = new URLSearchParams(initialQuery.split('?')[1] || '');
      try {
        const principal = state.principalId;
        if (startup && initialQuery === "/paper/api/library?compact=1&preview_limit=100") {
          if (!principal) throw new Error(window.PortalI18n.t("请刷新页面以重新确认登录身份。"));
          const cache = await window.PortalPaperCatalogCache.open(principal);
          const syncPage = async () => {
            const response = await paperApi.request("/paper/api/library/sync", {method: "POST",
              body: {principal, cursor: cache.cursor}});
            if (principal !== state.principalId) return null;
            await cache.advance(response);
            return response;
          };
          try {
            if (!cache.cursor) {
              const page = await syncPage();
              if (!page) { cache.close(); return null; }
              if (!page.more) cache.close();
              else void refresh();
            } else {
              void refresh();
            }
            baseCatalog = cache;
            catalogActor = principal;
            firstPayload = cache.payload;
          } catch (error) { cache.close(); throw error; }

          async function refresh() {
            let changed = false;
            try {
              let page;
              do {
                page = await syncPage();
                if (!page) return;
                changed ||= page.reset || page.upserts.length > 0 || page.removed.length > 0
                  || !!(page.favorite_added || page.favorite_removed);
              } while (page.more && principal === state.principalId);
            } catch { /* A retry resumes after the last committed page. */ }
            finally { cache.close(); }
            if (!changed || requestSeq !== state.libraryRequestSeq || principal !== state.principalId
                || libraryQuery() !== initialQuery) return;
            if (state.paperListScope !== "library" || state.leftFace !== "library") return;
            state.library = cache.payload;
            if (state.paperHome) state.paperOverview = cache.payload.summary;
            if (favoriteRevision === state.favoriteRevision && !state.favoritePending.size) {
              state.favoriteIds = new Set(cache.payload.favorite_ids);
            }
            renderFilters();
            renderTree();
            if (isCollectionMode()) renderWorkspace();
          }
        } else {
          const local = principal && principal === catalogActor && baseCatalog?.payload;
          if (fromSearch && !requestedHistory.has("q") && local && requestedHistory.size === 2) {
            firstPayload = local;
          } else {
            const keyword = requestedHistory.get("q");
            const controller = keyword ? new AbortController() : null;
            pendingKeyword = controller;
            if (fromSearch && keyword && local && requestedHistory.size === 3) {
              state.library = keywordPreview(local, keyword);
              state.libraryLoading = false;
              state.libraryRenderLimit = 100;
              state.paperTreeRenderLimit = 240;
              renderTree();
              renderWorkspace();
            }
            const cachedTotals = keyword && local && !requestedHistory.has("semantic") && !requestedHistory.has("collector");
            const endpoint = cachedTotals ? initialQuery + "&matches_only=1" : initialQuery;
            firstPayload = await paperApi.request(endpoint, controller ? {signal: controller.signal} : {});
            if (keyword && fromSearch) await finishResultPress(controller.signal);
            if (cachedTotals) {
              const current = baseCatalog.payload;
              firstPayload = {...firstPayload, filters: current.filters,
                summary: {...current.summary, ...firstPayload.summary}};
            }
            if (pendingKeyword === controller) pendingKeyword = null;
          }
        }
      } catch (error) {
        if (requestedHistory.has("q") && (requestSeq !== state.libraryRequestSeq || libraryQuery() !== initialQuery)) return null;
        if (requestSeq === state.libraryRequestSeq) {
          state.libraryLoading = false;
          renderHeaderError(error);
          if (!preservesDetailView()) renderWorkspace();
        }
        throw error;
      }
      if (requestSeq !== state.libraryRequestSeq) return null;
      if (requestedHistory.has("q") && libraryQuery() !== initialQuery) return null;
      const missingSemantic = requestedHistory.get('semantic') && !firstPayload.summary?.semantic_search;
      const missingCollector = requestedHistory.get('collector') && !firstPayload.summary?.paper_collection;
      if (missingSemantic || missingCollector) {
        // A restored ID is not evidence that this request asked for its results.
        // Lose only the unavailable selection; never reject Reader startup.
        if (missingSemantic && state.activeSemanticSearchId === requestedHistory.get('semantic')) {
          state.activeSemanticSearchId = '';
          state.semanticSearch?.clearActive?.({ notify: false });
        }
        if (missingCollector && state.activeCollectorJobId === requestedHistory.get('collector')) {
          state.activeCollectorJobId = '';
          renderCollectorJobs();
        }
        writeUiState();
        window.PortalUI.toast(window.PortalI18n.t('该次历史结果已不可用，请刷新历史列表。'), 'warning');
        try {
          firstPayload = await paperApi.request(libraryQuery());
        } catch (error) {
          if (requestSeq === state.libraryRequestSeq) {
            state.libraryLoading = false;
            renderHeaderError(error);
          }
          throw error;
        }
        if (requestSeq !== state.libraryRequestSeq) return null;
      }
      state.library = firstPayload;
      state.libraryRenderLimit = 100;
      state.paperTreeRenderLimit = 240;
      state.libraryPageLoading = false;
      if (normalizePaperFiltersForLibrary()) {
        writeUiState();
        let normalizedPayload;
        try {
          normalizedPayload = await paperApi.request(libraryQuery());
        } catch (error) {
          if (requestSeq === state.libraryRequestSeq) {
            state.libraryLoading = false;
            renderHeaderError(error);
            if (!preservesDetailView()) renderWorkspace();
          }
          throw error;
        }
        if (requestSeq !== state.libraryRequestSeq) return null;
        state.library = normalizedPayload;
      }
      if (favoriteRevision === state.favoriteRevision && !state.favoritePending.size) {
        state.favoriteIds = new Set(state.library.favorite_ids || []);
      }
      renderFilters();
      renderTree();
      if (!isCollectionMode()) {
        if (!keepDetail || !state.selectedId) {
          const first = state.library.papers?.[0];
          if (first) state.selectedId = first.id;
        }
        if (state.selectedId) {
          const exists = (state.library.papers || []).some(p => p.id === state.selectedId);
          if (!exists && !keepDetail) state.selectedId = state.library.papers?.[0]?.id || "";
        }
        if (hydrateDetail && state.selectedId && !state.detail) {
          try {
            await loadDetail(state.selectedId, { render: false });
          } catch {
            state.selectedId = "";
            state.detail = null;
            writeUiState();
          }
        }
      }
      if (requestSeq !== state.libraryRequestSeq) return null;
      state.libraryLoading = false;
      if (preservesDetailView()) {
        syncFavoriteButtons();
        return state.library;
      }
      renderWorkspace();
      renderAssistantContext();
      await currentPaperIdentityReady();
      if (requestSeq !== state.libraryRequestSeq) return null;
      renderChat();
      updateChatComposerState();
      if (isCollectionMode()) {
        loadChatHistory({ paperId: activeChatPaperId(), workspaceId: activeChatWorkspaceId(), render: true }).catch(alertError);
      }
      return state.library;
    }

    async function loadMoreLibrary() {
      if (state.libraryPageLoading || !state.library?.papers) return;
      const offset = state.libraryRenderLimit;
      if (state.library.indexedFolders) {
        state.libraryRenderLimit = Math.min(offset + 100, state.library.papers.length);
        renderWorkspace();
        return;
      }
      const expected = state.library.papers.slice(offset, offset + 100);
      if (!expected.length) return;
      const requestSeq = state.libraryRequestSeq;
      const params = new URLSearchParams(libraryQuery().split("?")[1] || "");
      params.delete("preview_limit");
      params.set("rows_only", "1");
      params.set("offset", String(offset));
      params.set("limit", String(expected.length));
      state.libraryPageLoading = true;
      const button = $("loadMoreLibraryBtn");
      if (button) button.disabled = true;
      try {
        const payload = await paperApi.request(`/paper/api/library?${params}`);
        if (requestSeq !== state.libraryRequestSeq) return;
        const rows = payload.papers || [];
        if (rows.length !== expected.length || rows.some((row, index) => row.id !== expected[index].id)) {
          await loadLibrary({ keepDetail: true, hydrateDetail: false });
          return;
        }
        state.library.papers.splice(offset, rows.length, ...rows);
        state.libraryRenderLimit = offset + rows.length;
        renderWorkspace();
      } finally {
        state.libraryPageLoading = false;
        const currentButton = $("loadMoreLibraryBtn");
        if (currentButton) currentButton.disabled = false;
      }
    }

    function renderFilters() {
      if ($("searchInput").value !== state.query) $("searchInput").value = state.query;
      const filters = state.library?.filters || {};
      fillSelect("yearFilter", "All years", filters.years || [], state.filters.year);
      fillSelect("venueFilter", "All venues", filters.venues || [], state.filters.venue);
      fillSelect("tagFilter", "All tags", [...(filters.tags || []), ...(filters.workload || []), ...(filters.platform || []), ...(filters.architecture || []), ...(filters.optimization || [])], state.filters.tag);
      fillSelect("projectFilter", "All projects", filters.projects || [], state.filters.project);
    }

    function normalizePaperFiltersForLibrary() {
      const filters = state.library?.filters || {};
      const allowed = {
        year: new Set((filters.years || []).map(String)),
        venue: new Set((filters.venues || []).map(String)),
        tag: new Set([...(filters.tags || []), ...(filters.workload || []), ...(filters.platform || []), ...(filters.architecture || []), ...(filters.optimization || [])].map(String)),
        project: new Set((filters.projects || []).map(String)),
      };
      let changed = false;
      for (const key of ["year", "venue", "tag", "project"]) {
        const value = String(state.filters?.[key] || "").trim();
        if (value && !allowed[key].has(value)) {
          state.filters[key] = "";
          changed = true;
        }
      }
      return changed;
    }

    function initSemanticSearch() {
      if (state.semanticSearch) return state.semanticSearch;
      const client = {
        get: path => paperApi.request(path, { cache: "no-store" }),
        post: (path, body) => paperApi.request(path, {
          method: "POST",
          body: JSON.stringify(body || {}),
        }),
      };
      state.semanticSearch = window.PortalSemanticSearch.create({
        input: "searchInput",
        button: "semanticSearchBtn",
        panel: "semanticSearchList",
        client,
        initialActiveId: state.activeSemanticSearchId,
        projectionScope: "paper",
        toggleActive: false,
        startPayload: () => ({ project: String(state.filters.project || "") }),
        urls: {
          list: "/paper/api/semantic-searches",
          start: "/paper/api/semantic-search/start",
          refresh: "/paper/api/semantic-search/refresh",
          delete: "/paper/api/semantic-search/delete",
        },
        labels: { idle: "Paper Semantic", starting: "Starting", results: "results", searching: "searching", error: "error" },
        isDisabled: () => state.leftFace === "ccf",
        confirmRemove: () => window.PortalUI.confirmAction("delete", "这个语义搜索条目"),
        onStart: () => {
          window.dispatchEvent(new CustomEvent('portal:paper-main-list-save'));
          clearTimeout(state.searchTimer);
          state.searchTimer = null;
          state.query = "";
          state.activeSemanticSearchId = "";
          state.activeCollectorJobId = "";
          $("searchInput").value = "";
          writeUiState();
          renderCollectorJobs();
          if (isSemanticSearchReady()) loadLibrary({ keepDetail: false }).catch(alertError);
        },
        onSelect: searchId => {
          window.dispatchEvent(new CustomEvent('portal:paper-main-list-save'));
          state.mode = 'library'; state.leftFace = 'library';
          state.query = ''; state.filters = {}; $('searchInput').value = '';
          window.dispatchEvent(new CustomEvent('portal:paper-history-open'));
          // Only a user selecting a saved search creates a history entry.
          // Background catalog notifications must never navigate off a paper.
          if (searchId) {
            if(window.PortalPaperNavigation?.current){window.PortalPaperNavigation.current.selectResult('search',searchId);return;}
            const address = new URL(window.location.href);
            if (address.searchParams.get('semantic') !== searchId || address.searchParams.has('paper')) {
              address.searchParams.delete('paper');
              address.searchParams.set('semantic', searchId);
              history.pushState(history.state || {}, '', address.href);
            }
          }
        },
        onActiveChange: searchId => {
          const route=window.PortalPaperNavigation?.current?.current;
          if(route&&String(searchId||'')!==(route.kind==='search'?route.id:''))return;
          state.activeSemanticSearchId = String(searchId || "");
          if (state.activeSemanticSearchId) state.activeCollectorJobId = "";
          writeUiState();
          renderCollectorJobs();
          if (isSemanticSearchReady()) loadLibrary({ keepDetail: false }).catch(alertError);
        },
        onError: alertError,
        onJobsChange: jobs => refreshSemanticLanguage(jobs),
      });
      return state.semanticSearch;
    }

    function refreshSemanticLanguage(jobs = state.semanticSearch?.jobs?.() || []) {
      const label = $("semanticSearchBtn")?.querySelector("[data-semantic-label]");
      if (label) label.textContent = window.PortalI18n.t(label.textContent === "Starting" ? "Starting" : "Paper Semantic");
      for (const job of jobs) {
        const row = Array.from($("semanticSearchList")?.querySelectorAll("[data-semantic-select]") || [])
          .find(element => element.dataset.semanticSelect === job.search_id);
        const status = row?.querySelector(".portalSemanticStatus");
        if (status) status.textContent = job.status === "done"
          ? window.PortalI18n.text`${Number(job.result_count || 0)} results`
          : window.PortalI18n.t(job.status === "running" ? "Searching" : job.status === "error" ? "Failed" : "Queued");
      }
    }

    function currentLibraryMarkdown() {
      return (state.library?.papers || [])
        .map(paper => `- ${String(paper.title || "").trim()}`)
        .filter(line => line !== "-")
        .join("\n");
    }

    async function exportLibraryMarkdown() {
      const text = currentLibraryMarkdown();
      if (!text) return;
      await window.PortalUI.copyText(text, "Paper list");
      const btn = $("exportLibraryMarkdownBtn");
      if (btn) {
        const oldText = btn.textContent;
        btn.textContent = "Copied";
        setTimeout(() => {
          if ($("exportLibraryMarkdownBtn") === btn) btn.textContent = oldText;
        }, 1400);
      }
    }

    // A keyword response reuses the full catalog's facets. Preserve native
    // options, selection and focus when the list of choices is unchanged.
    const selectChoices = new WeakMap();
    function fillSelect(id, label, values, selected) {
      const select = $(id);
      const choices = [...new Set(values.map(value => String(value || "").trim()).filter(Boolean))];
      const previous = selectChoices.get(select);
      const prompt = window.PortalI18n.t(label);
      if (!previous || choices.length !== previous.length || choices.some((v, i) => v !== previous[i])) {
        const options = document.createDocumentFragment();
        const placeholder = new Option(prompt, "");
        placeholder.dataset.portalI18nText = label;
        options.append(placeholder);
        for (const value of choices) options.append(new Option(value, value));
        select.replaceChildren(options);
        selectChoices.set(select, choices);
      } else if (select.options[0].text !== prompt) {
        select.options[0].text = prompt;
      }
      const value = selected || "";
      if (select.value !== value) select.value = choices.includes(value) ? value : "";
    }

    return Object.freeze({
      activeCollectorJobHasResults, collectionChatScope, collectionItems, collectionPaperIds,
      collectionVisibleCount, exportLibraryMarkdown, hashString, initSemanticSearch, isCollectionMode,
      loadLibrary, loadMoreLibrary, refreshSemanticLanguage,
    });
  }

  window.PortalPaperLibrary = Object.freeze({ createLibrary, dependencies: DEPENDENCIES });
})();
