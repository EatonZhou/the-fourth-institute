// Generated from the matching .mjs by build_portal_classic_scripts.py.
window.PortalWorkspaceSurfacePanelDocument ??= (() => {
  "use strict";

  // The document a Preview panel shows: its header and initial line,
  // rendering, opening a resource (discarding results a newer request
  // superseded), clearing the panel and going back in its history.

  const DEPENDENCIES = Object.freeze([
    "hasPreviewTarget", "ids", "notifyPersistence", "options", "previewPanelState", "rememberPreviousResource",
    "restoreNavigationResource", "root", "surface", "updateBackAction",
  ]);

  function createPanelDocument(dependencies) {
    const missing = DEPENDENCIES.filter(name => dependencies?.[name] === undefined);
    if (missing.length) throw new Error(`PortalWorkspaceSurfacePanelDocument is missing: ${missing.join(", ")}`);
    const {
      hasPreviewTarget, ids, notifyPersistence, options, previewPanelState, rememberPreviousResource,
      restoreNavigationResource, root, surface, updateBackAction,
    } = dependencies;

    const previewRoot = surface.element("preview");
    previewPanelState.binding = { ...(options.resource || {}) };
    previewPanelState.documentValue = options.document || options.payload || previewPanelState.binding.document || null;
    let previewRender = null;

    const updateDocumentHeader = document => {
      const title = root.querySelector(`#${CSS.escape(ids.title)}`);
      if (title) title.textContent = String(document?.title || document?.name || options.heading || window.PortalI18n.t("Preview"));
      surface.setPath(String(document?.path || document?.resourceAddress || ""));
    };
    const focusInitialPreviewLine = (resource, rendered, focus) => {
      const { initialLine } = window.PortalPreviewContract;
      const lineNumber = initialLine(resource) || initialLine(rendered);
      if (!lineNumber) return false;
      const target = previewRoot.querySelector(`[data-preview-line="${lineNumber}"]`);
      if (!target) return false;
      previewRoot.querySelector('[data-preview-line][aria-current="location"]')?.removeAttribute("aria-current");
      target.setAttribute("aria-current", "location");
      (target.querySelector(".previewLineContent") || target).scrollIntoView({ block: "center", inline: "nearest" });
      if (focus) target.focus({ preventScroll: true });
      return true;
    };
    const renderDocument = async document => {
      previewPanelState.documentValue = window.PortalPreview.normalizeDocument(document || {});
      updateDocumentHeader(previewPanelState.documentValue);
      surface.setDownload(
        previewPanelState.documentValue.downloadUrl,
        String(
          previewPanelState.documentValue.downloadName
          || previewPanelState.documentValue.filename
          || previewPanelState.documentValue.name
          || previewPanelState.documentValue.title
          || "",
        ).split("/").at(-1),
      );
      previewRender = window.PortalPreview.render({
        root: previewRoot,
        document: previewPanelState.documentValue,
        onPreviewRequest: options.onPreviewRequest,
        context: options.renderContext,
      });
      surface.setDocumentStatistics(previewPanelState.documentValue);
      await previewRender.promise;
      return previewPanelState.documentValue;
    };
    const clearPreview = (config = {}) => {
      previewPanelState.requestRevision += 1;
      previewRoot.removeAttribute("aria-busy");
      previewPanelState.binding = {};
      previewPanelState.pendingBindingRestore = null;
      previewPanelState.documentValue = null;
      surface.setDocumentStatistics(null);
      if (config.preserveHistory !== true) previewPanelState.navigationHistory = [];
      window.PortalPreview.dispose(previewRoot);
      previewRender = null;
      updateDocumentHeader(null);
      surface.setDownload("");
      surface.setPath("");
      previewRoot.textContent = String(config.emptyText || options.emptyText || window.PortalI18n.t("选择文件后显示内容。"));
      updateBackAction();
      notifyPersistence();
      return null;
    };
    const openResource = async (resource, navigation = {}) => {
      if (!hasPreviewTarget(resource)) return clearPreview();
      const previousBinding = previewPanelState.binding;
      const revision = ++previewPanelState.requestRevision;
      const current = () => revision === previewPanelState.requestRevision && navigation.isCurrent?.() !== false;
      const request = resource?.request || resource;
      window.PortalPreview.dispose(previewRoot);
      previewPanelState.documentValue = null;
      surface.setDownload("");
      surface.setDocumentStatistics(null);
      updateDocumentHeader({ title: request.title || request.label || request.path || request.resourceAddress,
        path: request.path || request.resourceAddress || request.href });
      previewRoot.textContent = window.PortalI18n.t("正在读取资源…");
      previewRoot.setAttribute("aria-busy", "true");
      try {
        const embedded = resource?.document || resource?.payload;
        const document = embedded || await (typeof request?.load === "function"
          ? request.load()
          : options.load
            ? options.load(resource)
            : window.PortalPreview.load(request));
        if (!current()) return null;
        const rendered = await renderDocument(document);
        if (!current()) return null;
        previewPanelState.binding = { ...(resource || {}) };
        if (!navigation.preserveScroll) focusInitialPreviewLine(resource, rendered, navigation.focusLine);
        if (navigation.recordHistory !== false) rememberPreviousResource(previousBinding, resource);
        updateBackAction();
        notifyPersistence();
        return rendered;
      } catch (error) {
        if (!current()) return null;
        previewPanelState.binding = previousBinding;
        surface.setState(window.PortalI18n.text`预览失败：${error?.message || error}`);
        window.PortalUIPrimitives?.renderAsyncState?.(previewRoot, {
          state: "error",
          title: window.PortalI18n.t("Preview 加载失败"),
          message: error?.message || String(error),
          density: "panel",
        });
        throw error;
      } finally {
        if (revision === previewPanelState.requestRevision) previewRoot.removeAttribute("aria-busy");
      }
    };
    const goBack = async () => {
      if (previewPanelState.navigationBusy || previewPanelState.navigationHistory.length === 0) return null;
      const target = previewPanelState.navigationHistory.at(-1);
      previewPanelState.navigationBusy = true;
      updateBackAction();
      try {
        const revision = previewPanelState.requestRevision;
        const resource = await restoreNavigationResource(target);
        if (revision !== previewPanelState.requestRevision || target !== previewPanelState.navigationHistory.at(-1)) return null;
        const adapter = previewPanelState.navigationAdapter;
        const rendered = adapter?.openHistory && target.navigationAdapter === adapter.id
          ? await adapter.openHistory(resource)
          : await openResource(resource, { recordHistory: false });
        if (rendered && target === previewPanelState.navigationHistory.at(-1)) {
          previewPanelState.navigationHistory.pop();
          notifyPersistence();
        }
        return rendered;
      } finally {
        previewPanelState.navigationBusy = false;
        updateBackAction();
      }
    };

    return {
      clearPreview, goBack, openResource, previewRoot, renderDocument,
    };
  }

  return Object.freeze({ createPanelDocument, dependencies: DEPENDENCIES });
})();
