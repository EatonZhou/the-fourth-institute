// Knowledge board: the Resident chats of the detail dialog and the archive workspace.

function resetDetailChat() {
  detailChatPanel?.closeSurface?.();
  detailChatWorkspace?.saveDraft?.({ immediate: true });
  renderDetailChat();
}

function detailChatPayload() {
  return detailChatPanel?.currentDetail?.() || null;
}

function renderDetailChat() {
  detailChatPanel?.updateControls?.();
}

async function loadDetailChat(fileId) {
  const cleanId = String(fileId || "").trim();
  if (!cleanId) return;
  try {
    await detailChatPanel.openSurface({ kb_id: cleanId });
  } finally {
    renderDetailChat();
  }
}

function initChatWorkspaces() {
  detailChatPanel = window.PortalWorkbench.createPanel("chat", {
    root: el.detailChatWorkspace,
    id: "knowledgeDetailChat",

    draftOwner: () => portalUsername || "anonymous",
    title: window.PortalI18n.t("Chat Workspace"),

    placeholder: window.PortalI18n.t("讨论这个知识库条目，Ctrl/⌘ + Enter 发送"),
    refsScope: "detail",
    ...window.PortalChatWorkspace.resourceDiscussion({ includeEmptyMessage: true }),
    initialContext: (_target, detail) => detail.initial_context,

    onDetail: renderDetailChat,

    onError: alertError,
  });
  detailChatWorkspace = detailChatPanel.workspace;

  archiveChatWorkspace = createArchiveWorkspace();
}
