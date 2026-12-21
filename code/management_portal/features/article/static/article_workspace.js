(function () {
  "use strict";

  // The Article workspace's parts live in module scripts that
  // article_workspace.html loads before this one; articleModule(name) returns
  // what a script registers:
  //   article_workspace_monaco.js  the Monaco editor: languages, themes,
  //     options, models, the value, caret and selection of the open document
  //   article_workspace_texlab.js  the TexLab language server: completion,
  //     hover and definition providers, syncing the open document, its status
  //   article_workspace_popovers.js  the Project menu, the header's Article
  //     search and the compile settings popovers
  //   article_workspace_catalog.js  the registered Articles: loading, the
  //     selectors and search, the Project identity, selecting an Article
  //   article_workspace_registration.js  registering an Article directory and
  //     unregistering the current Article
  //   article_workspace_layout.js  the Workbench panels, splitters, the side
  //     view and the kept layout
  //   article_workspace_git.js  the Git side view: status, history, staging,
  //     commit, initializing, its refresh, and the diff viewer
  //   article_workspace_file_tree.js  the file tree, files linked from LaTeX,
  //     new files and folders, uploads
  //   article_workspace_documents.js  open documents: tabs, activation, code
  //     and visual modes, linked files and previews, going to a line, saving
  //   article_workspace_outline.js  the outline and semantic navigation
  //   article_workspace_search.js  searching the project's files
  //   article_workspace_syntax.js  LaTeX highlighting and checks, editor
  //     markers and the syntax status, cursor and dirty state
  //   article_workspace_build.js  build settings, preflight, compiling and
  //     stopping, the build summary and log, build diagnostics
  //   article_workspace_preferences.js  editor preferences and word wrap
  //   article_workspace_pdf.js  the PDF output: rendering, zoom and gestures,
  //     SyncTeX between the source and the PDF
  //   article_workspace_chat.js  the Article's Chat and the context sent to it
  //   article_workspace_events.js  the page's event wiring, created last
  // This script holds the page's state, dialogs and the requests every part
  // shares, creates the parts in that order and starts the page; a part that
  // calls a function of a part created after it gets an arrow forwarding the
  // call.
  function articleModule(name) {
    const module = window[name];
    if (!module) throw new Error(`${name} is not loaded.`);
    return module;
  }

  const $ = id => document.getElementById(id);
  const esc = value => window.PortalUIPrimitives.escapeHtml(value);
  const articleStateHtml = (message, options = {}) => window.PortalUIPrimitives.asyncStateHtml({
    state: options.state || "empty",
    title: options.title || "",
    message,
    density: options.density || "compact",
    icon: options.icon,
  });
  const queryState = () => new URLSearchParams(window.location.search);
  const articleRegisterDialog = window.PortalUI.createDialogController({
    modal: $("articleRegisterModal"),
    openClass: "portalDialogOpen",
    bodyClass: null,
    backdropClose: true,
    escapeClose: true,
    onOpen: () => { $("articleRegisterModal").hidden = false; },
    onClose: () => { $("articleRegisterModal").hidden = true; },
  });
  const articleEntryDialog = window.PortalUI.createDialogController({
    modal: $("articleEntryModal"),
    openClass: "portalDialogOpen",
    bodyClass: null,
    backdropClose: true,
    escapeClose: true,
    onOpen: () => { $("articleEntryModal").hidden = false; },
    onClose: () => { $("articleEntryModal").hidden = true; },
  });
  const embedded = queryState().get("embedded") === "1";
  const EDITOR_PREFERENCE_KEY = "portal.articleWorkspace.editorPreferences";
  const ARTICLE_GIT_REFRESH_MS = 5000;
  const articleLayoutStore = window.PortalWorkbench.layout.createStore({
    storageKey: "portal.articleWorkspace.layout",
  });
  const WORD_WRAP_STORAGE_KEY = "portal.articleWorkspace.wordWrap";
  const EDITOR_PREFERENCE_DEFAULTS = Object.freeze({
    autoCloseBrackets: true,
    solidCursor: false,
    fontSize: 12,
    tabSize: 2,
  });
  const state = {
    articles: [],
    selectedId: "",
    sideView: "files",
    gitStatus: null,
    gitHistory: [],
    editorNavigation: null,
    activeGitDiffKey: "",
    gitDiffEditor: null,
    gitDiffSideBySide: true,
    files: [],
    filesByPath: new Map(),
    fileListingComplete: false,
    linkedFiles: new Map(),
    linkedFileProbes: new Set(),
    collapsedDirectories: new Set(),
    selectedDirectory: "",
    openFile: "",
    openTabs: [],
    documents: new Map(),
    renderFrame: 0,
    outlineTimer: 0,
    semanticTimer: 0,
    semanticIndex: null,
    semanticView: "outline",
    settings: null,
    build: null,
    buildLoading: false,
    logFilter: "all",
    outputView: "pdf",
    chatController: null,
    chatPanel: null,
    chatLoadRequest: null,
    activeDiagnostic: null,
    entryKind: "file",
    autoCompileTimer: 0,
    queuedCompile: null,
    compilingArticles: new Set(),
    stopRequested: false,
    wordWrap: true,
    settingsSection: "editor",
    editorPreferences: { ...EDITOR_PREFERENCE_DEFAULTS },
    syntaxDiagnostics: [],
    texlabDiagnostics: [],
    texlabTimer: 0,
    texlabVersion: 0,
    texlabStatus: "starting",
    collapsedSearchFiles: new Set(),
    semanticSearch: null,
    resourceSearchOpen: false,
    lastSelectedId: "",
    preferenceSaveTimer: 0,
  };
  const detailHistory = window.PortalResourceDetail.createDetailHistory({
    owner: "resource-workspace:article",
    parameter: "item",
  });
  const detailResourceGuest = window.PortalResourceDetail.createGuest({
    resourceId: () => state.selectedId || queryState().get("item"),
    resourceType: "article",
    detailKind: "article",
    guardClose: () => {
      captureActiveDocument();
      if (!hasDirtyDocuments()) return true;
      return window.PortalUI.confirmAction("close", "当前 Article", {
        consequence: "关闭会放弃所有尚未保存的文件修改。",
      });
    },
  });


  const readInstruction = window.PortalInstructionClient.execute;
  function writeInstruction(name, args, options = {}) {
    return window.PortalInstructionClient.execute(name, args, {
      ...options, idempotencyKey: options.idempotencyKey ?? window.PortalUIPrimitives.randomUUID(),
    });
  }

  async function request(url, options = {}) {
    return window.PortalAPI.request(url, options);
  }

  function articleRawUrl(path) {
    return `/api/articles/${encodeURIComponent(state.selectedId)}/raw?path=${encodeURIComponent(path)}`;
  }

  function articleRelativePath(basePath, relativePath) {
    const base = String(basePath || "").split("/");
    base.pop();
    for (const part of String(relativePath || "").split("/")) {
      if (!part || part === ".") continue;
      if (part === "..") base.pop();
      else base.push(part);
    }
    return base.join("/");
  }

  window.MD.registerImagePathResolver("article-workspace", function (rawPath, options = {}) {
    const path = String(rawPath || "").trim();
    if (!options.articleMarkdown || !path) return "";
    if (/^(?:data:image\/|blob:|https?:\/\/|\/)/i.test(path)) return "";
    return articleRawUrl(articleRelativePath(options.basePath, path));
  });

  function selectedArticle() {
    return state.articles.find(article => article.id === state.selectedId) || null;
  }

  function articleRoot(article = selectedArticle()) {
    return (article?.roots || []).find(root => root.path === article.canonical_root)
      || (article?.roots || [])[0]
      || {};
  }

  function articleCanonicalRootPath() {
    return String(articleRoot()?.path || selectedArticle()?.canonical_root || "")
      .replaceAll("\\", "/")
      .replace(/\/+$/, "");
  }

  function articleAbsolutePath(path) {
    const target = String(path || "").replaceAll("\\", "/");
    if (!target || target.startsWith("/") || target.startsWith("~/")) return target;
    const root = articleCanonicalRootPath();
    return root ? `${root}/${target.replace(/^\/+/, "")}` : target;
  }

  function articleInternalPath(path) {
    const target = String(path || "").replaceAll("\\", "/");
    const root = articleCanonicalRootPath();
    if (!root || !target.startsWith(`${root}/`)) return "";
    const relative = target.slice(root.length + 1);
    const entry = state.filesByPath.get(relative);
    return entry ? (entry.type !== "directory" ? relative : "") : (state.fileListingComplete ? "" : relative);
  }

  function articleProjects(article) {
    return Array.isArray(article?.project_ids) ? article.project_ids.filter(Boolean) : [];
  }

  function updateUrl(id) {
    detailHistory.replace({ item: id });
  }

  function updateSemanticUrl(searchId) {
    detailHistory.replace({ semantic: searchId });
  }

  function formatDate(value) {
    if (!value) return "";
    return window.PortalUI.formatDateTime(value, { style: "status" });
  }

  function showToast(message, kind = "") {
    return window.PortalUI.toast(message, kind || "success");
  }

  const editorView = () => currentArticleWorkbench()?.getPanel("editor");
  const outputView = () => currentArticleWorkbench()?.getPanel("output");
  const { activeEditorModel, articleModelUri, documentForModel, editorPosition, editorSelectionContext, editorValue, initializeMonacoEditor, isMarkdownPath, languageForPath, monacoApi } = Object.fromEntries(
    ["activeEditorModel","articleModelUri","documentForModel","editorPosition","editorSelectionContext","editorValue","initializeMonacoEditor","isMarkdownPath","languageForPath","monacoApi"].map(name => [name, (...args) => editorView()?.[name](...args)]));
  const editorOptions = {
    activateDocument: (...args) => activateDocument(...args),
    activeDocument: (...args) => activeDocument(...args),
    captureActiveDocument: (...args) => captureActiveDocument(...args),
    registerTexlabProviders: (...args) => registerTexlabProviders(...args),
    onSelectionCommitted: () => bringSelectionToChat().catch(error => showToast(error.message || error, "error")),
    renderEditorLayers: (...args) => renderEditorLayers(...args),
    saveOpenFile: (...args) => saveOpenFile(...args),
    scheduleAutoCompile: (...args) => scheduleAutoCompile(...args),
    scheduleAutoSave: (...args) => scheduleAutoSave(...args),
    scheduleSemanticReload: (...args) => scheduleSemanticReload(...args),
    scheduleTexlabSync: (...args) => scheduleTexlabSync(...args),
    getSession: () => ({ articleId: state.selectedId, path: state.openFile, documents: state.documents,
      preferences: state.editorPreferences, wordWrap: state.wordWrap }),
    destroyDocuments: () => clearEditor(),
    handleEditorPairing: (...args) => handleEditorPairing(...args),
    syncEditorScroll: (...args) => syncEditorScroll(...args),
    setEditorMode: (...args) => setEditorMode(...args),
    toggleWordWrap: () => toggleWordWrap(),
    syncSourceToPdf: () => syncSourceToPdf(),
    bringCurrentFileToChat: () => bringCurrentFileToChat(), showToast,
    updateCursorStatus: (...args) => updateCursorStatus(...args),
    updateDirtyState: (...args) => updateDirtyState(...args),
  };

  const {
    registerTexlabProviders, scheduleTexlabSync, setTexlabStatus,
  } = articleModule("PortalArticleWorkspaceTexlab").createTexlab({
    editorView,
    $, activeDocument: (...args) => activeDocument(...args), activeEditorModel, documentForModel,
    openArticleFile: (...args) => openArticleFile(...args), request, state,
    updateAllEditorMarkers: (...args) => updateAllEditorMarkers(...args),
  });

  const {
    initializeArticlePopovers, setArticleResourceSearchOpen, setCompileMenu, setProjectMenu,
    currentArticleProjectPopover, currentArticleCompilePopover,
  } = articleModule("PortalArticleWorkspacePopovers").createPopovers({
    $, renderArticleResourceSearch: (...args) => renderArticleResourceSearch(...args),
    renderArticleSelectors: (...args) => renderArticleSelectors(...args),
    renderCompileMenu: (...args) => renderCompileMenu(...args), state,
  });

  const {
    articleGitRefresh, activateArticleGitDiff, hideArticleGitDiff, closeArticleGitDiff, commitArticleGit, handleArticleGitAction, initializeArticleGit, loadArticleGit,
    openArticleGitCommit, openArticleGitDiff, pullArticleGit, renderArticleGitDiffFile, resetArticleGit,
    scheduleArticleGitRefresh, toggleArticleGitDiffLayout, unregisteringArticles, updateArticleGitStage,
  } = articleModule("PortalArticleWorkspaceGit").createGit({
    $, ARTICLE_GIT_REFRESH_MS, esc, languageForPath, monacoApi,
    activateDocument: (...args) => activateDocument(...args), saveOpenFile: (...args) => saveOpenFile(...args),
    renderDocumentTabs: (...args) => renderDocumentTabs(...args), request, showToast, state,
    captureActiveDocument: (...args) => captureActiveDocument(...args),
    openArticleFile: (...args) => openArticleFile(...args),
    hasDirtyDocuments: (...args) => hasDirtyDocuments(...args),
    refreshAfterPull: async articleId => {
      if (state.selectedId !== articleId) return;
      articleContentRefresh.start();
      await articleContentRefresh.refresh({ force: true });
      if (state.selectedId !== articleId) return;
      detailResourceGuest.changed({ resourceId: articleId });
    },
  });

  let comments;
  const readingPosition = articleModule("PortalArticleWorkspacePosition").createPosition({
    outputView, state, captureActiveDocument: (...args) => captureActiveDocument(...args),
    captureArticlePdfPosition: (...args) => captureArticlePdfPosition(...args),
    openArticleFile: (...args) => openArticleFile(...args),
    activateDocument: (...args) => activateDocument(...args),
  });

  const {
    board, flushArticleNavigationPreference, initializeArticleSemanticSearch, loadArticleNavigationPreference,
    loadArticles, persistArticleSelection, renderArticleResourceSearch, renderArticleSelectors, selectArticle,
  } = articleModule("PortalArticleWorkspaceCatalog").createCatalog({
    $, activeDocument: (...args) => activeDocument(...args), articleProjects, articleRoot, articleStateHtml,
    cancelPdf: (...args) => cancelPdf(...args), clearEditor: (...args) => clearEditor(...args), detailHistory,
    detailResourceGuest, documentIsDirty: (...args) => documentIsDirty(...args), esc,
    hasDirtyDocuments: (...args) => hasDirtyDocuments(...args),
    loadArticleChat: (...args) => loadArticleChat(...args), loadArticleGit,
    loadBuild: (...args) => loadBuild(...args), loadFiles: (...args) => loadFiles(...args),
    loadSemanticIndex: (...args) => loadSemanticIndex(...args),
    loadSettings: (...args) => loadSettings(...args), openArticleFile: (...args) => openArticleFile(...args),
    queryState, renderBuildSummary: (...args) => renderBuildSummary(...args),
    renderCompileMenu: (...args) => renderCompileMenu(...args),
    renderFileTree: (...args) => renderFileTree(...args), renderPdf: (...args) => renderPdf(...args),
    renderSemanticNavigation: (...args) => renderSemanticNavigation(...args),
    renderSettings: (...args) => renderSettings(...args), resetArticleGit, resetFileListing: (...args) => resetFileListing(...args),
    scheduleArticleGitRefresh,
    scheduleArticleContentRefresh: (...args) => scheduleArticleContentRefresh(...args),
    selectedArticle, setArticleResourceSearchOpen, setOutputView: (...args) => setOutputView(...args),
    setProjectMenu, setTexlabStatus, showPdfError: (...args) => showPdfError(...args), showToast, state,
    updateSemanticUrl, updateUrl, readingPosition, selectArticleChat: () => selectArticleChat(), selectComments: (...args) => comments.selectArticle(...args),
  });

  const {
    inspectRegistration, openRegisterModal, registerArticle, unregisterCurrentArticle,
  } = articleModule("PortalArticleWorkspaceRegistration").createRegistration({
    $, articleGitRefresh, articleRegisterDialog, detailResourceGuest, esc, loadArticles, selectArticle,
    persistArticleSelection, request, scheduleArticleGitRefresh, selectedArticle, setProjectMenu, showToast,
    state, unregisteringArticles, updateUrl,
  });

  const {
    bindSplitters, initArticleWorkbench, restoreLayout, setToolVisible, setSideView,
    canToggleArticleSidebar, toggleArticleSidebar,
    currentArticleWorkbench,
  } = articleModule("PortalArticleWorkspaceLayout").createLayout({
    $, applyEditorPreferences: (...args) => applyEditorPreferences(...args),
    applyWordWrap: (...args) => applyWordWrap(...args), articleLayoutStore, EDITOR_PREFERENCE_KEY,
    destroyArticleChat: () => destroyArticleChat(),
    loadArticleChat: (...args) => loadArticleChat(...args), loadArticleGit,
    normalizedEditorPreferences: (...args) => normalizedEditorPreferences(...args),
    panelOptions: () => ({ editor: editorOptions, output: outputOptions }),
    setSettingsSection: (...args) => setSettingsSection(...args), showToast, state, WORD_WRAP_STORAGE_KEY,
  });

  const {
    createEntry, loadFiles, openArticleLinkedReference, openEntryModal, registerArticleLinkedFiles,
    renderFileTree, resetFileListing, uploadFile,
  } = articleModule("PortalArticleWorkspaceFileTree").createFileTree({
    $, activeDocument: (...args) => activeDocument(...args), articleAbsolutePath, articleEntryDialog,
    articleInternalPath, articleStateHtml, loadSemanticIndex: (...args) => loadSemanticIndex(...args),
    openArticleFile: (...args) => openArticleFile(...args),
    openArticleLinkedFile: (...args) => openArticleLinkedFile(...args),
    openArticleResourcePreview: (...args) => openArticleResourcePreview(...args),
    renderSettings: (...args) => renderSettings(...args), request, showToast, state,
  });

  const {
    activateDocument, activeDocument, captureActiveDocument, clearEditor, documentIsDirty, goToLine,
    hasDirtyDocuments, openArticleFile, openArticleLinkedFile, openArticleResourcePreview, renderDocumentTabs,
    refreshArticleDocuments, saveAllDirtyDocuments, saveOpenFile, scheduleAutoSave, setEditorMode,
  } = articleModule("PortalArticleWorkspaceDocuments").createDocuments({
    editorView,
    $, articleAbsolutePath, articleModelUri, activateArticleGitDiff, hideArticleGitDiff, closeArticleGitDiff, detailResourceGuest, editorValue,
    compileArticle: (...args) => compileArticle(...args),
    isMarkdownPath, languageForPath, loadSemanticIndex: (...args) => loadSemanticIndex(...args), monacoApi,
    openArticleLinkedReference, pdfUrl: (...args) => pdfUrl(...args), registerArticleLinkedFiles,
    renderEditorLayers: (...args) => renderEditorLayers(...args), renderFileTree,
    renderSemanticNavigation: (...args) => renderSemanticNavigation(...args), request,
    scheduleArticleGitRefresh, scheduleTexlabSync, scheduleReadingPosition: readingPosition.schedule, showToast, state,
    syncEditorScroll: (...args) => syncEditorScroll(...args),
    updateCursorStatus: (...args) => updateCursorStatus(...args),
    updateDirtyState: (...args) => updateDirtyState(...args),
  });

  const {
    loadSemanticIndex, renderSemanticNavigation, scheduleSemanticReload,
  } = articleModule("PortalArticleWorkspaceOutline").createOutline({
    $, articleStateHtml, esc, request, showToast, state,
    updateAllEditorMarkers: (...args) => updateAllEditorMarkers(...args),
  });

  const articleContentRefresh = window.PortalRefreshCoordinator.create({
    key: () => state.selectedId,
    ...window.PortalRefreshCoordinator.contentOptions("article_files", () => state.selectedId),
    shouldRefresh: () => !!state.selectedId && !unregisteringArticles.has(state.selectedId),
    fetch: async context => {
      const filesChanged = await loadFiles({ ...context, background: true });
      if (!context.isCurrent()) return;
      const documentsChanged = await refreshArticleDocuments(context.key, context);
      if (context.isCurrent() && (filesChanged || documentsChanged)) await loadSemanticIndex();
    },
  });
  function scheduleArticleContentRefresh(delay = 120) {
    if (!state.selectedId) return;
    articleContentRefresh.start();
    articleContentRefresh.invalidate({ delay });
  }

  const {
    searchProject,
  } = articleModule("PortalArticleWorkspaceSearch").createSearch({
    $, articleStateHtml, esc, state,
  });

  const {
    handleEditorPairing, normalizedDiagnosticPath, renderEditorLayers, syncEditorScroll,
    updateAllEditorMarkers, updateCursorStatus, updateDirtyState,
  } = articleModule("PortalArticleWorkspaceSyntax").createSyntax({
    editorView,
    $, activeDocument, articleRoot, captureActiveDocument,
    compileSettingValue: (...args) => compileSettingValue(...args), editorPosition, editorSelectionContext,
    esc, monacoApi, renderDocumentTabs, renderSemanticNavigation, selectedArticle, state,
  });

  const {
    askBuildDiagnostic, compileArticle, compileSettingValue, loadBuild, loadSettings, openBuildDiagnostic,
    renderBuildSummary, renderCompileMenu, renderLog, renderSettings, saveSettings, scheduleAutoCompile,
    setOutputView, stopCompilation, updateCompilePreference, updateEditorCodeCheck,
  } = articleModule("PortalArticleWorkspaceBuild").createBuild({
    $, addArticleChatReference: (...args) => addArticleChatReference(...args), articleStateHtml, esc,
    formatDate, hasDirtyDocuments, loadArticles, loadFiles, loadSemanticIndex, normalizedDiagnosticPath,
    openArticleFile, renderEditorLayers,
    renderEditorPreferenceControls: (...args) => renderEditorPreferenceControls(...args),
    renderPdf: (...args) => renderPdf(...args), readInstruction, writeInstruction, saveAllDirtyDocuments, setCompileMenu, setSideView,
    setPdfCompiling: (...args) => setPdfCompiling(...args),
    showPdfError: (...args) => showPdfError(...args), showToast, state, updateAllEditorMarkers,
    updateArticlePdfZoomControls: (...args) => updateArticlePdfZoomControls(...args),
  });

  const {
    applyEditorPreferences, applyWordWrap, normalizedEditorPreferences, renderEditorPreferenceControls,
    resetEditorPreferences, setSettingsSection, toggleWordWrap, updateEditorPreference,
  } = articleModule("PortalArticleWorkspacePreferences").createPreferences({
    editorView,
    $, activeEditorModel, captureActiveDocument, compileSettingValue, EDITOR_PREFERENCE_DEFAULTS,
    EDITOR_PREFERENCE_KEY, renderEditorLayers, showToast, state, syncEditorScroll, WORD_WRAP_STORAGE_KEY,
  });

  const {
    cancelPdf, captureArticlePdfPosition, pdfUrl, renderPdf, scheduleArticlePdfLayout, setArticlePdfZoom,
    setPdfCompiling, showPdfError, syncPdfToSource, syncSourceToPdf, updateArticlePdfZoomControls,
  } = Object.fromEntries(
    ["cancelPdf", "captureArticlePdfPosition", "pdfUrl", "renderPdf", "scheduleArticlePdfLayout", "setArticlePdfZoom",
    "setPdfCompiling", "showPdfError", "syncPdfToSource", "syncSourceToPdf", "updateArticlePdfZoomControls"]
      .map(name => [name, (...args) => outputView()?.[name](...args)]));
  const outputOptions = {
    editorPosition, esc, openArticleFile, request, setOutputView, showToast,
    getContext: () => ({ articleId: state.selectedId, path: state.openFile, build: state.build,
      buildLoading: state.buildLoading, preflight: state.buildPreflight, settings: state.settings,
      article: selectedArticle(), view: state.outputView }),
    scheduleReadingPosition: readingPosition.schedule,
    compileArticle, stopCompilation, setCompileMenu, currentArticleCompilePopover, updateCompilePreference,
    syncBusy: busy => { $("articleSyncToPdf").disabled = busy || !state.settings?.synctex_available || !pdfUrl() || !state.openFile.toLowerCase().endsWith(".tex"); },
  };

  const {
    addArticleChatReference, bringCurrentFileToChat, bringSelectionToChat, loadArticleChat, selectArticleChat, destroyArticleChat,
  } = articleModule("PortalArticleWorkspaceChat").createChat({
    outputView, $, activeDocument, articleProjects, articleRoot, documentIsDirty, editorPosition, editorSelectionContext, editorValue,
    languageForPath, selectedArticle, setSideView, showToast, state,
  });

  initArticleWorkbench();
  comments = articleModule("PortalArticleWorkspaceComments").createComments({
    editorView, state, readInstruction, writeInstruction, activeDocument: (...args) => activeDocument(...args), editorValue,
    openArticleFile: (...args) => openArticleFile(...args),
    saveAllDirtyDocuments: (...args) => saveAllDirtyDocuments(...args), showToast,
  });

  editorView().addDisposables(() => comments.destroy());

  articleModule("PortalArticleWorkspaceEvents").createEvents({
    articleContentRefresh, scheduleArticleContentRefresh, board,
    $, articleEntryDialog, articleGitRefresh, articleRegisterDialog, askBuildDiagnostic,
    captureActiveDocument, closeArticleGitDiff,
    commitArticleGit, createEntry, currentArticleProjectPopover,
    canToggleArticleSidebar, toggleArticleSidebar, detailHistory, flushArticleNavigationPreference, goToLine, hasDirtyDocuments, initializeArticleGit, initializeArticlePopovers, inspectRegistration, loadArticleGit,
    openArticleFile, openArticleGitCommit, openArticleGitDiff, openBuildDiagnostic, openEntryModal,
    openRegisterModal, handleArticleGitAction, pullArticleGit, queryState, registerArticle, renderArticleGitDiffFile, renderArticleResourceSearch,
    renderArticleSelectors, renderLog, renderSemanticNavigation, resetEditorPreferences,
    saveSettings, scheduleArticleGitRefresh, searchProject, selectArticle,
    persistReadingPosition: readingPosition.persist, setArticleResourceSearchOpen, setToolVisible,
    setProjectMenu, setSettingsSection, setSideView, showToast, state,
    toggleArticleGitDiffLayout,
    toggleWordWrap, unregisterCurrentArticle, updateArticleGitStage, updateEditorCodeCheck, updateEditorPreference, updateSemanticUrl,
    uploadFile,
  });

  restoreLayout({
    sideView: ["1", "true", "open"].includes(String(queryState().get("chat") || "").toLowerCase()) ? "chat" : undefined,
  });
  bindSplitters();
  window.PortalPreview.registerHost("article-workspace", request => {
    if (!state.selectedId || state.articleMode === "board") return false;
    return openArticleLinkedReference(request).then(() => true);
  }, { priority: 100 });
  if (embedded) document.body.dataset.articleEmbedded = "1";
  window.PortalResourceTabs?.render(document.querySelector("[data-resource-tabs]"));
  window.ArticleWorkspaceTest = {
    value: () => editorValue(),
    setValue: value => {
      if (editorView().isReady() && editorView().getEditor()) editorView().getEditor().setValue(String(value ?? ""));
      else {
        const editor = $("articleSourceEditor");
        editor.value = String(value ?? "");
        editor.dispatchEvent(new Event("input", { bubbles: true }));
      }
    },
    position: () => editorPosition(),
    setPosition: (line, column = 1) => goToLine(line, column),
    selection: () => editorSelectionContext(),
    setSelection: (startLine, startColumn, endLine = startLine, endColumn = startColumn) => {
      if (editorView().isReady() && editorView().getEditor()) {
        const selection = {
          startLineNumber: Number(startLine),
          startColumn: Number(startColumn),
          endLineNumber: Number(endLine),
          endColumn: Number(endColumn),
        };
        editorView().getEditor().setSelection(selection);
        editorView().getEditor().revealRangeInCenter(selection);
        editorView().getEditor().focus();
      }
    },
    openFile: (path, options = {}) => openArticleFile(path, options),
    activeFile: () => state.openFile,
    pdfZoom: () => outputView().getZoom(),
    markers: () => {
      const monaco = monacoApi();
      const model = activeEditorModel();
      return monaco && model
        ? monaco.editor.getModelMarkers({ resource: model.uri })
        : [];
    },
    editorOptions: () => editorView().getEditor()?.getRawOptions?.() || {},
    editorLayout: () => editorView().getEditor()?.getLayoutInfo?.() || null,
    editorLineTop: line => editorView().getEditor()?.getTopForLineNumber?.(Number(line)) || 0,
    gitDiff: () => {
      const tab = state.gitDiffTabs.get(state.activeGitDiffKey);
      const models = state.gitDiffEditor?.getModel();
      return {
        files: tab?.files.map(file => file.path) || [],
        activeFile: tab?.files[tab.index]?.path || "",
        original: models?.original.getValue() || "",
        modified: models?.modified.getValue() || "",
        sideBySide: state.gitDiffSideBySide,
      };
    },
    refreshGit: () => loadArticleGit({ includeHistory: state.visibleTools.has("git"), silent: true }),
  };
  const articleNavigationReady = loadArticleNavigationPreference();
  const articleListReady = articleNavigationReady.then(() => {
    initializeArticleSemanticSearch();
    state.semanticSearch?.load().catch(error => {
      showToast(window.PortalUI?.errorMessage?.(window.PortalI18n.t("加载 Article 语义检索"), error) || error, "error");
    });
    return loadArticles();
  });
  const articleEditorReady = Promise.all([
    initializeMonacoEditor(),
    articleNavigationReady,
  ]).then(() => {
    applyEditorPreferences();
    applyWordWrap();
    comments.bindEditor();
  });
  window.ArticleWorkspaceReady = Promise.all([articleListReady, articleEditorReady]).catch(error => {
    showToast(error.message || error, "error");
  });
}());
