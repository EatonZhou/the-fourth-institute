(() => {
  "use strict";

  if (window.PortalRepoWorkspaceCatalog) return;

  // The Repo records behind the board: every page of the records matching
  // the query and Project filter, cancelling a superseded query, the semantic
  // search scope, the descriptions generated for cards and the automation
  // statuses of dirty checkouts. A reply to a superseded query is dropped.
  const DEPENDENCIES = Object.freeze([
    "elements", "readRepo", "writeRepo", "runInstruction", "loadWorkspace", "queryState", "renderProjectOptions",
    "renderRepoBoard", "renderWorkspace", "repoStateHtml", "resourceServiceRecovery", "showToast", "state",
    "updateAutomationControls", "updateModeControls", "writeQuery",
  ]);

  function createCatalog(dependencies) {
    const missing = DEPENDENCIES.filter(name => dependencies?.[name] === undefined);
    if (missing.length) throw new Error(`PortalRepoWorkspaceCatalog is missing: ${missing.join(", ")}`);
    const {
      elements, readRepo, writeRepo, runInstruction, loadWorkspace, queryState, renderProjectOptions, renderRepoBoard,
      renderWorkspace, repoStateHtml, resourceServiceRecovery, showToast, state, updateAutomationControls,
      updateModeControls, writeQuery,
    } = dependencies;

    const REPO_QUERY_LIMIT = 500;
    const DESCRIPTION_LIMIT = 120;

    function cancelRepoQuery(reason = 'owner_disposed') {
      window.PortalAPI.abortRequest(state.requestController, reason);
      state.requestController = null;
      state.requestSequence += 1;
      state.descriptionPending.forEach(id => state.descriptionAttempted.delete(id));
      state.descriptionPending.clear();
      state.automationStatusLoading = false;
    }

    async function queryAllRepoRecords({q = "", project = "", signal} = {}) {
      const recordsById = new Map();
      let offset = 0;
      while (true) {
        const filters = { resource_types: ["repo"], include_attributes: true, limit: REPO_QUERY_LIMIT, offset };
        if (q) filters.q = q;
        if (project) filters.projects = [project];
        const payload = await runInstruction("QueryResourceCatalog", filters, { signal });
        const page = Array.isArray(payload.resources) ? payload.resources : [];
        const previousSize = recordsById.size;
        page.forEach(record => {
          const id = String(record?.resource_id || "").trim();
          if (id) recordsById.set(id, record);
        });
        const total = Number(payload.total);
        offset += page.length;
        if (
          !page.length
          || page.length < REPO_QUERY_LIMIT
          || recordsById.size === previousSize
          || (Number.isFinite(total) && offset >= total)
        ) break;
      }
      return [...recordsById.values()];
    }

    function initializeSemanticSearch() {
      state.semanticSearch = window.PortalSemanticSearch?.create({
        input: elements.query,
        button: elements.semanticButton,
        panel: elements.semanticPanel,
        identity: elements.semanticIdentity,
        identityOptions: {
          titleId: "repoSemanticSearchTitle",
          idId: "repoSemanticSearchId",
        },
        projectionScope: "repo",
        operations: window.PortalSemanticSearch.catalogOperations("repo", runInstruction),
        initialActiveId: queryState().semantic,
        onStart: () => {
          elements.query.value = "";
          state.mode = "board";
          writeQuery({ q: "", semantic: "", item: "", tab: "", path: "", file: "" });
          loadRepos();
        },
        onActiveChange: searchId => {
          // Refreshing the saved search must not replace a linked or resumed workspace.
          const current = queryState();
          if (current.item && current.semantic && (!searchId || current.semantic === searchId)) {
            if (!searchId) writeQuery({ semantic: "" });
            applyVisibleRecords({ render: false });
            return;
          }
          state.mode = "board";
          if (searchId) {
            elements.query.value = "";
            writeQuery({ q: "", semantic: searchId, item: "", tab: "", path: "", file: "" });
          } else {
            writeQuery({ semantic: "", item: "" });
          }
          applyVisibleRecords();
        },
        onError: (_error, message) => showToast(message, "error"),
      });
    }

    function applyVisibleRecords({ render = true } = {}) {
      state.visibleRecords = state.semanticSearch
        ? state.semanticSearch.filterAndSort(
            state.records,
            record => record.resource_id,
          )
        : state.records.slice();
      elements.count.textContent = state.semanticSearch?.activeId()
        ? window.PortalI18n.text`${state.visibleRecords.length} 个语义匹配`
        : window.PortalI18n.text`${state.records.length} 个 Repo`;
      updateModeControls();
      if (!render) return;
      if (state.mode === "board") renderRepoBoard();
      else if (state.overview?.id === state.selectedId) renderWorkspace();
    }

    async function loadRepoDescriptions(records, {
      render = true,
      querySequence = state.requestSequence,
      signal,
    } = {}) {
      if (querySequence !== state.requestSequence) return null;
      const missing = (Array.isArray(records) ? records : []).filter(record => {
        const id = String(record?.resource_id || "").trim();
        return id
          && !String(record?.summary || "").trim()
          && !state.descriptionAttempted.has(id);
      });
      if (!missing.length) return null;
      const ids = missing.map(record => String(record.resource_id));
      ids.forEach(id => {
        state.descriptionAttempted.add(id);
        state.descriptionPending.add(id);
        state.descriptionFailed.delete(id);
      });
      if (render && state.mode === "board") renderRepoBoard();
      try {
        // The catalog can span more than one GenerateRepoDescriptions request.
        for (let offset = 0; offset < ids.length; offset += DESCRIPTION_LIMIT) {
          if (signal?.aborted || querySequence !== state.requestSequence) return null;
          const batch = ids.slice(offset, offset + DESCRIPTION_LIMIT);
          const payload = await writeRepo("GenerateRepoDescriptions", {
            repo_ids: batch,
          }, { signal, timeoutMs: 0 });
          if (querySequence !== state.requestSequence) return null;
          const descriptions = new Map(
            (Array.isArray(payload.repos) ? payload.repos : [])
              .map(item => [String(item?.id || ""), String(item?.description || "").trim()])
              .filter(([id, description]) => id && description),
          );
          state.records.forEach(record => {
            const description = descriptions.get(String(record.resource_id || ""));
            if (description) record.summary = description;
          });
          // A skipped checkout without a description is no longer pending.
          batch.forEach(id => {
            if (!descriptions.has(id)) state.descriptionFailed.add(id);
            state.descriptionPending.delete(id);
          });
        }
      } catch (error) {
        if (querySequence !== state.requestSequence) return null;
        ids.forEach(id => {
          if (!state.descriptionPending.has(id)) return;
          if (error?.name === "AbortError") state.descriptionAttempted.delete(id);
          else state.descriptionFailed.add(id);
        });
        throw error;
      } finally {
        // cancelRepoQuery already cleared the old query's pending IDs. A
        // delayed response must not clear the replacement query's IDs.
        if (querySequence === state.requestSequence) {
          ids.forEach(id => state.descriptionPending.delete(id));
          applyVisibleRecords({ render });
        }
      }
    }

    function queryVersionIsCurrent(querySequence) {
      return querySequence == null || querySequence === state.requestSequence;
    }

    async function loadAutomationStatuses(records, {
      render = true,
      querySequence = null,
      signal,
    } = {}) {
      if (!queryVersionIsCurrent(querySequence)) return [];
      const values = Array.isArray(records) ? records : [];
      const ids = [...new Set(values.map(record => (
        typeof record === "string" ? record : record?.resource_id
      )).map(value => String(value || "").trim()).filter(Boolean))];
      const names = new Map(values
        .filter(record => record && typeof record === "object" && record.resource_id)
        .map(record => [String(record.resource_id), String(record.title || record.resource_id)]));
      if (!ids.length) {
        state.automationStatusLoaded = true;
        updateAutomationControls();
        return [];
      }
      state.automationStatusLoading = true;
      updateAutomationControls();
      if (render && state.mode === "board") renderRepoBoard();
      const output = [];
      try {
        for (let offset = 0; offset < ids.length; offset += 120) {
          const payload = await readRepo("GetRepoAutomationStatus", { repo_ids: ids.slice(offset, offset + 120) }, { signal });
          if (!queryVersionIsCurrent(querySequence)) return [];
          const statuses = Array.isArray(payload.repos) ? payload.repos : [];
          output.push(...statuses);
        }
        if (!queryVersionIsCurrent(querySequence)) return [];
        names.forEach((name, id) => state.automationNames.set(id, name));
        output.forEach(item => {
          if (item?.id) state.automationStatuses.set(String(item.id), item);
        });
        state.automationStatusLoaded = true;
        return output;
      } finally {
        if (queryVersionIsCurrent(querySequence)) {
          state.automationStatusLoading = false;
          updateAutomationControls();
          if (render && state.mode === "board") renderRepoBoard();
        }
      }
    }

    async function loadRepos({
      keepWorkspace = true,
      propagateServiceUnavailable = false,
    } = {}) {
      cancelRepoQuery('repo_query_replaced');
      const controller = new AbortController();
      state.requestController = controller;
      const sequence = state.requestSequence;
      const current = queryState();
      elements.query.value = current.q;
      elements.count.textContent = window.PortalI18n.t("正在加载…");
      try {
        const records = await queryAllRepoRecords({...current, signal: controller.signal});
        if (sequence !== state.requestSequence) return;
        state.records = records;
        renderProjectOptions(state.records);
        const requestedId = current.item;
        if (requestedId) {
          if (requestedId !== state.selectedId) state.overview = null;
          state.selectedId = requestedId;
          state.mode = "workspace";
        }
        applyVisibleRecords({ render: false });
        if (state.mode === "board") {
          renderRepoBoard();
        } else if (
          keepWorkspace
          && state.selectedId
          && state.overview?.id === state.selectedId
        ) {
          renderWorkspace();
        } else if (state.selectedId) {
          await loadWorkspace();
        } else {
          state.mode = "board";
          renderRepoBoard();
        }
        loadAutomationStatuses(state.records, {
          querySequence: sequence,
          signal: controller.signal,
        })
          .catch(() => {
            if (sequence !== state.requestSequence) return;
            state.automationStatusLoaded = false;
            updateAutomationControls();
          });
        loadRepoDescriptions(state.records, {
          querySequence: sequence,
          signal: controller.signal,
        }).catch(error => {
          if (sequence !== state.requestSequence || error?.name === "AbortError") return;
          if (state.mode === "board") {
            showToast(window.PortalI18n.t("部分 Repo 简介暂未生成，可刷新页面重试。"), "error");
          }
        });
      } catch (error) {
        if (sequence !== state.requestSequence) return;
        if (resourceServiceRecovery.isUnavailable(error)) {
          if (propagateServiceUnavailable) throw error;
          void resourceServiceRecovery.check();
          return;
        }
        elements.count.textContent = window.PortalI18n.t("暂不可用");
        elements.workspace.innerHTML = repoStateHtml(error.message || error, {
          state: "error",
          title: window.PortalI18n.t("Repo 资源不可用"),
        });
      }
    }

    return Object.freeze({
      cancelRepoQuery, initializeSemanticSearch, loadAutomationStatuses, loadRepos, queryAllRepoRecords,
    });
  }

  window.PortalRepoWorkspaceCatalog = Object.freeze({ createCatalog, dependencies: DEPENDENCIES });
})();
