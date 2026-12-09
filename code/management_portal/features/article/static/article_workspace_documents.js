(() => {
  "use strict";

  if (window.PortalArticleWorkspaceDocuments) return;

  // The open documents: their tabs and sessions, activating one in the
  // editor, code and visual modes, linked files and resource previews, going
  // to a line, and saving one or every changed document.
  const DEPENDENCIES = Object.freeze([
    "$", "articleAbsolutePath", "articleModelUri", "activateArticleGitDiff", "hideArticleGitDiff", "closeArticleGitDiff", "compileArticle", "detailResourceGuest",
    "editorView", "editorValue", "isMarkdownPath", "languageForPath", "loadSemanticIndex", "monacoApi",
    "openArticleLinkedReference", "pdfUrl", "registerArticleLinkedFiles", "renderEditorLayers",
    "renderFileTree", "renderSemanticNavigation", "request", "scheduleArticleGitRefresh",
    "scheduleTexlabSync", "scheduleReadingPosition", "showToast", "state", "syncEditorScroll", "updateCursorStatus", "updateDirtyState",
  ]);

  function createDocuments(dependencies) {
    const editorView = dependencies.editorView;
    const missing = DEPENDENCIES.filter(name => dependencies?.[name] === undefined);
    if (missing.length) throw new Error(`PortalArticleWorkspaceDocuments is missing: ${missing.join(", ")}`);
    const {
      $, articleAbsolutePath, articleModelUri, activateArticleGitDiff, hideArticleGitDiff, closeArticleGitDiff, compileArticle, detailResourceGuest, editorValue,
      isMarkdownPath, languageForPath, loadSemanticIndex, monacoApi, openArticleLinkedReference, pdfUrl,
      registerArticleLinkedFiles, renderEditorLayers, renderFileTree, renderSemanticNavigation, request,
      scheduleArticleGitRefresh, scheduleTexlabSync, scheduleReadingPosition, showToast, state, syncEditorScroll, updateCursorStatus,
      updateDirtyState,
    } = dependencies;

    let articleDocumentPreviewKey = "";
    const autoSaveTimers = new Map();
    const pendingSaves = new Map();


    function activeDocument() {
      return state.openFile ? state.documents.get(state.openFile) || null : null;
    }

    function documentIsDirty(documentState) {
      if (!documentState?.editable) return false;
      return Boolean(documentState.saving || documentState.source !== documentState.savedSource);
    }

    function hasDirtyDocuments() {
      return state.openTabs.some(path => documentIsDirty(state.documents.get(path)));
    }

    function captureActiveDocument() {
      const documentState = activeDocument();
      if (!documentState) return;
      if (!documentState.textDocument) return;
      const editor = $("articleSourceEditor");
      documentState.source = editorValue();
      if (editorView().isReady() && editorView().getEditor()) {
        documentState.viewState = editorView().getEditor().saveViewState();
        const selection = editorView().getEditor().getSelection();
        if (selection) {
          documentState.selection = {
            startLineNumber: selection.startLineNumber,
            startColumn: selection.startColumn,
            endLineNumber: selection.endLineNumber,
            endColumn: selection.endColumn,
          };
        }
        scheduleReadingPosition();
        return;
      }
      documentState.scrollTop = editor.scrollTop;
      documentState.scrollLeft = editor.scrollLeft;
      documentState.selectionStart = editor.selectionStart;
      documentState.selectionEnd = editor.selectionEnd;
      scheduleReadingPosition();
    }

    function renderDocumentTabs() {
      const host = $("articleDocumentTabs");
      const items = state.openTabs.map(path => {
        const documentState = state.documents.get(path);
        return {
          key: path,
          label: String(documentState?.name || path.split("/").at(-1) || path),
          title: String(documentState?.resourceAddress || path),
          active: !state.activeGitDiffKey && path === state.openFile,
          dirty: documentIsDirty(documentState),
        };
      });
      for (const [key, tab] of state.gitDiffTabs || []) {
        items.push({ key, label: tab.title, title: tab.title, active: key === state.activeGitDiffKey,
          dirty: documentIsDirty(state.documents.get(tab.workingPath)) });
      }
      window.PortalWorkspaceSurface.renderDocumentTabs({
        root: host,
        emptyText: window.PortalI18n.t("Open a file from File tree"),
        items,
        onSelect: path => {
          if (state.gitDiffTabs?.has(path)) activateArticleGitDiff(path);
          else activateDocument(path);
        },
        onClose: path => {
          if (state.gitDiffTabs?.has(path)) closeArticleGitDiff(path);
          else closeDocument(path);
        },
      });
      for (const key of state.gitDiffTabs?.keys() || []) {
        host.querySelector(`[data-portal-document-tab="${CSS.escape(key)}"]`)?.classList.add("articleGitDocumentTab");
      }
    }

    function disposeArticleDocumentPreview() {
      const root = $("articleDocumentPreview");
      window.PortalPreview.dispose(root);
      root.replaceChildren();
      articleDocumentPreviewKey = "";
    }

    function renderVisualDocument(documentState) {
      if (!documentState) return disposeArticleDocumentPreview();
      const key = JSON.stringify([documentState.path, documentState.previewDocument.version, documentState.source]);
      if (key === articleDocumentPreviewKey) return;
      const handle = window.PortalPreview.render({
        root: $("articleDocumentPreview"),
        document: { ...documentState.previewDocument, content: documentState.source },
        onPreviewRequest: openArticleLinkedReference,
        context: {
          renderMarkdown: (source, options) => window.MD.render(source, {
            ...options,
            articleMarkdown: !documentState.linked,
            basePath: documentState.resourceAddress || documentState.path,
          }),
          bindLinks: root => {
            if (documentState.resourceAddress) return;
            window.PortalFileLinks?.enhance?.(root, {
              basePath: articleAbsolutePath(documentState.path),
              source: "article-resource-detail",
              onOpen: openArticleLinkedReference,
              onDiscover: registerArticleLinkedFiles,
            });
          },
          onResourcePreview: openArticleResourcePreview,
        },
      });
      articleDocumentPreviewKey = key;
      handle.promise.catch(error => {
        if (articleDocumentPreviewKey === key) showToast(error.message || error, "error");
      });
    }

    function setEditorMode(mode) {
      const documentState = activeDocument();
      const previewDocument = documentState?.previewDocument;
      window.PortalPreview.configureDownloadLink($("articleDownloadFile"), {
        url: previewDocument?.capabilities.download ? previewDocument.downloadUrl : "",
        filename: previewDocument?.downloadName,
      });
      const textDocument = Boolean(documentState?.textDocument);
      const visualAvailable = Boolean(documentState);
      const visual = visualAvailable && (!textDocument || mode === "visual");
      if (documentState) documentState.viewMode = visual ? "visual" : "code";
      $("articleCodeMode").disabled = !textDocument;
      $("articleVisualMode").disabled = !visualAvailable;
      $("articleCodeMode").classList.toggle("active", Boolean(documentState) && !visual);
      $("articleVisualMode").classList.toggle("active", visual);
      $("articleCodeMode").setAttribute("aria-pressed", documentState && !visual ? "true" : "false");
      $("articleVisualMode").setAttribute("aria-pressed", visual ? "true" : "false");
      $("articleCodeEditor").classList.toggle("visualMode", visual);
      $("articleVisualEditor").hidden = !visual;
      if (visual) renderVisualDocument(documentState);
      else disposeArticleDocumentPreview();
      $("articleUndo").disabled = !documentState?.editable || visual;
      $("articleRedo").disabled = !documentState?.editable || visual;
      $("articleWordWrap").disabled = !textDocument || visual;
      if (!visual && editorView().isReady()) window.requestAnimationFrame(() => editorView().getEditor()?.layout?.());
    }

    function showEmptyEditor() {
      state.openFile = "";
      const editor = $("articleSourceEditor");
      editor.value = "";
      editor.disabled = true;
      editor.scrollTop = 0;
      editor.scrollLeft = 0;
      $("articleSyntaxLayer").textContent = "";
      $("articleLineNumbers").textContent = "";
      if (editorView().isReady() && editorView().getEditor()) {
        editorView().setChangeSuppressed(true);
        editorView().getEditor().setModel(null);
        editorView().getEditor().updateOptions({ readOnly: false });
        editorView().setChangeSuppressed(false);
      }
      state.syntaxDiagnostics = [];
      $("articleSyntaxStatus").hidden = true;
      renderSemanticNavigation();
      $("articleEncodingStatus").textContent = window.PortalI18n.t("UTF-8 · LaTeX");
      $("articleSyncToPdf").disabled = true;
      $("articleSendContext").disabled = true;
      setEditorMode("code");
      renderDocumentTabs();
      renderFileTree();
      updateDirtyState();
      updateCursorStatus();
    }

    function activateDocument(path, options = {}) {
      const documentState = state.documents.get(path);
      if (!documentState) return;
      hideArticleGitDiff();
      if (options.captureCurrent !== false) captureActiveDocument();
      state.openFile = path;
      const editor = $("articleSourceEditor");
      const textDocument = documentState.textDocument;
      const readOnly = !documentState.editable;
      editor.disabled = readOnly;
      editor.value = documentState.source;
      if (editorView().isReady() && editorView().getEditor()) {
        if (textDocument && !documentState.model) {
          documentState.model = monacoApi().editor.createModel(
            documentState.source,
            languageForPath(documentState.languagePath || path),
            articleModelUri(path),
          );
        }
        editorView().setChangeSuppressed(true);
        editorView().getEditor().setModel(textDocument ? documentState.model : null);
        editorView().getEditor().updateOptions({ readOnly });
        documentState.model?.updateOptions({
          tabSize: state.editorPreferences.tabSize,
          insertSpaces: true,
        });
        if (textDocument && documentState.viewState) editorView().getEditor().restoreViewState(documentState.viewState);
        else if (textDocument && documentState.selection) editorView().getEditor().setSelection(documentState.selection);
        else if (textDocument && documentState.selectionStart != null) {
          const start = documentState.model.getPositionAt(documentState.selectionStart);
          const end = documentState.model.getPositionAt(documentState.selectionEnd ?? documentState.selectionStart);
          editorView().getEditor().setSelection({ startLineNumber: start.lineNumber, startColumn: start.column,
            endLineNumber: end.lineNumber, endColumn: end.column });
          editorView().getEditor().setScrollPosition({ scrollTop: documentState.scrollTop || 0, scrollLeft: documentState.scrollLeft || 0 });
        }
        editorView().setChangeSuppressed(false);
        editorView().restoreViewFor(path);
        editor.value = documentState.source;
      } else if (textDocument) {
        const selectionStart = Math.max(0, Math.min(Number(documentState.selectionStart || 0), editor.value.length));
        const selectionEnd = Math.max(selectionStart, Math.min(Number(documentState.selectionEnd ?? selectionStart), editor.value.length));
        editor.setSelectionRange(selectionStart, selectionEnd);
        editor.scrollTop = Number(documentState.scrollTop || 0);
        editor.scrollLeft = state.wordWrap ? 0 : Number(documentState.scrollLeft || 0);
      }
      $("articleEncodingStatus").textContent = !textDocument
        ? window.PortalI18n.text`${documentState.kind.toUpperCase()} · 只读预览`
        : documentState.resourceAddress
          ? window.PortalI18n.text`Resource · ${documentState.kind === "markdown" ? "Markdown" : "Text"}`
          : window.PortalI18n.text`UTF-8 · ${path.toLowerCase().endsWith(".tex") ? "LaTeX" : (isMarkdownPath(path) ? "Markdown" : "Text")}`;
      $("articleSyncToPdf").disabled = !state.settings?.synctex_available || !path.toLowerCase().endsWith(".tex") || !pdfUrl();
      $("articleSendContext").disabled = false;
      renderDocumentTabs();
      renderFileTree();
      setEditorMode(documentState.viewMode);
      renderEditorLayers();
      renderSemanticNavigation();
      updateDirtyState();
      updateCursorStatus();
      if (options.line) goToLine(options.line, options.column || 1);
      else if (editorView().isReady()) window.requestAnimationFrame(() => editorView().getEditor()?.layout?.());
      else window.requestAnimationFrame(syncEditorScroll);
      scheduleTexlabSync(80);
      scheduleReadingPosition();

    }

    async function closeDocument(path) {
      const documentState = state.documents.get(path);
      if (!documentState) return;
      captureActiveDocument();
      if (documentIsDirty(documentState) && !await window.PortalUI.confirm({
          title: window.PortalI18n.t("放弃未保存的修改？"),
          message: window.PortalI18n.text`“${path}”有未保存修改。关闭后将放弃这些修改。`,
          confirmLabel: window.PortalI18n.t("放弃修改"),
          tone: "danger",
        })) return;
      const index = state.openTabs.indexOf(path);
      cancelDocumentAutoSave(documentState);
      state.openTabs = state.openTabs.filter(item => item !== path);
      if (documentState.model && state.gitDiffEditor?.getModel()?.modified === documentState.model) hideArticleGitDiff();
      documentState.model?.dispose?.();
      state.documents.delete(path);
      if (state.openFile === path) {
        const next = state.openTabs[index] || state.openTabs[index - 1] || "";
        if (next) activateDocument(next);
        else showEmptyEditor();
      } else {
        renderDocumentTabs();
      }
      scheduleReadingPosition();
    }

    function presentArticleDocument(target, payload = {}, options = {}) {
      if (state.documents.has(target)) {
        if (options.activate !== false) activateDocument(target, options);
        return state.documents.get(target);
      }
      const previewDocument = window.PortalPreview.normalizeDocument({ ...payload, path: target, previewUrl: payload.preview_url || payload.previewUrl || "" });
      const textDocument = window.PortalPreviewContract.isTextDocument(previewDocument);
      const kind = previewDocument.contentKind;
      const source = textDocument ? previewDocument.content : "";
      const linked = Boolean(options.linked);
      const editable = textDocument && !linked;
      const documentState = {
        path: target,
        name: String(options.name || payload.preview_title || payload.title || "").trim(),
        kind,
        linked,
        editable,
        textDocument,
        previewDocument,
        resourceAddress: String(options.resourceAddress || "").trim(),
        languagePath: String(options.languagePath || target),
        source,
        savedSource: source,
        revision: String(payload.revision || ""),
        diskVersion: `${payload.version || ""}:${payload.size ?? ""}`,
        modifiedAt: String(payload.modified_at || ""),
        version: 1,
        model: null,
        viewState: null,
        markerDecorations: [],
        scrollTop: 0,
        scrollLeft: 0,
        selectionStart: 0,
        selectionEnd: 0,
        viewMode: !textDocument || (linked && kind === "markdown") ? "visual" : "code",
      };
      state.documents.set(target, documentState);
      state.openTabs.push(target);
      if (options.activate !== false) activateDocument(target, options);
      else renderDocumentTabs();
      return documentState;
    }

    async function openArticleLinkedFile(file) {
      const target = String(file?.path || "").trim();
      if (!target || !window.PortalFileLinks) return null;
      if (state.documents.has(target)) {
        activateDocument(target);
        return state.documents.get(target);
      }
      const articleId = state.selectedId;
      $("articleEditorState").textContent = window.PortalI18n.t("Opening linked file…");
      try {
        const payload = await window.PortalFileLinks.load(target);
        if (articleId !== state.selectedId) return null;
        return presentArticleDocument(target, payload, {
          linked: true,
          name: file.name,
        });
      } catch (error) {
        $("articleEditorState").textContent = window.PortalI18n.t("Unable to open linked file");
        showToast(error.message || error, "error");
        return null;
      }
    }

    async function openArticleResourcePreview(context = {}) {
      const address = String(
        window.PortalResourceChips?.resourceAddressFromPreviewRequest?.(context)
        || "",
      ).trim();
      if (!address) return false;
      const target = `resource:${address}`;
      if (state.documents.has(target)) {
        activateDocument(target);
        return true;
      }
      const articleId = state.selectedId;
      $("articleEditorState").textContent = window.PortalI18n.t("Opening Resource…");
      try {
        const payload = await (
          typeof context.load === "function"
            ? context.load()
            : window.PortalResourceChips.loadPreview(address)
        );
        if (articleId !== state.selectedId) return false;
        if (!payload) {
          if (typeof context.navigate === "function") context.navigate();
          else window.location.assign(
            context.href || `/r/${encodeURIComponent(address)}`,
          );
          return true;
        }
        if (!window.PortalPreviewContract.isTextDocument(payload)) {
          if (typeof context.navigate === "function") context.navigate();
          else window.location.assign(
            context.href || `/r/${encodeURIComponent(address)}`,
          );
          return true;
        }
        presentArticleDocument(target, payload, {
          linked: true,
          name: payload.preview_title || payload.title || address,
          resourceAddress: address,
          languagePath: String(payload.kind || "") === "markdown" ? `${address}.md` : address,
        });
        return true;
      } catch (error) {
        $("articleEditorState").textContent = window.PortalI18n.t("Unable to open Resource");
        showToast(window.PortalI18n.text`Resource 预览失败：${error.message || error}`, "error");
        return true;
      }
    }

    async function refreshArticleDocuments(articleId, { isCurrent = () => state.selectedId === articleId, signal } = {}) {
      if (!isCurrent()) return false;
      let changed = false;
      captureActiveDocument();
      for (const path of [...state.openTabs]) {
        if (!isCurrent()) return false;
        const previous = state.documents.get(path);
        if (!previous || previous.linked || previous.saving) continue;
        const revision = previous.revision;
        let payload = null;
        let diskVersion = "deleted";
        if (!state.fileListingComplete || state.filesByPath.has(path)) {
          const url = `/api/articles/${encodeURIComponent(articleId)}/file?path=${encodeURIComponent(path)}`;
          try {
            payload = await request(`${url}&meta=1`, { signal });
            if (!isCurrent()) return false;
            diskVersion = `${payload.version || ""}:${payload.size ?? ""}`;
            // Unchanged files keep their model, undo history and cursor intact.
            if (payload.version && diskVersion === previous.diskVersion) continue;
            if (documentIsDirty(previous) && diskVersion === previous.externalChangeVersion) continue;
            if (window.PortalPreviewContract.isTextDocument(payload)) payload = { ...payload, ...await request(url, { signal }) };
          } catch (error) {
            if (Number(error.status || error.statusCode) !== 404) throw error;
            payload = null;
            diskVersion = "deleted";
          }
        }
        if (!isCurrent()) return false;
        captureActiveDocument();
        // A save or draft can appear while the file read is in flight.
        if (state.documents.get(path) !== previous || previous.revision !== revision || previous.saving) continue;
        if (payload?.revision && payload.revision === previous.revision) {
          previous.diskVersion = diskVersion;
          previous.externalChangeVersion = "";
          continue;
        }
        if (documentIsDirty(previous)) {
          if (previous.externalChangeVersion !== diskVersion) {
            previous.externalChangeVersion = diskVersion;
            showToast(window.PortalI18n.text`${path} 已在其他地方更新或删除；已保留你的未保存修改，请核对后再保存。`, "warning");
          }
          continue;
        }
        changed = true;
        const tabs = [...state.openTabs];
        const active = state.openFile === path;
        const diffKey = state.activeGitDiffKey;
        if (active && diffKey) hideArticleGitDiff();
        if (active) {
          editorView().getEditor()?.setModel?.(null);
          disposeArticleDocumentPreview();
        }
        previous.model?.dispose?.();
        state.documents.delete(path);
        state.openTabs = state.openTabs.filter(item => item !== path);
        if (payload) {
          const updated = presentArticleDocument(path, payload, { activate: false });
          updated.version = (previous.version || 0) + 1;
          updated.viewState = previous.viewState;
          updated.viewMode = previous.viewMode;
          updated.scrollTop = previous.scrollTop;
          updated.scrollLeft = previous.scrollLeft;
          updated.selectionStart = previous.selectionStart;
          updated.selectionEnd = previous.selectionEnd;
          state.openTabs = tabs;
          if (active) activateDocument(path, { captureCurrent: false });
        } else if (active) {
          const next = state.openTabs[0];
          if (next) activateDocument(next, { captureCurrent: false });
          else showEmptyEditor();
        }
        if (active && diffKey) await activateArticleGitDiff(diffKey);
      }
      if (changed) {
        renderDocumentTabs();
        scheduleTexlabSync(60);
      }
      return changed;
    }

    async function openArticleFile(path, options = {}) {
      const target = String(path || "");
      if (!target) return;
      const foreground = options.activate !== false;
      const navigation = Symbol();
      if (foreground) state.editorNavigation = navigation;
      if (target === state.openFile) {
        if (foreground && state.activeGitDiffKey) activateDocument(target);
        if (options.line) goToLine(options.line, options.column || 1);
        return activeDocument();
      }
      if (state.documents.has(target)) {
        if (options.activate !== false) activateDocument(target, options);
        return state.documents.get(target);
      }
      const articleId = state.selectedId;
      // TexLab also reads definitions with activate:false. Those background
      // reads must not replace the active document's saved/dirty status.
      if (foreground) $("articleEditorState").textContent = `${window.PortalI18n.t("Opening…")} ${target}`;
      try {
        const url = `/api/articles/${encodeURIComponent(articleId)}/file?path=${encodeURIComponent(target)}`;
        const metadata = await request(`${url}&meta=1`);
        if (articleId !== state.selectedId) return;
        let payload = metadata;
        if (window.PortalPreviewContract.isTextDocument(metadata)) {
          payload = { ...metadata, ...await request(url) };
        }
        if (articleId !== state.selectedId) return;
        if (foreground && state.editorNavigation !== navigation) return;
        if (state.documents.has(target)) {
          if (foreground) activateDocument(target, options);
          return state.documents.get(target);
        }
        return presentArticleDocument(target, payload, options);
      } catch (error) {
        if (articleId !== state.selectedId || (foreground && state.editorNavigation !== navigation)) return;
        if (foreground) $("articleEditorState").textContent = `${window.PortalI18n.t("Unable to open file")}: ${target}`;
        showToast(`${target}: ${error.message || error}`, "error");
      }
    }

    function clearEditor() {
      hideArticleGitDiff();
      for (const documentState of state.documents.values()) {
        cancelDocumentAutoSave(documentState);
        documentState.model?.dispose?.();
      }
      state.openTabs = [];
      state.documents.clear();
      showEmptyEditor();
    }

    function goToLine(line, column = 1) {
      if (editorView().isReady() && editorView().getEditor()) {
        const model = editorView().getEditor().getModel();
        if (!state.openFile || !model) return;
        const lineNumber = Math.max(1, Math.min(Number(line || 1), model.getLineCount()));
        const lineColumn = Math.max(1, Math.min(Number(column || 1), model.getLineMaxColumn(lineNumber)));
        editorView().getEditor().setPosition({ lineNumber, column: lineColumn });
        editorView().getEditor().setSelection({
          startLineNumber: lineNumber,
          startColumn: lineColumn,
          endLineNumber: lineNumber,
          endColumn: lineColumn,
        });
        editorView().getEditor().revealPositionInCenterIfOutsideViewport({ lineNumber, column: lineColumn });
        editorView().getEditor().focus();
        captureActiveDocument();
        updateCursorStatus();

        return;
      }
      const editor = $("articleSourceEditor");
      if (!state.openFile || editor.disabled) return;
      const lines = editor.value.split("\n");
      const lineNumber = Math.max(1, Math.min(Number(line || 1), lines.length));
      const start = lines.slice(0, lineNumber - 1).reduce((total, item) => total + item.length + 1, 0);
      const offset = Math.max(0, Math.min(Number(column || 1) - 1, lines[lineNumber - 1].length));
      editor.focus();
      editor.setSelectionRange(start + offset, start + offset);
      const lineHeight = parseFloat(getComputedStyle(editor).lineHeight) || 20;
      const scrollToTarget = () => {
        const syntaxLine = $("articleSyntaxLayer").querySelector(`[data-syntax-line="${lineNumber}"]`);
        const lineTop = syntaxLine ? syntaxLine.offsetTop : (lineNumber - 1) * lineHeight;
        editor.scrollTop = Math.max(0, lineTop - Math.min(3 * lineHeight, editor.clientHeight * .22));
        if (state.wordWrap) editor.scrollLeft = 0;
        syncEditorScroll();
        captureActiveDocument();
      };
      scrollToTarget();
      window.requestAnimationFrame(scrollToTarget);
      updateCursorStatus();
    }

    function cancelDocumentAutoSave(documentState) {
      if (!autoSaveTimers.has(documentState)) return;
      window.clearTimeout(autoSaveTimers.get(documentState));
      autoSaveTimers.delete(documentState);
    }

    function scheduleDocumentAutoSave(articleId, path, documentState) {
      cancelDocumentAutoSave(documentState);
      if (!documentIsDirty(documentState) || documentState.externalChangeVersion) return;
      autoSaveTimers.set(documentState, window.setTimeout(() => {
        autoSaveTimers.delete(documentState);
        void saveDocument(articleId, path, documentState, { automatic: true, silent: true });
      }, 500));
    }

    function scheduleAutoSave() {
      captureActiveDocument();
      const documentState = activeDocument();
      if (documentState?.editable) scheduleDocumentAutoSave(state.selectedId, state.openFile, documentState);
    }

    async function saveDocument(articleId, path, documentState, { automatic = false, silent = true } = {}) {
      // All save entry points share the same per-document queue. A manual save
      // waits for an in-flight auto-save, then persists any newer draft.
      while (pendingSaves.has(documentState)) {
        if (!await pendingSaves.get(documentState)) return false;
      }
      const isCurrent = () => articleId === state.selectedId && state.documents.get(path) === documentState;
      if (!isCurrent() || !documentState?.editable) return false;
      captureActiveDocument();
      if (!documentIsDirty(documentState)) return true;
      if (automatic && documentState.externalChangeVersion) return false;
      cancelDocumentAutoSave(documentState);
      documentState.saving = true;
      documentState.saveError = "";
      updateDirtyState();
      const saving = (async () => {
        try {
          const url = `/api/articles/${encodeURIComponent(articleId)}/file`;
          // The document owns its draft and the acknowledged disk revision.
          // Only acknowledge the submitted value; typing may continue in flight.
          const submitted = documentState.source;
          let expectedRevision = documentState.revision;
          if (documentState.externalChangeVersion) {
            const latest = await request(`${url}?path=${encodeURIComponent(path)}`);
            if (!isCurrent()) return false;
            if (!latest.revision) throw new Error("最新文件缺少版本，修改已保留。");
            const accepted = await editorView().confirmConflict({
              path, local: submitted, remote: String(latest.content ?? ""),
            });
            if (!accepted || !isCurrent()) return false;
            // Confirm only this visible pair. Do not adopt the conflict error's
            // revision or acknowledge changes typed while the comparison was open.
            expectedRevision = latest.revision;
          }
          const result = await request(url, { method: "POST", body: JSON.stringify({
            path, content: submitted, expected_revision: expectedRevision,
          }) });
          if (!result.revision) throw new Error(window.PortalI18n.t("保存响应缺少版本，修改已保留。"));
          detailResourceGuest.changed({ resourceId: articleId, path: result.path || path });
          if (!isCurrent()) return true;
          captureActiveDocument();
          documentState.savedSource = submitted;
          documentState.revision = String(result.revision || documentState.revision || "");
          documentState.modifiedAt = String(result.modified_at || documentState.modifiedAt || "");
          documentState.diskVersion = "";
          documentState.externalChangeVersion = "";
          documentState.lastSaveAutomatic = automatic;
          scheduleTexlabSync(60);
          loadSemanticIndex().catch(() => {});
          scheduleArticleGitRefresh(0);
          if (!silent) showToast(window.PortalI18n.text`${path} 已保存`, "success");
          return true;
        } catch (error) {
          if (isCurrent()) {
            captureActiveDocument();
            if (Number(error.status || error.statusCode) === 409) documentState.externalChangeVersion = "conflict";
            documentState.saveError = String(error.message || error);
            window.PortalUI.toast(`${path}: ${documentState.saveError}`, "error", {
              retry: async () => {
                const saved = await saveDocument(articleId, path, documentState, { automatic: false, silent });
                if (saved && isCurrent()) void compileArticle({ trigger: "save", activeFile: path });
                return saved;
              },
            });
          }
          return false;
        } finally {
          documentState.saving = false;
          if (isCurrent()) updateDirtyState();
        }
      })();
      pendingSaves.set(documentState, saving);
      const saved = await saving;
      pendingSaves.delete(documentState);
      if (saved && isCurrent() && documentIsDirty(documentState)) {
        scheduleDocumentAutoSave(articleId, path, documentState);
      }
      return saved;
    }

    async function saveOpenFile({ silent = false } = {}) {
      if (!state.selectedId || !state.openFile) return false;
      const articleId = state.selectedId;
      const activeFile = state.openFile;
      const saved = await saveDocument(articleId, activeFile, activeDocument(), { silent });
      if (saved && articleId === state.selectedId) void compileArticle({ trigger: "save", activeFile });
      return saved;
    }

    async function saveAllDirtyDocuments({ silent = true } = {}) {
      captureActiveDocument();
      const articleId = state.selectedId;
      // Each awaited write may overlap typing in an earlier tab. Compile only
      // after every current draft has been acknowledged by its own revision.
      while (articleId === state.selectedId && hasDirtyDocuments()) {
        for (const path of [...state.openTabs]) {
          const documentState = state.documents.get(path);
          if (documentIsDirty(documentState) && !await saveDocument(articleId, path, documentState, { silent })) return false;
        }
        captureActiveDocument();
      }
      return articleId === state.selectedId;
    }

    return Object.freeze({
      activateDocument, activeDocument, captureActiveDocument, clearEditor, documentIsDirty, goToLine,
      hasDirtyDocuments, openArticleFile, openArticleLinkedFile, openArticleResourcePreview,
      refreshArticleDocuments, renderDocumentTabs, saveAllDirtyDocuments, saveOpenFile, scheduleAutoSave, setEditorMode,
    });
  }

  window.PortalArticleWorkspaceDocuments = Object.freeze({ createDocuments, dependencies: DEPENDENCIES });
})();
