(() => {
  "use strict";

  if (window.PortalArticleWorkspaceCatalog) return;

  // The registered Articles: loading them, the Project menu and library
  // selectors, the header search with semantic results, the Project identity,
  // the remembered selection, and selecting an Article with everything it
  // loads.
  const DEPENDENCIES = Object.freeze([
    "$", "activeDocument", "articleProjects", "articleRoot", "articleStateHtml", "cancelPdf", "clearEditor", "selectComments", "selectArticleChat",
    "detailHistory", "detailResourceGuest", "documentIsDirty", "esc", "hasDirtyDocuments", "loadArticleChat",
    "loadArticleGit", "loadBuild", "loadFiles", "loadSemanticIndex", "loadSettings", "openArticleFile",
    "queryState", "renderBuildSummary", "renderCompileMenu", "renderFileTree", "renderPdf",
    "renderSemanticNavigation", "renderSettings", "resetArticleGit", "resetFileListing", "scheduleArticleGitRefresh", "scheduleArticleContentRefresh",
    "selectedArticle", "setArticleResourceSearchOpen", "setOutputView", "setProjectMenu", "setTexlabStatus",
    "showPdfError", "showToast", "state", "updateSemanticUrl", "updateUrl", "readingPosition",
  ]);

  // The board owns discovery, while the mounted workbench keeps files and unsaved edits.
  function createBoard({ $, state, esc, articleProjects, readingPosition, detailHistory, queryState,
    setProjectMenu, setArticleResourceSearchOpen, selectArticle, showToast, filteredArticles }) {
    const board = $("articleBoard");
    const input = $("articleResourceQuery");
    const order = $("articleBoardOrder");
    const project = $("articleBoardProject");
    const embedded = queryState().get("embedded") === "1";
    const storage = board && !embedded && window.PortalPageState?.create("article-library", {
      getUser: () => window.PortalIdentity?.username?.(),
    });
    const t = window.PortalI18n.t;
    const date = new Intl.DateTimeFormat(document.documentElement.lang || undefined, {
      year: "numeric", month: "short", day: "numeric", hour: "2-digit", minute: "2-digit",
    });
    let projectFilter = "";
    let activeSearch = "";
    let scrollTop = 0;
    let boardQuery = "";
    let initialized = false;

    function remember() {
      if (!initialized || !storage || !window.PortalIdentity?.username?.() || state.loadingArticles) return;
      if (state.articleMode === "board") {
        boardQuery = input.value;
        scrollTop = board.scrollTop;
      }
      storage.write({
        mode: state.articleMode, item: state.selectedId || state.lastSelectedId,
        project: projectFilter, order: order.value, query: boardQuery, scrollTop,
        semantic: state.semanticSearch?.activeId() || "",
      });
    }

    function restore() {
      const params = queryState();
      if (!board || embedded) return;
      const saved = storage && window.PortalIdentity?.username?.() ? storage.read() : {};
      const explicit = params.has("semantic") || params.has("q") || params.has("project");
      const direct = params.has("item") || params.has("view");
      if (!explicit && !direct && saved.item) state.lastSelectedId = saved.item;
      projectFilter = params.get("project") ?? (explicit ? "" : saved.project || "");
      order.value = saved.order === "project" ? "project" : "recent";
      boardQuery = params.get("q") ?? (explicit ? "" : saved.query || "");
      scrollTop = explicit ? 0 : Math.max(0, Number(saved.scrollTop) || 0);
      activeSearch = params.get("semantic") || (!explicit && !direct && saved.semantic) || "";
      if (activeSearch && !params.has("semantic")) detailHistory.replace({ semantic: activeSearch });
      const workspace = params.get("item") || (!explicit && !direct
        && saved.mode !== "board" && state.lastSelectedId);
      initialized = true;
      show(workspace ? "workspace" : "board");
    }

    function show(mode) {
      if (!board || embedded) return;
      const library = mode === "board";
      $("articleMenuSearch").value = "";
      const changing = mode !== state.articleMode;
      if (changing && state.articleMode === "board") remember();
      if (changing && state.articleMode === "workspace") readingPosition.persist();
      state.articleMode = mode;
      document.body.dataset.articleMode = mode;
      $("articleBoardMode").setAttribute("aria-pressed", String(library));
      $("articleWorkspaceMode").setAttribute("aria-pressed", String(!library));
      $("articleWorkbench").hidden = library;
      board.hidden = !library;
      if (changing) {
        input.value = library ? boardQuery : "";
        setProjectMenu(false);
        setArticleResourceSearchOpen(false);
      }
      if (library) {
        render();
        window.PortalSite.setTitle(() => t("文稿库"));
      } else if (changing) {
        window.dispatchEvent(new Event("resize"));
      }
    }

    function recentFirst(articles, positions) {
      const time = id => positions[id]?.openedAt || positions[id]?.updatedAt || 0;
      return [...articles].sort((a, b) => time(b.id) - time(a.id));
    }

    function card(article, record) {
      const id = article.id;
      const opened = record?.openedAt || record?.updatedAt;
      const page = record?.pdf?.page;
      const current = id === (state.selectedId || state.lastSelectedId);
      const match = state.semanticSearch?.activeId() && state.semanticSearch.resultFor(id);
      const progress = page ? window.PortalI18n.text`读到第 ${page} 页` : record?.activeFile || "";
      return `<article class="portalItemCard portalCollectionCard" data-resource-card="${esc(id)}">
        <div class="articleBoardProject">
          <span>${esc(articleProjects(article).join(" · ") || t("No Project"))}</span>
          <span data-resource-favorite="${esc(id)}"></span>
        </div>
        <h3 class="portalItemTitle"><button type="button" class="articleBoardOpen" data-article-select="${esc(id)}"
          data-portal-resource-id="${esc(id)}" title="${esc(id)}">${esc(article.title || id)}</button></h3>
        ${match ? `<div class="portalCollectionSemanticMatch"><strong>${Number(match.score || 0)}%</strong> ${esc(match.reason || "")}</div>` : ""}
        <div class="articleBoardMeta">
          ${opened ? `<span>${esc(date.format(opened))}</span>` : ""}
          ${progress ? `<span>${esc(progress)}</span>` : ""}
          ${current ? `<span class="articleBoardResume">${esc(t("继续阅读"))} →</span>` : ""}
        </div>
      </article>`;
    }

    function render() {
      if (!board || state.articleMode !== "board") return;
      const positions = readingPosition.recent?.() || {};
      const active = state.semanticSearch?.activeId();
      const projects = new Set(state.articles.flatMap(articleProjects));
      if (projectFilter) projects.add(projectFilter);
      project.replaceChildren(new Option(t("全部项目"), ""),
        ...[...projects].sort((a, b) => a.localeCompare(b)).map(name => new Option(name, name)));
      project.value = projectFilter;
      const matches = active
        ? state.semanticSearch.filterAndSort(state.articles, article => article.id)
        : recentFirst(filteredArticles(input), positions);
      const articles = matches.filter(article => !projectFilter || articleProjects(article).includes(projectFilter));
      $("articleBoardHeading").textContent = active ? t("语义结果") : input.value.trim() ? t("搜索结果") : t("全部文稿");
      $("articleBoardCount").textContent = String(articles.length);
      $("articleWorkspaceMode").disabled = !state.selectedId && !state.articles.some(a => a.id === state.lastSelectedId);
      const grid = items => `<div class="portalProjectItems">${items.map(item => card(item, positions[item.id])).join("")}</div>`;
      const cards = $("articleBoardCards");
      if (!articles.length) {
        cards.innerHTML = `<p class="articleBoardEmpty">${esc(state.boardError || (state.loadingArticles
          ? t("正在加载 Article…") : t("没有匹配的 Article。")))}</p>`;
      } else if (order.value === "project" && !projectFilter) {
        const groups = new Map();
        for (const article of articles) {
          const names = articleProjects(article);
          for (const name of names.length ? names : [t("No Project")]) {
            if (!groups.has(name)) groups.set(name, []);
            groups.get(name).push(article);
          }
        }
        cards.innerHTML = `<div class="portalProjectCollection">${[...groups].sort(([a], [b]) => a.localeCompare(b))
          .map(([name, items]) => `<section class="portalProjectGroup"><header class="portalProjectHeader">
            <h3 class="portalProjectTitle">${esc(name)}</h3><span class="portalProjectCount">${items.length}</span>
          </header>${grid(items)}</section>`).join("")}</div>`;
      } else cards.innerHTML = grid(articles);
      if (articles.length) board.scrollTop = scrollTop;
    }

    function filterChanged() {
      scrollTop = 0;
      activeSearch = state.semanticSearch?.activeId() || "";
      detailHistory.replace({ q: "", project: "" });
      projectFilter = project.value;
      render();
      remember();
    }

    function openBoard({ history = true } = {}) {
      if (embedded || state.articleMode === "board") return;
      if (history) detailHistory.push({ item: "", view: "board", chat: "" });
      show("board");
      remember();
    }

    if (board && !embedded) {
      $("articleBoardMode").addEventListener("click", () => openBoard());
      $("articleWorkspaceMode").addEventListener("click", () => {
        const id = state.selectedId || state.lastSelectedId;
        if (state.articleMode === "board" && id) selectArticle(id).catch(error => showToast(error.message, "error"));
      });
      project.addEventListener("change", filterChanged);
      order.addEventListener("change", filterChanged);
      board.addEventListener("scroll", () => {
        if (!board.hidden) scrollTop = board.scrollTop;
      }, { passive: true });
      window.addEventListener("pagehide", remember);
      document.addEventListener("visibilitychange", () => { if (document.hidden) remember(); });
    }
    function semanticChanged(searchId) {
      if (activeSearch === searchId) render();
      else filterChanged();
    }
    return { render, restore, show, openBoard, recentFirst, filterChanged, semanticChanged, remember };
  }

  function createCatalog(dependencies) {
    const missing = DEPENDENCIES.filter(name => dependencies?.[name] === undefined);
    if (missing.length) throw new Error(`PortalArticleWorkspaceCatalog is missing: ${missing.join(", ")}`);
    const {
      $, activeDocument, articleProjects, articleRoot, articleStateHtml, cancelPdf, clearEditor,
      detailHistory, detailResourceGuest, documentIsDirty, esc, hasDirtyDocuments, loadArticleChat,
      loadArticleGit, loadBuild, loadFiles, loadSemanticIndex, loadSettings, openArticleFile, queryState,
      renderBuildSummary, renderCompileMenu, renderFileTree, renderPdf, renderSemanticNavigation,
      renderSettings, resetArticleGit, resetFileListing, scheduleArticleGitRefresh, scheduleArticleContentRefresh, selectedArticle,
      setArticleResourceSearchOpen, setOutputView, setProjectMenu, setTexlabStatus, showPdfError, showToast,
      state, updateSemanticUrl, updateUrl, readingPosition,
    } = dependencies;

    const board = createBoard({ $, state, esc, articleProjects, readingPosition, detailHistory, queryState,
      setProjectMenu, setArticleResourceSearchOpen, selectArticle, showToast, filteredArticles });

    async function loadArticleNavigationPreference() {
      state.lastSelectedId = "";
      try {
        const preferences = await window.PortalIdentity?.loadPreferences?.({ maxAgeMs: 0 });
        const serverValue = String(preferences?.resource_workspaces?.article?.last_item_id || "").trim();
        if (/^article_[0-9a-f]{12}$/.test(serverValue)) state.lastSelectedId = serverValue;
      } catch (_error) {}
      board.restore();
      return state.lastSelectedId;
    }

    function flushArticleNavigationPreference({ keepalive = false } = {}) {
      window.clearTimeout(state.preferenceSaveTimer);
      state.preferenceSaveTimer = 0;
      window.PortalIdentity.savePreferences({
        resource_workspaces: {
          article: { last_item_id: state.lastSelectedId },
        },
      }, {
        immediate: true,
        keepalive,
      }).catch(() => {});
    }

    function persistArticleSelection(articleId) {
      const id = /^article_[0-9a-f]{12}$/.test(String(articleId || ""))
        ? String(articleId)
        : "";
      state.lastSelectedId = id;
      window.clearTimeout(state.preferenceSaveTimer);
      state.preferenceSaveTimer = window.setTimeout(flushArticleNavigationPreference, 120);
    }

    function filteredArticles(input) {
      const needle = String(input?.value || "").trim().toLowerCase();
      if (!needle) return state.articles;
      return state.articles.filter(article => [
        article.title,
        article.id,
        article.canonical_root,
        ...articleProjects(article),
      ].join(" ").toLowerCase().includes(needle));
    }

    function articleResourceResultHtml(article, semanticResult = null) {
      const projects = articleProjects(article).join(" · ") || "No Project";
      return window.PortalI18n.html`<button class="articleResourceResult ${article.id === state.selectedId ? "active" : ""}" type="button" data-article-header-select="${esc(article.id)}" data-portal-resource-id="${esc(article.id)}" aria-label="${esc(`${article.title || article.id}，Article ID ${article.id}`)}">
      <span>
        <strong title="${esc(article.title || article.id)}">${esc(article.title || article.id)}</strong>
        <small>${esc(projects)}</small>
        ${semanticResult?.reason ? window.PortalI18n.html`<em>${esc(semanticResult.reason)}</em>` : ""}
      </span>
      <code title="${esc(`Article ID：${article.id}`)}">${semanticResult ? `${Number(semanticResult.score || 0)}% · ${esc(article.id.replace("article_", ""))}` : esc(article.id.replace("article_", ""))}</code>
    </button>`;
    }

    function renderArticleResourceSearch() {
      const host = $("articleResourceSearchResults");
      if (state.articleMode === "board") {
        host.replaceChildren();
        board.render();
        return;
      }
      const activeSemanticId = state.semanticSearch?.activeId() || "";
      if (activeSemanticId) {
        const articles = state.semanticSearch.filterAndSort(
          state.articles,
          article => article.id,
        );
        host.innerHTML = window.PortalI18n.html`
        <div class="articleResourceSearchHeading"><span>语义结果</span><span>${articles.length}</span></div>
        ${articles.length
            ? articles.map(article => articleResourceResultHtml(
                article,
                state.semanticSearch.resultFor(article.id),
              )).join("")
            : window.PortalI18n.t('<div class="articleResourceSearchEmpty">当前语义检索没有匹配的 Article。</div>')}`;
        return;
      }
      const articles = filteredArticles($("articleResourceQuery"));
      host.innerHTML = window.PortalI18n.html`
      <div class="articleResourceSearchHeading"><span>Article 项目</span><span>${articles.length}</span></div>
      ${articles.length
          ? articles.map(article => articleResourceResultHtml(article)).join("")
          : window.PortalI18n.t('<div class="articleResourceSearchEmpty">没有匹配的 Article。</div>')}`;
    }

    function initializeArticleSemanticSearch() {
      state.semanticSearch = window.PortalSemanticSearch?.create({
        input: $("articleResourceQuery"),
        button: $("articleSemanticButton"),
        panel: $("articleSemanticPanel"),
        identity: $("articleSemanticIdentity"),
        identityOptions: {
          titleId: "articleSemanticSearchTitle",
          idId: "articleSemanticSearchId",
        },
        projectionScope: "article",
        operations: window.PortalSemanticSearch.catalogOperations("article"),
        initialActiveId: String(queryState().get("semantic") || ""),
        onStart: () => {
          $("articleResourceQuery").value = "";
          updateSemanticUrl("");
          setArticleResourceSearchOpen(true);
        },
        onActiveChange: searchId => {
          if (searchId) $("articleResourceQuery").value = "";
          updateSemanticUrl(searchId || "");
          if (state.articleMode === "board") {
            setArticleResourceSearchOpen(false);
            board.semanticChanged(searchId);
          } else {
            renderArticleResourceSearch();
            if (searchId) setArticleResourceSearchOpen(true);
          }
        },
        onJobsChange: () => {
          if (state.resourceSearchOpen) renderArticleResourceSearch();
        },
        onError: (_error, message) => showToast(message, "error"),
      });
    }

    function articleSelectorHtml(article) {
      const projects = articleProjects(article);
      const projectLabel = projects.join(" · ") || window.PortalI18n.t("No Project");
      return window.PortalI18n.html`<button class="articleMenuItem ${article.id === state.selectedId ? "active" : ""}" type="button" data-article-select="${esc(article.id)}" data-portal-resource-id="${esc(article.id)}" aria-label="${esc(`${article.title || article.id}，Article ID ${article.id}`)}">
      <span><strong title="${esc(article.title || article.id)}">${esc(article.title || article.id)}</strong><small title="${esc(`Article ID：${article.id}`)}">${esc(article.id)}</small></span>
      <span class="articleMenuProjects" title="${esc(window.PortalI18n.text`所属项目：${projectLabel}`)}">${esc(projectLabel)}</span>
    </button>`;
    }

    function renderArticleSelectors() {
      const searching = Boolean($("articleMenuSearch").value.trim());
      const positions = readingPosition.recent?.() || {};
      const matches = board.recentFirst(filteredArticles($("articleMenuSearch")), positions);
      const menuArticles = searching ? matches : matches
        .filter(a => a.id === state.selectedId || positions[a.id] || !state.selectedId)
        .sort((a, b) => Number(b.id === state.selectedId) - Number(a.id === state.selectedId))
        .slice(0, 8);
      if ($("articleSwitchTitle")) $("articleSwitchTitle").textContent = window.PortalI18n.t(searching ? "搜索结果" : "最近文稿");
      $("articleMenuList").innerHTML = menuArticles.length
        ? menuArticles.map(articleSelectorHtml).join("")
        : articleStateHtml("没有匹配的 Article。", { density: "inline", icon: false });

      const libraryArticles = filteredArticles($("articleLibrarySearch"));
      $("articleLibraryMeta").textContent = `${libraryArticles.length} / ${state.articles.length} registered`;
      $("articleLibraryList").innerHTML = libraryArticles.length
        ? libraryArticles.map(article => window.PortalI18n.html`
        <button class="articleLibraryCard ${article.id === state.selectedId ? "active" : ""}" type="button" data-article-select="${esc(article.id)}" data-portal-resource-id="${esc(article.id)}" aria-label="${esc(`${article.title || article.id}，Article ID ${article.id}`)}">
          <strong title="${esc(article.title || article.id)}">${esc(article.title || article.id)}</strong>
          <span>${esc(articleProjects(article).join(" · ") || window.PortalI18n.t("No Project"))}</span>
          <code title="${esc(article.canonical_root || "")}">${esc(article.id)}</code>
        </button>`).join("")
        : articleStateHtml("没有匹配的 Article。");
      $("articleUnregisterCurrent").disabled = !state.selectedId;
      if (state.resourceSearchOpen || state.articleMode === "board") renderArticleResourceSearch();
    }

    function renderProjectIdentity({ loading = false, error = "" } = {}) {
      const article = selectedArticle();
      $("articleCurrentFavorite").dataset.resourceFavorite = article?.id || "";
      window.PortalResourceHeader?.mount?.("articleProjectIdentity", {
        title: article?.title || error || (loading
          ? window.PortalI18n.t("正在加载 Article…")
          : window.PortalI18n.t("Select an Article project")),
        type: article ? "article" : "",
        resource_id: article?.id || "",
        copy_label: "article_id",
      }, {
        compact: true,
        headingTag: "strong",
        titleId: "articleProjectTitle",
        idId: "articleProjectId",
      });
      const projectButton = $("articleProjectButton");
      projectButton.setAttribute("aria-busy", String(loading));
      projectButton.setAttribute("aria-label", article
        ? window.PortalI18n.text`切换 Article。当前：${article.title || article.id}，Article ID ${article.id}`
        : window.PortalI18n.t("选择 Article"));
      projectButton.title = article
        ? `${article.title || article.id} · ${article.id}`
        : error || window.PortalI18n.t("选择 Article");
      const pdfIdentity = $("articlePdfIdentity");
      pdfIdentity.textContent = article?.id || window.PortalI18n.t("未选择 Article");
      pdfIdentity.title = article ? window.PortalI18n.text`当前 Article Resource ID：${article.id}` : window.PortalI18n.t("当前未选择 Article");
      $("articleCompile").disabled = !article || state.compilingArticles.has(state.selectedId);
      $("articleSaveFile").disabled = !state.openFile || !documentIsDirty(activeDocument());
      window.PortalSite.setTitle(() => state.articleMode === "board" ? window.PortalI18n.t("文稿库") : article
        ? `${article.title} — ${window.PortalI18n.t("Article")}`
        : window.PortalI18n.t("Article Workspace"));
      renderArticleSelectors();
      renderCompileMenu();
    }

    function clearSelectedArticle() {
      cancelPdf();
      window.clearTimeout(state.texlabTimer);
      state.texlabTimer = 0;
      state.texlabVersion += 1;
      state.texlabDiagnostics = [];
      setTexlabStatus(window.monaco ? "starting" : "warning");
      window.clearTimeout(state.semanticTimer);
      state.semanticTimer = 0;
      state.semanticIndex = null;
      state.activeDiagnostic = null;
      state.chatLoadRequest = null;

      state.chatPanel?.closeSurface?.();
      state.chatPanel?.showEmpty?.({
        emptyText: window.PortalI18n.t("Select an Article project to start a Chat Workspace."),
        placeholder: window.PortalI18n.t("Select an Article project to start a Chat Workspace."),
      });
      window.clearTimeout(state.autoCompileTimer);
      state.autoCompileTimer = 0;
      state.queuedCompile = null;
      resetFileListing();
      state.files = [];
      state.filesByPath.clear();
      state.linkedFiles = new Map();
      state.linkedFileProbes = new Set();
      state.settings = null;
      state.build = null;
      state.selectedDirectory = "";
      clearEditor();
      renderFileTree();
      renderSettings();
      renderBuildSummary();
      renderSemanticNavigation();

      setOutputView("pdf");
    }

    async function selectArticle(articleId, { initial = false, updateHistory = true } = {}) {
      const id = String(articleId || "");
      if (id && id === state.selectedId && (!initial || state.articleMode === "board")) {
        if (state.articleMode === "board") {
          if (updateHistory) detailHistory.open(id, { view: "" });
          board.show("workspace");
          renderProjectIdentity();
          board.remember();
        }
        setProjectMenu(false);
        return true;
      }
      if (hasDirtyDocuments() && !await window.PortalUI.confirm({
        title: window.PortalI18n.t("切换 Article？"),
        message: window.PortalI18n.t("当前打开的文件中有未保存修改。切换 Article 会放弃这些修改。"),
        confirmLabel: window.PortalI18n.t("切换并放弃修改"),
        tone: "danger",
      })) return false;
      if (updateHistory) {
        if (initial) updateUrl(id);
        else detailHistory.open(id, { view: "" });
      }
      readingPosition.persist();
      board.show(id ? "workspace" : "board");
      state.selectedId = id;
      dependencies.selectComments();
      dependencies.selectArticleChat();
      scheduleArticleContentRefresh(5000);
      state.buildPreflight = null;
      state.stopRequested = false;
      state.queuedCompile = null;
      window.clearTimeout(state.autoCompileTimer);
      $("articleCompile").textContent = state.compilingArticles.has(id) ? window.PortalI18n.t("编译中…") : window.PortalI18n.t("重新编译");
      state.buildLoading = Boolean(id);
      resetArticleGit();
      persistArticleSelection(id);
      board.remember();
      setProjectMenu(false);
      clearSelectedArticle();
      if (state.visibleTools?.has("chat")) loadArticleChat().catch(error => showToast(error.message || error, "warning"));
      readingPosition.prepare(id);
      renderProjectIdentity();
      if (!id) return true;
      try {
        // Only files/settings determine which document can be opened.
        loadBuild().catch(error => {
          if (id === state.selectedId) showToast(window.PortalI18n.text`构建状态：${error.message || error}`, "warning");
        }).finally(() => {
          if (id !== state.selectedId) return;
          state.buildLoading = false;
          if (state.outputView === "pdf") return renderPdf().catch(showPdfError);
        });
        loadSemanticIndex();
        loadArticleGit({ includeHistory: state.visibleTools?.has("git") === true, silent: true })
          .then(() => { if (id === state.selectedId) scheduleArticleGitRefresh(); })
          .catch(error => { if (id === state.selectedId) showToast(window.PortalI18n.text`Git 状态：${error.message || error}`, "warning"); });
        await Promise.all([loadFiles(), loadSettings()]);
        if (id !== state.selectedId) return false;
        const primary = state.settings?.primary_file || articleRoot()?.primary_file || selectedArticle()?.primary_file;
        await readingPosition.restoreDocuments(id, primary);
        if (id !== state.selectedId) return false;
        scheduleArticleContentRefresh(5000);

        detailResourceGuest.setResource({ resourceId: id });
        detailResourceGuest.ready();
      } catch (error) {
        detailResourceGuest.failed({ resourceId: id, error: error.message || String(error) });
        showToast(error.message || error, "error");
      }
      return true;
    }

    async function loadArticles({ preserve = true, reloadSelected = true } = {}) {
      const requested = String(queryState().get("item") || "");
      let loadError = "";
      state.loadingArticles = true;
      state.boardError = "";
      renderProjectIdentity({ loading: true });
      try {
        const payload = await window.PortalInstructionClient.execute("ListArticles", {});
        state.articles = Array.isArray(payload.articles) ? payload.articles : [];
        if (requested && !state.articles.some(article => article.id === requested)) {
          try {
            const { target: resolution, resource } = await window.PortalInstructionClient.execute("ResolveResource", { address: requested });
            if (resolution?.resource_type !== "article" || resolution.root_id !== requested
                || resolution.target_kind !== "article" || resolution.exists !== true
                || resource?.resource_id !== requested) {
              throw new Error(window.PortalI18n.t("这个地址不是可打开的 Article。"));
            }
            state.articles.push({ ...resource, id: requested });
          } catch (error) {
            detailResourceGuest.failed({ resourceId: requested, error: error.message || String(error) });
            throw error;
          }
        }
        if (!requested && state.articleMode === "board") return;
        const next = requested
          || (preserve && state.articles.some(article => article.id === state.selectedId)
            ? state.selectedId
            : state.articles.some(article => article.id === state.lastSelectedId)
              ? state.lastSelectedId
            : "");
        if (reloadSelected) await selectArticle(next, { initial: true });
      } catch (error) {
        loadError = requested ? window.PortalI18n.t("无法打开 Article") : window.PortalI18n.t("Article 列表加载失败");
        if (!selectedArticle()) $("articleEditorState").textContent = `${loadError}：${error.message || error}`;
        throw error;
      } finally {
        state.loadingArticles = false;
        state.boardError = loadError;
        renderProjectIdentity({ error: loadError });
      }
    }

    return Object.freeze({
      board, flushArticleNavigationPreference, initializeArticleSemanticSearch, loadArticleNavigationPreference,
      loadArticles, persistArticleSelection, renderArticleResourceSearch, renderArticleSelectors,
      selectArticle,
    });
  }

  window.PortalArticleWorkspaceCatalog = Object.freeze({ createCatalog, dependencies: DEPENDENCIES });
})();
