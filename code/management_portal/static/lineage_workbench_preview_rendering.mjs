export default (() => {
  "use strict";


  // Showing a document in the Preview panel: its title, path and open input,
  // word wrap, opening it in a new tab, the state of the panel's actions and
  // painting the document.

  const DEPENDENCIES = Object.freeze([
    "$id", "activePreviewPayload", "activePreviewSnapshot", "currentLineageWorkbench", "destroyPreviewCodeEditor",
    "previewDownloadUrl", "previewIsEditable", "previewRefreshKey", "previewState",
    "previewTitleForPayload",
  ]);

  function createPreviewRendering(dependencies) {
    const missing = DEPENDENCIES.filter(name => dependencies?.[name] === undefined);
    if (missing.length) throw new Error(`PortalLineageWorkbenchPreviewRendering is missing: ${missing.join(", ")}`);
    const {
      $id, activePreviewPayload, activePreviewSnapshot, currentLineageWorkbench, destroyPreviewCodeEditor,
      previewDownloadUrl, previewIsEditable, previewRefreshKey, previewState,
      previewTitleForPayload,
    } = dependencies;

    function setPreviewTitle(title) {
      const text = String(title || window.PortalI18n.t("预览")).trim() || window.PortalI18n.t("预览");
      const el = $id("previewTitle");
      el.textContent = text;
      el.title = text;
    }

    function setPreviewOpenInput(value) {
      const input = $id("previewOpenInput");
      if (input) input.value = String(value || "");
    }

    function setPreviewSourceNotice(payload) {
      let notice = $id("previewSourceNotice");
      const text = String(payload?.sourceNotice || "").trim();
      if (!text) {
        notice?.remove();
        return;
      }
      if (!notice) {
        notice = window.document.createElement("p");
        notice.id = "previewSourceNotice";
        notice.className = "previewSourceNotice paneNote";
        const box = $id("previewBox");
        box?.parentNode?.insertBefore(notice, box);
      }
      notice.textContent = text;
    }

    function previewUsesTextLayout(payload = activePreviewPayload()) {
      if (!payload || payload.binary) return false;
      return ["markdown", "json", "jsonl", "text", "code"].includes(String(payload.kind || ""));
    }

    function applyPreviewWordWrap() {
      previewState.previewEditorTools?.applyWordWrap?.({
        root: "#agentPreviewPanel",
        button: "#wrapPreviewBtn",
      });
      previewState.previewCodeEditor?.setWordWrap?.(previewState.previewEditorTools?.wordWrap?.() !== false);
    }

    function togglePreviewWordWrap() {
      previewState.previewEditorTools?.toggleWordWrap?.();
      applyPreviewWordWrap();
    }

    function previewExternalUrl(payload = activePreviewPayload()) {
      if (!payload) return "";
      if (String(payload.source || "") === "remote_link_card") return String(payload.href || payload.path || "");
      return window.PortalPreviewRenderers.previewUrl(payload, {
        rawUrl: current => previewState.agentPreviewSource?.rawUrl?.(current) || "",
      });
    }

    function openPreviewInNewTab() {
      const payload = activePreviewPayload();
      const structured = payload && window.PortalPreviewContract.structuredFormat(payload) ? payload : null;
      if (previewUsesTextLayout(payload) || structured) {
        // Bind the popup to the file clicked, even if the active tab changes while reading.
        const source = previewState.agentPreviewSource;
        const snapshot = activePreviewSnapshot();
        const reload = !snapshot.dirty && source?.refreshKey(payload)
          ? () => source.reload(payload) : null;
        return window.PortalPreviewRenderers.openRenderedDocument($id("previewBox"), {
          title: previewTitleForPayload(payload),
          reload, structured,
          draft: snapshot.dirty ? { ...payload, content: snapshot.draft } : null,
        });
      }
      const url = previewExternalUrl();
      if (!url) return false;
      window.open(url, "_blank", "noopener,noreferrer");
      return true;
    }

    function renderPreviewActions() {
      previewState.agentPreviewPanelComponent?.setReadError(activePreviewSnapshot().readError);
      previewState.agentPreviewPanelComponent?.setSaveError(activePreviewSnapshot().editing ? activePreviewSnapshot().error : "");
      const editBtn = $id("editPreviewBtn");
      const visualBtn = $id("visualPreviewBtn");
      const saveBtn = $id("savePreviewBtn");
      const undoBtn = $id("undoPreviewBtn");
      const redoBtn = $id("redoPreviewBtn");
      const wrapBtn = $id("wrapPreviewBtn");
      const externalBtn = $id("openPreviewExternalBtn");
      const refreshBtn = $id("refreshPreviewBtn");
      const panelActive = false;
      const action = previewState.previewController?.actionState?.() || {
        hasPayload: !!activePreviewPayload(),
        loading: false,
        editable: previewIsEditable(),
        editing: activePreviewSnapshot().editing,
        dirty: activePreviewSnapshot().dirty,
        saving: activePreviewSnapshot().saving,
        canEdit: previewIsEditable() && !activePreviewSnapshot().saving,
        canSave: activePreviewSnapshot().dirty && !activePreviewSnapshot().saving,
      };
      const downloadUrl = previewDownloadUrl();
      previewState.agentPreviewPanelComponent?.setDownload?.(panelActive ? "" : downloadUrl);
      const hasPayload = action.hasPayload ?? !!activePreviewPayload();
      const externalUrl = previewExternalUrl();
      if (refreshBtn) {
        refreshBtn.disabled = (
          panelActive
          || !hasPayload
          || !previewRefreshKey()
          || action.loading
          || action.dirty
          || action.saving
        );
      }
      editBtn.disabled = panelActive || !action.canEdit;
      editBtn.classList.toggle("active", action.editing);
      editBtn.setAttribute("aria-pressed", action.editing ? "true" : "false");
      visualBtn.disabled = panelActive || !hasPayload || action.saving;
      visualBtn.classList.toggle("active", !action.editing);
      visualBtn.setAttribute("aria-pressed", action.editing ? "false" : "true");
      saveBtn.disabled = panelActive || !action.canSave;
      undoBtn.disabled = panelActive || !action.editing || action.saving || !previewState.previewCodeEditor;
      redoBtn.disabled = panelActive || !action.editing || action.saving || !previewState.previewCodeEditor;
      wrapBtn.disabled = panelActive || !previewUsesTextLayout();
      externalBtn.disabled = panelActive || action.saving || !(previewUsesTextLayout() || externalUrl);
      const previewPath = hasPayload
        ? String(activePreviewPayload()?.path || activePreviewPayload()?.resourceAddress || "")
        : "";
      previewState.agentPreviewPanelComponent?.setPath?.(previewPath);
      applyPreviewWordWrap();
      previewState.previewTabsController?.render?.();
    }

    function renderPreview(payload, options = {}) {
      if (previewState.previewController) return previewState.previewController.present(payload, options);
      return paintPreview(payload, options);
    }

    let paintRevision = 0;
    function paintPreview(payload, options = {}) {
      const revision = ++paintRevision;
      destroyPreviewCodeEditor();
      setPreviewSourceNotice(payload);
      const box = $id("previewBox");
      const session = previewState.previewController;
      const isCurrent = () => revision === paintRevision && box?.isConnected
        && session === previewState.previewController && (!session || activePreviewPayload() === payload);
      const preserveScroll = options.preserveScroll === true;
      const previousScrollTop = box ? box.scrollTop : 0;
      const restorePreviewScroll = () => {
        if (!preserveScroll || !box) return;
        window.requestAnimationFrame(() => {
          if (isCurrent()) box.scrollTop = previousScrollTop;
        });
      };
      previewState.previewSelectionController?.hide?.();
      setPreviewTitle(previewTitleForPayload(payload));
      $id("previewPath").textContent = payload.path || window.PortalI18n.t("预览");
      setPreviewOpenInput(payload.path || "");
      const renderPromise = currentLineageWorkbench()?.getPanel("preview")?.setDocument(payload, {
        recordHistory: options.request?.recordHistory !== false,
        isCurrent, preserveScroll, focusLine: true,
      });
      previewState.previewTabsController?.render?.();
      applyPreviewWordWrap();
      renderPreviewActions();
      Promise.resolve(renderPromise)
        .then(rendered => {
          if (!rendered || !isCurrent()) return;
          restorePreviewScroll();
          options.afterRender?.();
        })
        .catch(error => window.PortalUI.toast(window.PortalUI.errorMessage(window.PortalI18n.t("预览"), error), "error"));
      return renderPromise;
    }

    return {
      applyPreviewWordWrap, openPreviewInNewTab, paintPreview, renderPreview, renderPreviewActions,
      setPreviewOpenInput, setPreviewTitle, togglePreviewWordWrap,
    };
  }

  return Object.freeze({ createPreviewRendering, dependencies: DEPENDENCIES });
})();
