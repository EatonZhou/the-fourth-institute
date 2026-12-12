export default (() => {
  "use strict";


  // Open only explicitly requested files. Directory browsing belongs to the workspace tree.
  const DEPENDENCIES = Object.freeze([
    "$id", "ensurePreviewVisible", "fileBaseName", "openAgentPreviewDocument", "previewState",
    "residentFileParts", "residentService", "selectedResidentId", "setPreviewTitle",
    "stopPreviewRefresh", "withInitialPreviewLine",
  ]);

  function createPreviewFiles(dependencies) {
    const missing = DEPENDENCIES.filter(name => dependencies?.[name] === undefined);
    if (missing.length) throw new Error(`PortalLineageWorkbenchPreviewFiles is missing: ${missing.join(", ")}`);
    const {
      $id, ensurePreviewVisible, fileBaseName, openAgentPreviewDocument, previewState,
      residentFileParts, residentService, selectedResidentId, setPreviewTitle,
      stopPreviewRefresh, withInitialPreviewLine,
    } = dependencies;

    async function loadResidentFileDocument(path, residentId) {
      const { directoryId, relPath } = residentFileParts(path);
      if (!residentId || !directoryId || !path) return null;
      const payload = await residentService.file({
        residentId,
        directoryId,
        path: relPath,
      });
      if (String(payload?.source || "") === "workspace_link") {
        return previewState.agentPreviewSource.normalize(payload, {
          path: String(payload?.path || path),
          source: "workspace_link",
        });
      }
      return previewState.agentPreviewSource.normalize(payload, {
        path: String(payload?.path || path),
        residentId,
        directoryId,
        relPath,
        source: "resident",
      });
    }

    async function loadResidentFile(path, options = {}) {
      const residentId = selectedResidentId();
      if (!residentId || !path) return;
      if (options.revealPanel !== false) ensurePreviewVisible();
      const { directoryId, relPath } = residentFileParts(path);
      if (!directoryId) return;
      stopPreviewRefresh();
      await openAgentPreviewDocument({
        key: `resident:${residentId}:${directoryId}:${relPath}`,
        revealPanel: options.revealPanel,
        mode: options.mode,
        path,
        title: fileBaseName(path),
        sourceType: "resident",
        residentId,
        directoryId,
        relPath,
        locator: options.locator || "",
        line: options.line,
        lineStart: options.lineStart,
        onLoading: () => {
          setPreviewTitle(fileBaseName(path));
          $id("previewPath").textContent = path;
          $id("previewBox").className = "previewBox";
          $id("previewBox").textContent = window.PortalI18n.t("加载中…");
        },
        load: async () => withInitialPreviewLine(
          await loadResidentFileDocument(path, residentId),
          options,
        ),
        onError: err => {
          $id("previewBox").textContent = window.PortalI18n.text`预览失败：${err.message || err}`;
        },
      });
    }

    return {
      loadResidentFile, loadResidentFileDocument,
    };
  }

  return Object.freeze({ createPreviewFiles, dependencies: DEPENDENCIES });
})();
