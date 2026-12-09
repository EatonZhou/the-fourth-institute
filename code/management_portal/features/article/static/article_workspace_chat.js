(() => {
  "use strict";

  if (window.PortalArticleWorkspaceChat) return;

  // The Article's Chat: its Workspace in the side view, the context of the
  // open document and selection, and references added to the message.
  const DEPENDENCIES = Object.freeze([
    "outputView",
    "$", "activeDocument", "articleProjects", "articleRoot", "documentIsDirty", "editorPosition",
    "editorSelectionContext", "editorValue", "languageForPath", "selectedArticle", "setSideView", "showToast", "state",
  ]);

  function createChat(dependencies) {
    const outputView = dependencies.outputView;
    const missing = DEPENDENCIES.filter(name => dependencies?.[name] === undefined);
    if (missing.length) throw new Error(`PortalArticleWorkspaceChat is missing: ${missing.join(", ")}`);
    const {
      $, activeDocument, articleProjects, articleRoot, documentIsDirty, editorPosition,
      editorSelectionContext, editorValue, languageForPath, selectedArticle, setSideView, showToast, state,
    } = dependencies;
    const automaticReferences = new WeakMap();
    const branches = new Map();
    let activeBranch = null;
    let panes;
    let openButton;
    let branchArticle = "";
    let restored = false;

    function currentWorkspace() {
      return activeBranch?.workspace || state.chatController;
    }

    function selectPane(panel) {
      if (currentWorkspace() !== panel.workspace) selectionRevision++;
      activeBranch = panel === state.chatPanel ? null : panel;
      for (const root of panes.children) {
        root.classList.toggle("is-selected", root === panel.workspace.root);
      }
    }

    function storageKey() {
      const owner = window.PortalIdentity?.username?.() || $("portalUsername")?.textContent;
      return owner && branchArticle ? `portal.article.chatPanels.${encodeURIComponent(owner)}.${branchArticle}` : "";
    }

    function rememberBranches() {
      const key = storageKey();
      if (key) window.PortalState.storage.writeJson(key, [...branches.keys()]);
    }

    function removeBranch(id) {
      const panel = branches.get(id);
      if (!panel) return;
      if (activeBranch === panel) selectPane(state.chatPanel);
      branches.delete(id);
      const root = panel.workspace.root;
      panel.destroy();
      root.remove();
    }

    function selectArticleChat() {
      if (branchArticle === state.selectedId) return;
      for (const id of [...branches.keys()]) removeBranch(id);
      if (!state.selectedId) destroyArticleChat();
      branchArticle = state.selectedId;
      selectionRevision++;
      restored = false;
    }

    function destroyArticleChat() {
      for (const id of [...branches.keys()]) removeBranch(id);
      state.chatPanel?.destroy();
      panes?.remove();
      panes = null;
      state.chatPanel = state.chatController = state.chatLoadRequest = null;
      restored = false;
    }

    function onForkCreated({ residentId, lineageId, source }, parent) {
      if (!residentId) throw new Error("分支已创建，但未返回 Resident ID。");
      if (branchArticle !== state.selectedId || parent.target().resident_id !== source.resident_id
          || (parent === state.chatPanel ? parent.surface()?.kb_id !== branchArticle : branches.get(source.resident_id) !== parent)) {
        showToast(`分支已创建：${residentId}`, "success");
        return;
      }
      return openBranch(residentId, lineageId).catch(error => {
        showToast(`已创建分支 ${residentId}，打开对话失败：${error.message || error}`, "error");
      });
    }

    function chooseResident() {
      const articleId = state.selectedId;
      return window.PortalChatWorkspace.openResidentForwardDialog([], {
        title: "打开 Resident 对话", submitLabel: "打开对话", selectTargetOnly: true,
        summary: "选择要在当前 Article 中打开的 Resident。",
        successMessage: "已打开对话。",
        preferredLineageId: currentWorkspace()?.target()?.lineage_id,
        loadTargets: query => window.PortalResidentService.forwardTargets(query),
        submit: ({target_resident_id, target_lineage_id}) => {
          if (!articleId || articleId !== state.selectedId) throw new Error("当前 Article 已切换。");
          return openBranch(target_resident_id, target_lineage_id);
        },
      });
    }

    function addPaneButton(root, label, icon, action) {
      const button = document.createElement("button");
      button.type = "button";
      button.className = "portalButton is-icon is-quiet iconBtn";
      button.title = window.PortalI18n.t(label);
      button.setAttribute("aria-label", button.title);
      button.innerHTML = window.PortalUIPrimitives.iconHtml(icon);
      button.addEventListener("click", action);
      root.querySelector(".paneHeadActions").append(button);
      return button;
    }

    function bindPane(panel) {
      const root = panel.workspace.root;
      root.addEventListener("pointerdown", () => selectPane(panel));
      root.addEventListener("focusin", () => selectPane(panel));
    }

    async function openBranch(residentId, lineageId = "", focus = true) {
      const existing = state.chatPanel.target().resident_id === residentId ? state.chatPanel : branches.get(residentId);
      if (existing) {
        if (focus) { selectPane(existing); existing.workspace.focusComposer(); }
        return;
      }
      const root = document.createElement("section");
      panes.append(root);
      const panel = window.PortalWorkbench.createPanel("chat", {
        root, id: `articleChat_${residentId}`, title: residentId, autoLoad: false, autoFollowTail: false,
        draftOwner: () => $("portalUsername")?.textContent || "anonymous",
        onForkCreated, onError: error => showToast(error.message || error, "error"),
      });
      branches.set(residentId, panel);
      bindPane(panel);
      addPaneButton(root, "关闭此对话面板", "close", () => { removeBranch(residentId); rememberBranches(); });
      if (focus) selectPane(panel);
      try {
        await panel.setResident({ resident_id: residentId, lineage_id: lineageId }, { load: true });
      } catch (error) {
        if (branches.get(residentId) !== panel) return;
        removeBranch(residentId);
        throw error;
      }
      if (branches.get(residentId) !== panel) return;
      rememberBranches();
      if (focus && panel === activeBranch) panel.workspace.focusComposer();
    }
    let selectionRevision = 0;

    function articleChatContext() {
      const article = selectedArticle();
      const documentState = activeDocument();
      const cursor = editorPosition();
      const selection = editorSelectionContext();
      return {
        article_id: state.selectedId,
        title: article?.title || "",
        root: articleRoot(article)?.path || article?.canonical_root || "",
        project_ids: articleProjects(article),
        file: {
          path: state.openFile,
          revision: documentState?.revision || "",
          dirty: documentIsDirty(documentState),
          language: languageForPath(state.openFile),
          cursor,
          selection: selection || {
            start_line: cursor.line,
            start_column: cursor.column,
            end_line: cursor.line,
            end_column: cursor.column,
            text: "",
            truncated: false,
          },
        },
        diagnostic: state.activeDiagnostic || {},
        pdf: outputView().getSyncLocation() || {},
        build: state.build ? {
          status: state.build.status || "",
          compiler: state.build.compiler || "",
          compiled_at: state.build.compiled_at || "",
          counts: {
            error: Number(state.build.counts?.error || 0),
            warning: Number(state.build.counts?.warning || 0),
            info: Number(state.build.counts?.info || 0),
          },
        } : {},
      };
    }

    function addArticleChatReference(context = articleChatContext(), options, controller = currentWorkspace()) {
      const selection = context.file?.selection;
      const path = context.file?.path ? `${context.article_id}/file/${context.file.path}` : context.article_id;
      return controller?.addReference({
        title: context.file?.path || context.article_id,
        path,
        text: JSON.stringify(context, null, 2),
        ...(selection ? { line_start: selection.start_line, line_end: selection.end_line } : {}),
      }, options);
    }

    async function bringCurrentFileToChat() {
      if (!state.selectedId || !state.openFile) return;
      const articleId = state.selectedId;
      const context = articleChatContext();
      context.file.content = editorValue();
      context.file.selection = null;
      const controller = await setSideView("chat");
      if (!controller || articleId !== state.selectedId) return;
      addArticleChatReference(context, undefined, controller);
      controller.focusComposer();
    }

    async function bringSelectionToChat() {
      if (!state.selectedId || !state.openFile) return;
      const selection = editorSelectionContext(Infinity);
      if (!selection?.text) return;
      selectArticleChat();
      const revision = ++selectionRevision;
      const context = articleChatContext();
      context.file.selection = selection;
      const controller = await loadArticleChat();
      if (!controller || context.article_id !== state.selectedId || revision !== selectionRevision) return;
      const previous = automaticReferences.get(controller);
      const item = addArticleChatReference(context, {
        focus: false, replaceId: previous?.articleId === context.article_id ? previous.id : "",
      }, controller);
      automaticReferences.set(controller, { id: item?.id || "", articleId: context.article_id });
    }

    function initChatWorkspace() {
      if (state.chatController) return state.chatController;
      panes = document.createElement("div");
      panes.className = "articleChatPanes";
      $("articleChatWorkspace").append(panes);
      const root = document.createElement("section");
      panes.append(root);
      state.chatPanel = window.PortalWorkbench.createPanel("chat", {
        root,
        id: "articleWorkspaceChat",
        autoLoad: false,
        autoFollowTail: false,
        onForkCreated,
        refsScope: "articleWorkspaceChat",
        title: window.PortalI18n.t("Chat Workspace"),
        draftOwner: () => $("portalUsername")?.textContent || "anonymous",
        ...window.PortalChatWorkspace.resourceDiscussion(),
        initialContext: (target, detail) => ({
          context_text: `${detail.initial_context?.context_text || ""}\nArticle: ${target.kb_id}\n工程目录：${articleRoot(selectedArticle())?.path || selectedArticle()?.canonical_root || ""}`,
        }),
        enableLinkPreview: true,
        emptyText: window.PortalI18n.t("可以围绕当前 Article 的结构、论证、LaTeX 修改或编译问题和 Agent 讨论。"),
        onError: error => showToast(error.message || error, "error"),
      });
      state.chatController = state.chatPanel?.workspace || null;

      bindPane(state.chatPanel);
      selectPane(state.chatPanel);
      openButton = addPaneButton(root, "打开 Resident 对话", "plus", () => chooseResident().catch(error => showToast(error.message || error, "error")));
      return state.chatController;
    }

    async function loadArticleChat({ force = false } = {}) {
      selectArticleChat();
      initChatWorkspace();
      if (openButton) openButton.disabled = !state.selectedId;
      if (!state.selectedId) {
        state.chatPanel?.showEmpty?.({
          emptyText: window.PortalI18n.t("Select an Article project to start a Chat Workspace."),
          placeholder: window.PortalI18n.t("Select an Article project to start a Chat Workspace."),
        });
        return null;
      }
      const id = state.selectedId;
      if (!force && state.chatLoadRequest?.id === id) return state.chatLoadRequest.promise;
      const panel = state.chatPanel;
      const request = { id, promise: null };
      state.chatLoadRequest = request;
      request.promise = Promise.resolve(panel?.openSurface?.({ kb_id: id }, { force }))
        .then(detail => {
          if (!detail || id !== state.selectedId) return null;
          if (!restored && panes) {
            restored = true;
            const key = storageKey();
            const ids = key && window.PortalState.storage.readJson(key, []);
            if (Array.isArray(ids)) for (const residentId of ids) {
              if (typeof residentId === "string") openBranch(residentId, "", false).catch(error => showToast(error.message || error, "error"));
            }
          }
          return currentWorkspace();
        })
        .finally(() => {
          if (state.chatLoadRequest === request) state.chatLoadRequest = null;
        });
      return request.promise;
    }

    return Object.freeze({
      addArticleChatReference, bringCurrentFileToChat, bringSelectionToChat, loadArticleChat, selectArticleChat, destroyArticleChat,
    });
  }

  window.PortalArticleWorkspaceChat = Object.freeze({ createChat, dependencies: DEPENDENCIES });
})();
