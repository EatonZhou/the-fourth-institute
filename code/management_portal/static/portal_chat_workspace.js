(function () {
  const escapeHtml = value => window.PortalUIPrimitives.escapeHtml(value);

  function isInterruptedResidentRequest(error) {
    if (Number(error?.status)) return false;
    return (error?.name === "TypeError" && /fetch|load|network/i.test(error?.message || ""))
      || error?.name === "NetworkError" || error?.name === "TimeoutError";
  }

  // Parts of the chat workspace live in module scripts that pages load before
  // this one: the "chat-workspace" group of management_portal/script_groups.json
  // lists them in load order. chatWorkspaceModule(name) returns what a script
  // registers:
  //   chat_workspace_message_content.js  handoff cards, forward references, runtime
  //     status, response sources, attachment references, Markdown and previews
  //   chat_workspace_composer.js  the message input, its tokens, caret, paste and
  //     drop, attachment tray, slash and @mention menu markup, sent content parts
  //   chat_workspace_composer_menus.js  one Workspace's slash command and @mention
  //     menus: opening them from what is typed, keys, choosing, the mention search
  //   chat_workspace_refs.js  the Skills, Agents and resources picked for a
  //     message, their popover, count, summary and payload
  //   chat_workspace_inputs.js  queued inputs, the Arrow-key input history and
  //     the drafts saved per conversation
  //   chat_workspace_messages.js  one message: role, identity, author and avatar,
  //     its refs and attachments, action menu, quote and copy text, folding, keys
  //   chat_workspace_message_list.js  grouping, the list HTML, inheritance cards,
  //     the live runtime stream, quoting a selection, reconciling the list
  //   chat_workspace_message_viewport.js  one Workspace's message viewport: reader
  //     scrolls, following the tail, the reading place across Workbench layouts
  //   chat_workspace_message_actions.js  one Workspace's message actions: the
  //     right-click menu, copy, links, host actions, handoff asks, folding runs
  //   chat_workspace_message_folds.js  one Workspace's long-body folds: measuring
  //     bodies, which messages start expanded, the reader's toggle
  //   chat_workspace_composer_attachments.js  one Workspace's composer attachments:
  //     adding, uploading, retrying, removing and replacing edited images, previews
  //   chat_workspace_composer_drafts.js  one Workspace's drafts: when the message
  //     being written is saved per conversation, and a failed send kept as a draft
  //   chat_workspace_composer_undo.js  one Workspace's composer undo: Ctrl/⌘+Z
  //     takes back its own pastes and inserted attachments
  //   chat_workspace_message_history.js  one Workspace's way back: loading earlier
  //     messages, the Fork card's compaction, revealing a message, the quote bar
  //   chat_workspace_composer_height.js  one Workspace's composer height: the
  //     splitter, limits that follow the Workspace, the kept height
  //   chat_workspace_runtime_controls.js  one Workspace's runtime controls for its
  //     Resident: the runtime button, the Session restart and its progress
  //   chat_workspace_message_drawing.js  one Workspace's drawing of its message
  //     list: whole, appended and runtime draws, what each redraws, binding it
  //   chat_workspace_runtime_settings.js  the Runtime Settings dialog, notices after
  //     saving, the session restart dialog and its progress
  //   chat_workspace_harness_panel.js  the Agent Harness panel and menu, prompt
  //     injection presets and preview
  //   chat_workspace_subagents.js  the subagents a Resident's model starts: run
  //     cards, live cards and their clocks, badge title, the detail dialog
  //   chat_workspace_conversation.js  protocol messages as Chat messages, infos
  //     folded into their request, Family request progress, the snapshot contract
  //   chat_workspace_question_cards.js  question groups and their saved answers,
  //     native approval and MCP cards, a turn's plan and changes card
  //   chat_workspace_resident_messages.js  a Resident message's body by kind, its
  //     footers (delivery, infos, Mailbox, Family, recipients, tokens), progress
  //   chat_workspace_read_observer.js  the read receipt sent while the viewer sees
  //     the conversation
  //   chat_workspace_family_status.js  the Family status view: members' work,
  //     accounts and quota, session moves, member runtime controls
  //   chat_workspace_forward_dialog.js  where chosen messages are forwarded: a
  //     Resident in a Lineage or project, by resident_id, or a Chatroom
  //   chat_workspace_search.js  searching a conversation, its query and results
  //   chat_workspace_resident_workspace.js  one Resident's Chat as a Workspace:
  //     header chrome and ids, session actions, selecting messages to forward
  // Most parts are created once below. A part marked "one Workspace's" is
  // created inside createWorkspace, so each Workspace has its own.
  function chatWorkspaceModule(name) {
    const module = window[name];
    if (!module) throw new Error(`${name} is not loaded.`);
    return module;
  }

  const resourceChips = window.PortalResourceChips;
  if (!resourceChips) throw new Error("PortalResourceChips must load before PortalChatWorkspace");
  const DEFAULT_RESIDENT_HISTORY_PAGE_SIZE = 50;
  const RESIDENT_INITIAL_LOAD_TIMEOUT_MS = 90_000;
  const RESIDENT_CHAT_WORKSPACE_SCHEMA = "portal.chat_workspace.v3";

  const {
    residentHandoffCards, residentHandoffParts, renderResidentHandoffs, parseForwardReference,
    requireImageEditor, runtimeStatusLabel, RUNTIME_PHASE_STATUS, PRE_PROVIDER_RUNTIME_PHASES,
    runtimeActivityPhase, runtimePhaseStatusHtml, runtimeDetailsHtml, responseSourcesHtml,
    requestWorkspacePreview, bindResponseSourcePaths, messageAttachmentRefHtml, resourceSupportsTextPreview,
    loadResourcePreview, bindResourceChips, linkifyResourceAddresses, renderMarkdownWithAttachmentRefs, renderMessageContent, renderMessageAttachments,
    bindAttachmentRefs, openImagePreview, closeImagePreview, bindLinkPreview, bindImagePreview,
    messagePreviewContent, messagePreviewText, releaseDeferredImages,
    attachmentPreviewUrl, attachmentKind, mediaPartPath,
  } = chatWorkspaceModule("PortalChatWorkspaceMessageContent").createMessageContent({
    escapeHtml, resourceChips,
  });

  const {
    subagentTypeLabel, subagentRunTitle, subagentRunCard, subagentLiveHtml, subagentLiveRuns, patchSubagentLive,
    subagentLiveById, rememberSubagentPlaces, revealFinishedSubagents, badgeTitleForSubagent,
    subagentFullResult, openSubagentDetail, subagentSlug, subagentResultMarkdown, SUBAGENT_STOP_REASONS,
  } = chatWorkspaceModule("PortalChatWorkspaceSubagents").createSubagents({
    bindLinkPreview, bindResourceChips, bindResponseSourcePaths, escapeHtml, linkifyResourceAddresses,
    requestWorkspacePreview, runtimeStatusLabel,
  });

  const {
    COMPOSER_DRAFT_ATTACHMENT_RE, normalizeComposerAttachment, normalizeComposerAttachments,
    createConversationSelectionReference, inputMediaPayload, composerPayloadContentParts,
    composerAttachmentPlaceholder, composerAttachmentTokenOrder,
    insertComposerAttachmentRef, removeComposerAttachmentRef, moveComposerAttachmentRef,
    refreshComposerAttachmentRefs, syncComposerAttachmentRefs, serializeComposerInput,
    serializeComposerPayload, renderComposerAttachmentTray, normalizeSlashCommands, slashCommandMatches,
    slashCommandMenuHtml, composerMentionToken, mentionMenuHtml, bindComposerAttachmentActions, inputText,
    setInputText, setComposerDraftInput, composerSelectionSnapshot, restoreComposerSelection,
    inputCaretLineState, isComposerImeActive, insertPlainText, handleAttachmentPaste, handleAttachmentDrop,
    handleAttachmentDragOver, bindWorkspaceComposer,
  } = chatWorkspaceModule("PortalChatWorkspaceComposer").createComposer({
    attachmentKind, attachmentPreviewUrl, bindImagePreview, bindResourceChips, escapeHtml,
    messageAvatarPlaceholderHtml,
  });

  const {
    turnArtifactDisplay, residentProtocolMessageToWorkspace, FAMILY_REQUEST_ACTIONS, noticeQueueWithdrawn,
    noticeQueueCleared, projectResidentConversation, loadResidentConversation, nativeInteractionNames,
  } = chatWorkspaceModule("PortalChatWorkspaceConversation").createConversation({
    DEFAULT_RESIDENT_HISTORY_PAGE_SIZE, mediaPartPath, normalizeResidentTarget,
    subagentRunTitle,
  });

  const {
    ResidentQuestionCards,
  } = chatWorkspaceModule("PortalChatWorkspaceQuestionCards").createQuestionCards({
    escapeHtml, nativeInteractionNames, requestWorkspacePreview, residentSessionScope,
  });

  const {
    normalizeRefs, refCount, refsPayload, selectedRefLabels, refsControlHtml, bindRefsControl,
    renderRefsSummary,
  } = chatWorkspaceModule("PortalChatWorkspaceRefs").createRefs({
    escapeHtml,
  });

  const {
    workspaceQueueActionId, normalizeWorkspaceQueue, workspaceQueueHtml, bindWorkspaceQueue, isQueueMergeCandidate,
    createInputHistory, persistedDraftAttachments, normalizeWorkspaceDraft, workspaceDraftHasContent,
    createDraftStore,
  } = chatWorkspaceModule("PortalChatWorkspaceInputs").createInputs({
    attachmentKind, COMPOSER_DRAFT_ATTACHMENT_RE, escapeHtml, inputCaretLineState, isComposerImeActive,
    normalizeComposerAttachments, refsPayload, renderMarkdownWithAttachmentRefs,
    residentProtocolMessageToWorkspace,
  });

  const {
    messageRole, newMessageIdentity, messageIdentity, messageAuthoredByViewer, messageSystemPresentation,
    messageTitle, messageAuthorHeaderHtml, bindMessageAvatars, messageContextRefsHtml,
    messageSubmenuHtml, closeMessageSubmenus, bindMessageSubmenus, commonMessageActionsHtml,
    messageQuoteExcerpt, messageQuotable, messageQuoteHtml, composerQuoteHtml, messageCopyText,
    MESSAGE_FOLD_MIN_LINES, messageFoldChoices, messageFoldDefaults, messageFoldBodyHtml,
    applyMessageFold, normalizeMessageStream, messageRenderKey, messageInstanceKey, messageNodeKey,
    messageInstanceSelector, messageAfterKey, messageSenderIdentity,
  } = chatWorkspaceModule("PortalChatWorkspaceMessages").createMessages({
    escapeHtml, messageAvatarPlaceholderHtml, outwardToResidents, resourceChips,
    runtimeActivityPhase, selectedRefLabels,
  });

  const {
    consecutiveAgentGroups, familyWorkGroups, messageListHtml, inheritanceCardHtml, runtimeStreamHtml,
    createMessageSelectionController, preserveRuntimeDisclosureState, reconcileMessageList,
    messageViewportAtTail,
  } = chatWorkspaceModule("PortalChatWorkspaceMessageList").createMessageList({
    commonMessageActionsHtml, escapeHtml, footerTime, messageAfterKey, renderMessageAttachments, renderMessageContent,
    messageAuthoredByViewer, messageAuthorHeaderHtml, messageContextRefsHtml, messageFoldBodyHtml,
    messageFoldChoices, messageFoldDefaults, messageInstanceKey, messageNodeKey, messageQuoteHtml,
    messageRenderKey, messageRole, messageSenderIdentity, messageSystemPresentation, messageTitle,
    normalizeMessageStream, PRE_PROVIDER_RUNTIME_PHASES, renderMarkdownWithAttachmentRefs,
    renderResidentHandoffs, residentHandoffParts, responseSourcesHtml, runtimeDetailsHtml,
    runtimePhaseStatusHtml, subagentLiveHtml,
    nativePlanLiveHtml: (...args) => nativePlanLiveHtml(...args),
  });

  const {
    residentRuntimeSettingRows, residentRuntimeStatusText, residentRuntimeMetaHtml, notifyRuntimeSettingsSaved,
    showResidentBackendNotices, createRuntimeSettingsDialog, sessionRestartActive,
    createSessionRestartProgress, createRuntimePanel, createSessionRestartDialog,
  } = chatWorkspaceModule("PortalChatWorkspaceRuntimeSettings").createRuntimeSettings({
    escapeHtml,
  });

  const {
    residentAgentHarnessSettings, mountResidentHarnessPanel, residentHarnessMenuHtml,
  } = chatWorkspaceModule("PortalChatWorkspaceHarnessPanel").createHarnessPanel({
    escapeHtml,
  });

  const {
    residentMessageBody, familyExecution, familyReassignMenuItems, residentMessageFooter, residentMessageAfter,
    requestProgressHtml, formatTokenCount, nativePlanLiveHtml,
  } = chatWorkspaceModule("PortalChatWorkspaceResidentMessages").createResidentMessages({
    escapeHtml, footerTime, messageQuotable, messageRole, messageSubmenuHtml, nativeInteractionNames,
    outwardToResidents, parseForwardReference, PRE_PROVIDER_RUNTIME_PHASES, resourceChips,
    RUNTIME_PHASE_STATUS, runtimeDetailsHtml, subagentLiveHtml, subagentRunCard, turnArtifactDisplay,
  });

  const {
    ResidentReadObserver,
  } = chatWorkspaceModule("PortalChatWorkspaceReadObserver").createReadObserver();

  const {
    createFamilyStatusView, createFamilyMemberNavigation, createFamilyReplyControls, mountFamilyStatus, openFamilyStatus,
  } = chatWorkspaceModule("PortalChatWorkspaceFamilyStatus").createFamilyStatus({
    escapeHtml, footerTime, sessionRestartActive,
  });

  const {
    openResidentForwardDialog,
  } = chatWorkspaceModule("PortalChatWorkspaceForwardDialog").createForwardDialog({
    escapeHtml,
  });

  const {
    createConversationSearch,
  } = chatWorkspaceModule("PortalChatWorkspaceSearch").createSearch({
    escapeHtml, messageRenderKey, messageRole, messageTitle,
  });

  const {
    residentSessionActions, ResidentChatWorkspace,
  } = chatWorkspaceModule("PortalChatWorkspaceResidentWorkspace").createResidentWorkspace({
    createWorkspace, escapeHtml, messageIdentity, messageRole, messageTitle, normalizeRefs,
    normalizeResidentTarget, residentProtocolMessageToWorkspace, residentSessionScope, workspaceInstanceId,
  });

  function iconSvg(name) {
    if (name === "refresh") {
      return window.PortalUIPrimitives?.iconHtml?.("refresh") || "";
    }
    if (name === "collapse") {
      return window.PortalUIPrimitives?.iconHtml?.("chevron-right") || "";
    }
    return "";
  }

  function messageHistoryMediaAttachments(item, options = {}) {
    const messageId = messageIdentity(item);
    const contentParts = Array.isArray(item?.content_parts) ? item.content_parts : null;
    const media = contentParts ? contentParts.filter(part => part?.type === "image" || part?.type === "file")
      : Array.isArray(item?.input_media) ? item.input_media : [];
    return media.map((part, index) => {
      const source = mediaPartPath(part);
      if (!source) return null;
      const type = String(part?.type || part?.media_type || "image").toLowerCase();
      const kind = type === "file" ? "file" : "image";
      const name = String(part?.name || part?.filename || source.split("/").filter(Boolean).pop() || kind);
      return normalizeComposerAttachment({
        id: contentParts ? `${messageId}:media:${index}` : String(part?.file_id || part?.id || `${messageId}:media:${index}`),
        file_id: String(part?.file_id || ""),
        upload_id: String(part?.upload_id || ""),
        kind,
        name,
        path: source,
        preview_url: String(part?.preview_url || (kind === "image" ? options.previewUrlForPath?.(source) || "" : "")),
        content_type: String(part?.mime_type || part?.content_type || ""),
        size_bytes: Number(part?.size_bytes || part?.size || 0),
      });
    }).filter(Boolean);
  }

  function messageHistoryDraft(item, options = {}) {
    const attachments = messageHistoryMediaAttachments(item, options);
    if (Array.isArray(item?.content_parts)) {
      let index = 0;
      const text = item.content_parts.map(part => {
        if (part?.type === "text") return String(part.text || "");
        if (!["file", "image"].includes(part?.type) || !mediaPartPath(part)) return "";
        return composerAttachmentPlaceholder(attachments[index++]);
      }).join("");
      return { text, attachments };
    }
    let text = String(item?.content || "");
    for (const attachment of attachments) {
      const kind = attachmentKind(attachment);
      const placeholder = composerAttachmentPlaceholder(attachment);
      const references = [
        `[${kind}: ${attachment.path}]`,
        `[${kind}:${attachment.path}]`,
        `[attached ${kind}: ${attachment.name}]`,
      ];
      let replaced = false;
      for (const reference of references) {
        if (!reference || !text.includes(reference)) continue;
        text = text.split(reference).join(placeholder);
        replaced = true;
      }
      if (!replaced) text = `${text}${text.trim() ? "\n" : ""}${placeholder}`;
    }
    return { text: text.trim(), attachments };
  }

  // One input as the history recalls it: its text with the attachments in place.
  function messageInputHistoryItem(item, options = {}) {
    const draft = messageHistoryDraft(item, options);
    return { id: messageIdentity(item), created_at: item.created_at || item.enqueued_at,
      text: draft.text, meta: { attachments: draft.attachments } };
  }

  function messageAvatarPlaceholderHtml(id, label) {
    return window.PortalI18n.html`<span class="portalUserAvatar messageAuthorAvatar" data-message-avatar-principal="${escapeHtml(id)}" data-message-avatar-label="${escapeHtml(label)}" aria-hidden="true">${escapeHtml(Array.from(label || id)[0]?.toUpperCase() || "?")}</span>`;
  }

  function workspaceTitleText(value) {
    const raw = String(value || window.PortalI18n.t('Chat Workspace')).trim();
    const prefixes = new Set(['Chat Workspace', window.PortalI18n.t('Chat Workspace'),
      ...Object.values(window.__PORTAL_TRANSLATIONS__?.['Chat Workspace'] || {})]);
    for (const prefix of prefixes) {
      if (!raw.toLowerCase().startsWith(String(prefix).toLowerCase())) continue;
      const remainder = raw.slice(String(prefix).length).match(/^\s*[-–—]\s*(.+)$/s);
      if (remainder) return remainder[1].trim();
    }
    return raw;
  }

  function workspaceShellHtml(options = {}) {
    const title = workspaceTitleText(options.title);
    const subtitle = options.subtitle || "";
    const refreshId = options.refreshId || "";
    const messageListId = options.messageListId || "";
    const composerId = options.composerId || "";
    const composerSplitterId = options.composerSplitterId || "";
    const titleId = options.titleId || "";
    const statusId = options.statusId || "";
    const bodyId = options.bodyId || "";
    const loadingId = options.loadingId || "";
    return window.PortalI18n.html`<div class="paneHead chatHead portalWorkspaceHead">
      <div class="paneHeadText chatHeadText">
        <div class="chatTitleLine"><div class="paneTitle" ${titleId ? `id="${escapeHtml(titleId)}"` : ""}>${escapeHtml(title)}</div><div class="familySoloProxy" data-family-solo="header" role="status" hidden></div>
        <div class="chatSubline"><div class="paneNote" ${statusId ? `id="${escapeHtml(statusId)}"` : ""} data-workspace-status>${escapeHtml(subtitle)}</div></div></div>
      </div>
      <div class="paneHeadActions actionGroup">
        <button class="portalButton is-icon is-quiet iconBtn" type="button" data-workspace-history-search aria-label="查找当前对话" title="浏览当前对话片段，输入关键词查找并跳转" aria-expanded="false">${window.PortalUIPrimitives.iconHtml("search")}</button>
        ${refreshId ? window.PortalI18n.html`<button class="portalButton is-icon is-quiet iconBtn" id="${escapeHtml(refreshId)}" type="button" aria-label="刷新 Chat Workspace" title="刷新">${iconSvg("refresh")}</button>` : ""}
        ${options.extraActionsHtml || ""}
      </div>
    </div>
    <div class="chatWorkspaceBody portalWorkspaceBody" ${bodyId ? `id="${escapeHtml(bodyId)}"` : ""}>
      ${options.bodyPrefixHtml || ""}
      <div class="paneBody" id="${escapeHtml(messageListId)}"></div>
      ${options.bodySuffixHtml || ""}
    </div>
    ${options.afterBodyHtml || ""}
    ${composerSplitterId ? window.PortalI18n.html`<div class="composerSplitter" id="${escapeHtml(composerSplitterId)}" role="separator" aria-orientation="horizontal" aria-label="调整发送框高度" title="拖动调整发送框高度"></div>` : ""}
    <div class="composer" id="${escapeHtml(composerId)}"></div>
    <div class="portalWorkspaceLoading" ${loadingId ? `id="${escapeHtml(loadingId)}"` : ""} data-workspace-loading hidden></div>`;
  }

  function normalizeWorkspaceSubtitleParts(parts = []) {
    return (Array.isArray(parts) ? parts : [])
      .map(part => {
        if (typeof part === "string") return { text: String(part).trim() };
        if (!part || typeof part !== "object") return null;
        const rawText = String(part.text || "").trim();
        const accountPrefix = part.identity === "account" && rawText.startsWith("账号 ");
        const text = accountPrefix ? window.PortalI18n.text`账号 ${rawText.slice(3)}`
          : part.identity === "family" ? "Family" : rawText;
        if (!text) return null;
        return {
          text,
          copy_value: String(part.copy_value || part.copyValue || "").trim(),
          copy_label: window.PortalI18n.t(String(part.copy_label || part.copyLabel || "").trim()),
          identity: String(part.identity || "").trim(),
          running: part.running === true,
        };
      })
      .filter(Boolean);
  }

  // The composer's accessible name states how to send: plain Enter keeps a new line.
  const COMPOSER_INPUT_LABEL = window.PortalI18n.t("消息输入（Ctrl/⌘ + Enter 发送）");

  function workspaceComposerHtml(options = {}) {
    const scope = String(options.refsScope || "default");
    const inputId = options.inputId || "";
    const fileInputId = options.fileInputId || "";
    const trayId = options.trayId || "";
    const attachId = options.attachId || "";
    const sendId = options.sendId || "";
    const stopId = options.stopId || "";
    const autoId = options.autoId || "";
    const sendLabel = String(options.send_label || "").trim();
    const placeholder = window.PortalI18n.t(options.placeholder || "Ctrl/⌘ + Enter 发送");
    // The input's placeholder already states how to send; a note repeating it is left out.
    const meta = window.PortalI18n.t(String(options.meta || "").trim());
    const metaHtml = options.metaHtml || (meta && meta !== String(placeholder).trim()
      ? window.PortalI18n.html`<span class="paneNote composerMeta">${escapeHtml(meta)}</span>` : "");
    const sendTitle = sendLabel || window.PortalI18n.t("发送消息");
    const sendClass = sendLabel ? "portalButton is-compact is-primary" : "portalButton is-compact is-primary sendIconBtn";
    const sendContent = sendLabel
      ? escapeHtml(sendLabel)
      : window.PortalI18n.html`${window.PortalUIPrimitives.iconHtml("arrow-up")}<span class="srOnly">发送</span>`;
    return window.PortalI18n.html`<div class="workspaceComposerExtension" data-workspace-composer-extension="before">${options.beforeComposerHtml || ""}</div><div class="workspaceQueueHost" data-workspace-queue-host>${options.queueHtml || ""}</div><div class="composerImageTray" id="${escapeHtml(trayId)}"></div><div class="composerQuoteHost" data-composer-quote-host hidden></div>
      <div class="composerInputWrap">
        <div class="composerInput composerRichInput" id="${escapeHtml(inputId)}" contenteditable="${options.editable === false ? "false" : "true"}" role="textbox" aria-multiline="true" aria-label="${escapeHtml(COMPOSER_INPUT_LABEL)}" data-placeholder="${escapeHtml(placeholder)}"></div>
        <div class="composerSlashCommandHost" data-composer-slash-command-host></div>
        <div class="composerSlashCommandHost composerMentionHost" data-composer-mention-host hidden></div>
      </div>
      <div class="composerActions">
        <div class="workspaceComposerMetaHost" data-workspace-composer-meta>${metaHtml}</div>
        <div class="actionGroup" data-workspace-composer-controls>
          ${stopId ? window.PortalI18n.html`<button class="portalButton is-compact is-danger" id="${escapeHtml(stopId)}" type="button" aria-label="停止当前任务" title="停止当前任务" ${options.stopDisabled === false ? "" : "disabled"}>Stop</button>` : ""}
          ${fileInputId ? window.PortalI18n.html`<input id="${escapeHtml(fileInputId)}" type="file" multiple hidden />` : ""}
          ${attachId ? window.PortalI18n.html`<button class="portalButton is-compact" id="${escapeHtml(attachId)}" type="button" title="添加附件" aria-label="添加附件" data-portal-icon="plus"></button>` : ""}
          ${options.refs === false ? "" : refsControlHtml({ scope, selection: options.refsSelection || {}, contextOptions: options.contextOptions || {}, collapsed: options.refsCollapsed || {} })}
          ${sendId ? window.PortalI18n.html`<button class="${sendClass}" id="${escapeHtml(sendId)}" type="button" aria-label="${escapeHtml(sendTitle)}" aria-keyshortcuts="Control+Enter Meta+Enter" title="${escapeHtml(sendTitle)}" ${options.sendDisabled ? "disabled" : ""}>${sendContent}</button>` : ""}
          ${autoId ? window.PortalI18n.html`<button class="portalButton is-compact" id="${escapeHtml(autoId)}" type="button" aria-label="进入自动继续模式" title="进入自动继续模式" ${options.autoDisabled === false ? "" : "disabled"}>Auto</button>` : ""}
        </div>
      </div>
      ${options.refs === false ? "" : window.PortalI18n.html`<div class="refsSummary" data-refs-summary="${escapeHtml(scope)}"></div>`}
      <div class="workspaceComposerExtension" data-workspace-composer-extension="after">${options.afterComposerHtml || ""}</div>`;
  }

  function workspaceComposerCapabilities(composer = {}) {
    return new Set((Array.isArray(composer.capabilities) ? composer.capabilities : [])
      .map(item => String(item || "").trim().toLowerCase())
      .filter(Boolean));
  }

  const { defaultWorkspaceUpload } = chatWorkspaceModule("PortalChatWorkspaceComposerAttachments");

  let workspaceInstanceSequence = 0;

  function workspaceInstanceId(options = {}, prefix = "workspace") {
    const explicit = String(
      options.id
      || [options.workbenchId, options.panelId].filter(Boolean).join("-")
      || "",
    ).trim();
    if (explicit) return explicit;
    workspaceInstanceSequence += 1;
    return `${prefix}_${workspaceInstanceSequence}`;
  }

  function createWorkspace(options = {}) {
    const root = typeof options.root === "string" ? document.querySelector(options.root) : options.root;
    if (!root) throw new Error("PortalChatWorkspace.createWorkspace root required");
    root.__portalChatWorkspaceController?.destroy?.();
    const id = workspaceInstanceId(options);
    const refsScope = String(options.refsScope || id);
    const composerResizeEnabled = options.composerResize !== false;
    root.classList.add("portalChatWorkspaceRoot");
    // The shared Workspace owns its catalog lifecycle, independently of host loading.
    const refsCatalog = {
      status: options.contextOptions ? "ready" : "idle",
      value: {},
      request: null,
      disposed: false,
    };
    const contextOptions = () => typeof options.contextOptions === "function"
      ? (options.contextOptions() || {})
      : (options.contextOptions || refsCatalog.value);
    const loadRefsCatalog = () => {
      if (refsCatalog.disposed || refsCatalog.status === "ready" || refsCatalog.request) return;
      refsCatalog.status = "loading";
      controller.refreshRefs();
      refsCatalog.request = Promise.resolve()
        .then(() => window.PortalAPI.get("/api/agent-context-options", { cache: "no-store" }))
        .then(payload => {
          if (refsCatalog.disposed) return;
          if (!Array.isArray(payload?.skills) || !Array.isArray(payload?.agents)) {
            throw new Error("Invalid context options catalog");
          }
          refsCatalog.value = { skills: payload.skills, agents: payload.agents };
          refsCatalog.status = "ready";
        })
        .catch(() => {
          if (!refsCatalog.disposed) refsCatalog.status = "error";
        })
        .finally(() => {
          refsCatalog.request = null;
          if (!refsCatalog.disposed) controller.refreshRefs();
        });
    };
    const state = {
      attachments: [],
      refs: normalizeRefs(options.refsSelection || {}),
      refsCollapsed: options.refsCollapsed || {},
      messages: [],
      runtimeDetails: [],
      runtimeLive: false,
      runtimePhase: "",
      loading: false,
      loadingMessage: "",
      busy: false,
      contract: null,
      composer: {},
      composerSignature: "",
      composerQueueSignature: "",
      messageItemSignatures: [],
      messageRenderContext: { signature: "", renderers: [] },
      messageRenderOptions: {},
      collapsedAgentGroups: new Set(),
      collapsedWorkGroups: new Set(),
      expandedAgentGroups: new Set(),
      messageFoldDefaults: new Set(),
      messageFoldSizes: new Map(),
      recentFileSignatures: new Map(),
      composerInputFocused: false,
      composerImeActive: false,
      slashCommandItems: [],
      slashCommandActiveIndex: 0,
      mentionItems: [],
      mentionActiveIndex: 0,
      mentionQuery: null,
      mentionDismissed: null,
      activeDraftScope: "",
      recoveredSubmission: null,
      restoringDraft: false,
      submissionSequence: 0,
      updateRevision: "",
      messageByKey: new Map(),
      messageScrollScope: null,
      messageTailFollowIntent: true,
      subtitle: String(options.subtitle || ""),
      subtitleParts: normalizeWorkspaceSubtitleParts(options.subtitleParts),
      statusNotice: "",
    };
    const dom = {
      messageListId: `${id}Messages`,
      composerId: `${id}Composer`,
      inputId: `${id}Input`,
      trayId: `${id}AttachmentTray`,
      fileInputId: `${id}FileInput`,
      attachId: `${id}Attach`,
      sendId: `${id}Send`,
      stopId: `${id}Stop`,
      autoId: `${id}Auto`,
      refreshId: `${id}Refresh`,
      composerSplitterId: `${id}ComposerSplitter`,
      titleId: `${id}Title`,
      statusId: `${id}Status`,
      bodyId: `${id}Body`,
      loadingId: `${id}Loading`,
    };
    root.innerHTML = workspaceShellHtml({
      title: options.title || window.PortalI18n.t("Chat Workspace"),
      subtitle: options.subtitle || "",
      refreshId: options.onRefresh && !options.onMenu ? dom.refreshId : "",
      messageListId: dom.messageListId,
      composerId: dom.composerId,
      composerSplitterId: composerResizeEnabled ? dom.composerSplitterId : "",
      titleId: dom.titleId,
      statusId: dom.statusId,
      bodyId: dom.bodyId,
      loadingId: dom.loadingId,
      extraActionsHtml: options.extraActionsHtml || "",
      bodyPrefixHtml: options.bodyPrefixHtml || "",
      bodySuffixHtml: options.bodySuffixHtml || "",
      afterBodyHtml: options.afterBodyHtml || "",
    });
    // A tabpanel belongs to its host tab; preserve that accessible name.
    const hostLabelledBy = (root.getAttribute("aria-labelledby") || "").trim().split(/\s+/)
      .some(labelId => root.ownerDocument.getElementById(labelId));
    const hostNamesTabPanel = root.getAttribute("role") === "tabpanel"
      && (hostLabelledBy || root.getAttribute("aria-label")?.trim());
    if (!hostNamesTabPanel) {
      root.setAttribute("aria-labelledby", dom.titleId);
      root.removeAttribute("aria-label");
    }
    const composer = root.querySelector(`#${CSS.escape(dom.composerId)}`);
    let refsControlBinding = null;
    let conversationSearch = null;
    let roundRail = null;
    // The Resident whose Chat this is; empty in other Chats (a Chatroom, an article).
    const contractResidentId = () => {
      const target = state.contract?.target || {};
      return String(target.resident_id || (target.kind === "resident" ? target.id : "") || "");
    };
    const composerShellOptions = (composerOptions = {}) => {
      const cfg = {
        ...options,
        ...state.composer,
        ...composerOptions,
      };
      const canAttach = cfg.can_attach !== false;
      const refsEnabled = cfg.refs_enabled !== false;
      const editable = cfg.can_edit !== false;
      const dynamicCanStop = !state.contract && typeof options.canStop === "function"
        ? options.canStop() === true
        : false;
      const showStop = cfg.can_stop === true || dynamicCanStop;
      const capabilities = workspaceComposerCapabilities(cfg);
      const runtimeSettingsEnabled = !!contractResidentId() && (
        (capabilities.has("runtime_settings") && cfg.runtime_settings && typeof cfg.runtime_settings === "object")
        || !!state.contract?.actions?.session_restart);
      const runtimeMetaHtml = cfg.metaHtml || (
        runtimeSettingsEnabled
          ? residentRuntimeMetaHtml(cfg.runtime_settings || {}, {
              openAttribute: "data-workspace-runtime-settings-open",
            })
          : ""
      );
      return {
        inputId: dom.inputId,
        trayId: dom.trayId,
        fileInputId: canAttach ? dom.fileInputId : "",
        attachId: canAttach ? dom.attachId : "",
        sendId: dom.sendId,
        stopId: showStop ? dom.stopId : "",
        autoId: cfg.can_auto === false ? "" : (cfg.onAuto || options.onAuto ? dom.autoId : ""),
        refs: refsEnabled,
        editable,
        refsScope,
        placeholder: cfg.placeholder || window.PortalI18n.t("Ctrl/⌘ + Enter 发送"),
        meta: cfg.meta || "",
        metaHtml: runtimeMetaHtml,
        beforeComposerHtml: cfg.beforeComposerHtml || "",
        queueHtml: workspaceQueueHtml(cfg.queue, {
          formatTime: options.formatTime,
          previewUrlForPath: options.previewUrlForPath,
          renderMarkdown: options.renderMarkdown,
          mailbox: typeof options.onQueueMailbox === "function",
          mergeAll: typeof options.onQueueMergeAll === "function",
        }),
        afterComposerHtml: cfg.afterComposerHtml || "",
        send_label: cfg.send_label || "",
        contextOptions: contextOptions(),
        refsSelection: state.refs,
        refsCollapsed: state.refsCollapsed,
        stopDisabled: true,
        autoDisabled: !(cfg.onAuto || options.onAuto),
      };
    };
    const renderComposerShell = (composerOptions = {}) => {
      refsControlBinding?.destroy();
      refsControlBinding = null;
      composer.innerHTML = workspaceComposerHtml(composerShellOptions(composerOptions));
    };
    const els = {
      head: root.querySelector(".portalWorkspaceHead"),
      title: root.querySelector(".portalWorkspaceHead .paneTitle"),
      body: root.querySelector(".portalWorkspaceBody"),
      messages: root.querySelector(`#${CSS.escape(dom.messageListId)}`),
      composer,
      input: root.querySelector(`#${CSS.escape(dom.inputId)}`),
      tray: root.querySelector(`#${CSS.escape(dom.trayId)}`),
      fileInput: root.querySelector(`#${CSS.escape(dom.fileInputId)}`),
      attach: root.querySelector(`#${CSS.escape(dom.attachId)}`),
      send: root.querySelector(`#${CSS.escape(dom.sendId)}`),
      stop: root.querySelector(`#${CSS.escape(dom.stopId)}`),
      auto: root.querySelector(`#${CSS.escape(dom.autoId)}`),
      refresh: root.querySelector(`#${CSS.escape(dom.refreshId)}`),
      composerSplitter: root.querySelector(`#${CSS.escape(dom.composerSplitterId)}`),
      slashCommands: root.querySelector("[data-composer-slash-command-host]"),
      mentions: root.querySelector("[data-composer-mention-host]"),
      status: root.querySelector("[data-workspace-status]"),
      loading: root.querySelector("[data-workspace-loading]"),
    };
    const {
      quotaSubmitted, sessionRestartAvailable, bindRuntimeButton, followContractResident, releaseRuntimeTarget, destroyRuntimeControls,
    } = chatWorkspaceModule("PortalChatWorkspaceRuntimeControls").createRuntimeControls({
      contractResidentId, createSessionRestartProgress, currentController: () => controller, els, options,
      residentRuntimeStatusText, sessionRestartActive, state,
    });
    const renderSubtitle = (transientStatus = "") => {
      if (els.refresh) {
        const label = sessionRestartAvailable() ? window.PortalI18n.t("Session 操作") : window.PortalI18n.t("刷新 Chat Workspace");
        els.refresh.setAttribute("aria-label", label);
        els.refresh.setAttribute("data-portal-tooltip", label);
        els.refresh.title = label;
      }
      if (!els.status) return;
      // Portal rule: the subtitle never shows account quota or execution
      // protection. The composer's notice and backend button own that state, so
      // while the gate is not open the hints derived from it are left out too.
      // Manual intake is not quota: its short reason stays.
      const gate = state.composer.execution_gate
        ? window.PortalResidentProtocol.executionGateView(state.composer) : null;
      if (gate?.state !== "open" && gate?.reason === "manual" && !transientStatus) transientStatus = gate.reasonText;
      if (!transientStatus && !state.loading && (!gate || gate.state === "open")) {
        if (state.composer.can_send === false) {
          // Pending send capability has no header notice; the composer owns
          // the disabled control until the Resident finishes loading.
          transientStatus = state.composer.disabled_reason ? window.PortalI18n.t(state.composer.disabled_reason) : "";
        } else {
          transientStatus = String(state.composer.send_hint || "").trim();
        }
      }
      for (const name of ["data-portal-tooltip", "title", "aria-label", "tabindex"]) els.status.removeAttribute(name);
      const familyPart = state.subtitleParts.find(part => part.identity === "family");
      let familyBadge = els.head?.querySelector('[data-workspace-identity="family"]');
      if (familyPart && els.title) {
        if (!familyBadge) {
          const opensFamily = typeof options.onFamilyStatus === "function";
          familyBadge = document.createElement(opensFamily ? "button" : "span");
          familyBadge.dataset.workspaceIdentity = "family";
          familyBadge.textContent = "Family";
          if (opensFamily) {
            familyBadge.type = "button";
            familyBadge.dataset.familyStatusOpen = "1";
            familyBadge.title = window.PortalI18n.t("查看 Family 成员状态");
            familyBadge.setAttribute("aria-haspopup", "dialog");
            familyBadge.setAttribute("aria-expanded", "false");
            const button = familyBadge;
            button.addEventListener("click", () => options.onFamilyStatus(button));
          }
          els.title.after(familyBadge);
        }
        familyBadge.dataset.running = String(familyPart.running);
        familyBadge.setAttribute("aria-label", `Family · ${window.PortalI18n.t(familyPart.running ? "运行中" : "空闲")}`);
      } else {
        familyBadge?.remove();
      }
      const noticeText = [...new Set([
        ...state.subtitleParts.filter(part => part.identity === "family_availability").map(part => part.text),
        transientStatus,
        state.statusNotice,
      ].filter(Boolean))].join("\n");
      let notice = els.head?.querySelector("[data-workspace-notice]");
      if (noticeText && els.title) {
        if (!notice) {
          notice = document.createElement("button");
          notice.type = "button";
          notice.className = "chatHeaderNotice";
          notice.dataset.workspaceNotice = "1";
          notice.textContent = "!";
          notice.addEventListener("click", () => window.PortalUI.toast(notice.dataset.workspaceNoticeText, "warning", {
            key: "chat-header-notice", duration: 0,
          }));
          els.title.closest(".chatTitleLine")?.append(notice);
        }
        // The shared tooltip enhancer removes title; keep the full, current message independently.
        notice.dataset.workspaceNoticeText = noticeText;
        notice.title = noticeText;
        notice.setAttribute("data-portal-tooltip", noticeText);
        notice.setAttribute("aria-label", noticeText);
      } else notice?.remove();
      const subtitleParts = state.subtitleParts.filter(part => !["family", "family_availability"].includes(part.identity));
      if (!subtitleParts.length) {
        els.status.classList.remove("hasSessionIdentity");
        els.status.textContent = familyPart || state.statusNotice ? "" : state.subtitle;
        els.status.title = els.status.textContent;
        return;
      }
      els.status.classList.toggle(
        "hasSessionIdentity",
        subtitleParts.length > 0,
      );
      const fragment = document.createDocumentFragment();
      subtitleParts.forEach((part, index) => {
        if (index) {
          const separator = document.createElement("span");
          separator.className = "chatHeaderSeparator";
          separator.textContent = "·";
          separator.dataset.nextIdentity = part.identity || "text";
          fragment.append(separator);
        }
        const span = document.createElement("span");
        span.textContent = part.text;
        span.title = part.text;
        if (part.identity) span.dataset.workspaceIdentity = part.identity;
        if (part.copy_value) {
          span.className = "chatHeaderCopyId";
          span.dataset.workspaceCopyValue = part.copy_value;
          span.dataset.workspaceCopyLabel = part.copy_label || window.PortalI18n.t("值");
          span.title = window.PortalI18n.text`${span.dataset.workspaceCopyLabel}：${part.copy_value} · 双击复制`;
          if (part.identity === "resident") span.dataset.workspaceResidentId = part.copy_value;
          if (part.identity === "session") span.dataset.workspaceSessionId = part.copy_value;
          if (part.identity === "account") span.dataset.workspaceAccountId = part.copy_value;
        }
        fragment.append(span);
      });
      els.status.replaceChildren(fragment);
    };
    const handleSubtitleCopy = event => {
      const target = event.target instanceof Element
        ? event.target.closest("[data-workspace-copy-value]")
        : null;
      if (!target || !els.status?.contains(target)) return;
      const value = String(target.dataset.workspaceCopyValue || "").trim();
      if (!value) return;
      event.preventDefault();
      event.stopPropagation();
      window.PortalUI?.copyText?.(
        value,
        String(target.dataset.workspaceCopyLabel || window.PortalI18n.t("值")).trim() || window.PortalI18n.t("值"),
      );
    };
    els.status?.addEventListener("dblclick", handleSubtitleCopy);

    const {
      messageViewportMeasurable, syncMessageScrollMode, resetMessageScrollGesture, prepareMessageNavigation, followTailAfterResize,
      captureReadingPosition, restoreReadingPosition,
      destroyMessageViewport,
    } = chatWorkspaceModule("PortalChatWorkspaceMessageViewport").createMessageViewport({
      els, messageInstanceSelector, messageNodeKey, messageViewportAtTail, root, state,
    });

    const {
      measureMessageFolds, updateMessageFoldDefaults, showMessageFoldDefaults, toggleMessageFold,
      destroyMessageFolds,
    } = chatWorkspaceModule("PortalChatWorkspaceMessageFolds").createMessageFolds({
      MESSAGE_FOLD_MIN_LINES, applyMessageFold, els, messageFoldChoices, messageFoldDefaults,
      messageRenderKey, messageViewportAtTail, messageViewportMeasurable, state, syncMessageScrollMode,
    });
    const markComposerInputActivity = (activity = {}) => {
      state.composerInputFocused = !!activity.focused;
      state.composerImeActive = !!activity.composing;
      if (activity.event?.type === "compositionend") resumeAttachmentRefs();
      updateControls();
    };

    const {
      refreshSlashCommandMenu, closeSlashCommandMenu, chooseSlashCommand, handleSlashCommandKey,
      scheduleMentionRender, closeMentionMenu, destroyMentionMenu, refreshMentionMenu, chooseMention,
      handleMentionKey,
    } = chatWorkspaceModule("PortalChatWorkspaceComposerMenus").createComposerMenus({
      bindMessageAvatars, composerMentionToken, currentController: () => controller, els, insertPlainText,
      isComposerImeActive, mentionMenuHtml, normalizeSlashCommands, options, setComposerDraftInput,
      slashCommandMatches, slashCommandMenuHtml, state,
      // Defined later in the Workspace.
      attachmentPreviewOptions: (...args) => attachmentPreviewOptions(...args),
      saveActiveDraft: (...args) => saveActiveDraft(...args),
      updateControls: (...args) => updateControls(...args),
    });

    const configuredHistoryScope = (composerState = state.composer) => {
      const optionScope = typeof options.historyScope === "function"
        ? options.historyScope()
        : options.historyScope;
      return String(optionScope || composerState?.history_scope || id);
    };
    const historyScope = () => configuredHistoryScope();

    const {
      captureWorkspaceDraft, saveActiveDraft, markDraftSaved, openDraftScope, clearActiveDraft, clearDraft,
      recoverSubmission, keepSubmissionDraft, forgetConfirmedSubmission, destroyComposerDrafts, clearDraftQuote,
    } = chatWorkspaceModule("PortalChatWorkspaceComposerDrafts").createComposerDrafts({
      composerSelectionSnapshot, createDraftStore, els, id, normalizeWorkspaceDraft, options,
      persistedDraftAttachments, refsPayload, serializeComposerInput, state, workspaceDraftHasContent,
      draftQuote: () => composerQuote(state.activeDraftScope),
    });

    const {
      attachmentPreviewOptions, renderAttachments, renderAttachmentTrayOnly, resumeAttachmentRefs, withoutAttachmentReconcile,
      setAttachments, updateAttachment, addFiles, addReference, uploadComposerAttachment, removeComposerAttachment,
      reconcileAttachmentsFromInput, discardComposerAttachments, releaseAttachmentPreviews, reportAttachmentError,
      destroyComposerAttachments,
    } = chatWorkspaceModule("PortalChatWorkspaceComposerAttachments").createComposerAttachments({
      composerAttachmentTokenOrder, composerSelectionSnapshot,
      createConversationSelectionReference, currentController: () => controller, els, historyScope,
      insertComposerAttachmentRef, isComposerImeActive, mediaPartPath, normalizeComposerAttachment, normalizeComposerAttachments, options,
      removeComposerAttachmentRef, renderComposerAttachmentTray, requireImageEditor, restoreComposerSelection,
      saveActiveDraft, state, syncComposerAttachmentRefs,
      // Made below: the undo takes back these attachments, so it comes after them.
      markComposerUndoAfterSnapshot: (...args) => markComposerUndoAfterSnapshot(...args),
      pushComposerUndoSnapshot: (...args) => pushComposerUndoSnapshot(...args),
      // Defined later in the Workspace.
      updateControls: (...args) => updateControls(...args),
    });

    const {
      composerSnapshot, composerMutationSignature, pushComposerUndoSnapshot, dropComposerUndoSnapshot,
      markComposerUndoAfterSnapshot, forgetComposerUndo, restoreComposerSnapshot, undoComposerMutation,
    } = chatWorkspaceModule("PortalChatWorkspaceComposerUndo").createComposerUndo({
      composerSelectionSnapshot, currentController: () => controller, discardComposerAttachments, els,
      normalizeComposerAttachments, options, refsPayload, renderAttachmentTrayOnly, renderAttachments,
      restoreComposerSelection, serializeComposerInput, state, withoutAttachmentReconcile,
    });

    const {
      revealMessage, cancelMessageNavigation, navigateUserMessage, inheritanceViewFor, composerQuote, renderComposerQuote, setQuote, clearQuote, messageQuoteTarget, toggleMessagePin, isMessagePinned, renderPinnedMessages, destroyMessageHistory, restoreQuote,
    } = chatWorkspaceModule("PortalChatWorkspaceMessageHistory").createMessageHistory({
      bindResourceChips, composerQuoteHtml, currentController: () => controller, els, historyScope, inheritanceCardHtml, prepareMessageNavigation,
      messageRenderKey, messageQuoteExcerpt, messageQuotable, messageRole, contractResidentId, messageViewportAtTail, options, state, syncMessageScrollMode, toggleMessageFold,
    });
    roundRail = chatWorkspaceModule("PortalChatWorkspaceRoundRail").create({
      root, viewport: els.messages, state, scope: historyScope, keyFor: messageRenderKey, roleFor: messageRole,
      reveal: revealMessage, loadOlder: () => options.onLoadOlder?.(controller),
      previewText: messagePreviewText,
      renderPreview: item => messagePreviewContent(item, {
        previewUrlForPath: state.messageRenderOptions.previewUrlForPath || options.previewUrlForPath,
      }),
      bindPreview: node => bindMessageReferences(node),
      releasePreview: releaseDeferredImages,
      revalidate: () => options.onRoundStatusRefresh?.(),
      scrollTo: top => {
        cancelMessageNavigation();
        prepareMessageNavigation();
        els.messages.scrollTop = Math.max(0, Math.min(top, els.messages.scrollHeight - els.messages.clientHeight));
        state.messageTailFollowIntent = messageViewportAtTail(els.messages);
        syncMessageScrollMode();
      },
    });

    const { applyComposerInputLayout, destroyComposerHeight } = chatWorkspaceModule("PortalChatWorkspaceComposerHeight")
      .createComposerHeight({
        composerResizeEnabled, els, followTailAfterResize, id, options, root, saveActiveDraft, state,
      });
    const { appendMessage, setMessages, setRuntime, redrawMessages, bindMessageReferences } = chatWorkspaceModule("PortalChatWorkspaceMessageDrawing")
      .createMessageDrawing({
        addFiles, bindAttachmentRefs, bindLinkPreview, bindMessageAvatars, bindResourceChips, bindResponseSourcePaths,
        contractResidentId, currentController: () => controller, currentConversationSearch: () => conversationSearch,
        els, familyWorkGroups, historyScope, inheritanceViewFor, measureMessageFolds, messageAfterKey,
        messageFoldDefaults, messageIdentity, messageInstanceKey, messageInstanceSelector, messageListHtml,
        messageRenderKey, messageRole, messageViewportMeasurable, normalizeMessageStream, openImagePreview, options,
        patchSubagentLive, preserveRuntimeDisclosureState, reconcileMessageList, rememberSubagentPlaces,
        requestWorkspacePreview, requireImageEditor, resetMessageScrollGesture,
        captureReadingPosition, restoreReadingPosition,
        restoreDraftScope: (...args) => restoreDraftScope(...args), revealFinishedSubagents, runtimeStreamHtml,
        showMessageFoldDefaults, state, syncHistory: (...args) => syncHistory(...args), syncMessageScrollMode,
        updateMessageFoldDefaults,
      });
    const { destroyMessageActions } = chatWorkspaceModule("PortalChatWorkspaceMessageActions").createMessageActions({
      bindMessageSubmenus, closeMessageSubmenus, consecutiveAgentGroups, currentController: () => controller, els,
      messageCopyText, messageRenderKey, messageRole, options, redrawMessages, residentHandoffCards,
      state, toggleMessageFold,
    });
    const historyPreviewUrl = () => state.messageRenderOptions?.previewUrlForPath || options.previewUrlForPath;
    const history = createInputHistory({
      // The host reads the person's inputs from the server (ListResidentInputHistory or
      // ListChatroomInputHistory); a Chat without that has no input history.
      loadPage: options.onLoadInputHistory ? async (scope, pageToken) => {
        const page = await options.onLoadInputHistory(scope, pageToken);
        if (!page) return null;
        return {
          items: (Array.isArray(page.messages) ? page.messages : [])
            .map(item => messageInputHistoryItem(item, { previewUrlForPath: historyPreviewUrl() })),
          next_page_token: page.next_page_token,
        };
      } : null,
      onError: error => options.onError?.(error),
      serializeDraft: input => serializeComposerInput(input, state.attachments, { mode: "draft" }),
      serializeDraftMeta: () => ({
        attachments: state.attachments.map(item => ({ ...item })),
      }),
      restoreDraft: (input, value, meta = null) => {
        state.attachments = normalizeComposerAttachments(meta && Array.isArray(meta.attachments) ? meta.attachments : []);
        setComposerDraftInput(input, value, state.attachments, attachmentPreviewOptions());
        renderAttachmentTrayOnly({ notify: true });
      },
    });
    // Keep the input history with the conversation shown: this person's inputs
    // are merged by send time, and when the Chat
    // shows a new input of theirs, from here or another browser, the history
    // reads the server's first page again.
    const ownInputMarks = new Map();
    const syncHistory = (scope = historyScope()) => {
      renderPinnedMessages();
      const scopeKey = String(scope || "");
      const viewer = String(window.PortalIdentity?.username?.() || "").trim().toLowerCase();
      const queued = normalizeWorkspaceQueue(state.composer?.queue).items
        .filter(item => workspaceQueueActionId(item) && Array.isArray(item.content_parts) && item.content_parts.length
          && (!item.author_id || String(item.author_id).trim().toLowerCase() === viewer))
        .map(item => messageInputHistoryItem(residentProtocolMessageToWorkspace({ ...item, role: "user" }), {
          previewUrlForPath: historyPreviewUrl(),
        }));
      history.setQueuedItems(scopeKey, queued.reverse());
      const ownInputs = (state.messages || []).filter(item => !item.local_delivery && messageAuthoredByViewer(item));
      const latest = ownInputs.length ? messageIdentity(ownInputs[ownInputs.length - 1]) : "";
      const previous = ownInputMarks.get(scopeKey);
      ownInputMarks.set(scopeKey, latest);
      if (previous !== undefined && previous !== latest) history.refresh(scopeKey);
      else history.prepare(scopeKey);
    };
    const canSubmit = () => {
      const uploading = state.attachments.some(item => item.uploading);
      const failed = state.attachments.some(item => item.error);
      const text = serializeComposerInput(els.input, state.attachments);
      const canSendByContract = state.composer.can_send !== false;
      const textRequiredByContract = state.composer.requires_text === true;
      const localSendBlocked = options.canSend && !options.canSend({
        text,
        attachments: state.attachments.slice(),
        refs: normalizeRefs(state.refs),
      });
      return !state.loading
        && !state.busy
        && !isComposerImeActive(els.input)
        && !uploading
        && !failed
        && canSendByContract
        && !(textRequiredByContract && !String(text || "").trim())
        && !localSendBlocked;
    };
    const setWorkspaceLoading = (message = "正在加载…") => {
      conversationSearch?.close();
      root.querySelector("[data-workspace-history-search]").disabled = true;
      saveActiveDraft({ immediate: true });
      state.loading = true;
      state.loadingMessage = String(message || "正在加载…");
      root.classList.add("is-workspace-loading");
      root.setAttribute("aria-busy", "true");
      for (const node of [els.body, els.composer, els.composerSplitter]) {
        if (!node) continue;
        node.inert = true;
        node.setAttribute("aria-hidden", "true");
      }
      if (els.loading) {
        els.loading.innerHTML = window.PortalUIPrimitives.asyncStateHtml({
          state: "loading",
          title: "",
          message: state.loadingMessage,
          icon: "loading",
          className: "portalWorkspaceLoadingState",
        });
        els.loading.hidden = false;
        window.PortalUIPrimitives?.mountIcons?.(els.loading);
      }
      updateControls();
    };
    const clearWorkspaceLoading = () => {
      root.querySelector("[data-workspace-history-search]").disabled = false;
      state.loading = false;
      state.loadingMessage = "";
      root.classList.remove("is-workspace-loading");
      root.removeAttribute("aria-busy");
      for (const node of [els.body, els.composer, els.composerSplitter]) {
        if (!node) continue;
        node.inert = false;
        node.removeAttribute("aria-hidden");
      }
      if (els.loading) {
        els.loading.hidden = true;
        els.loading.replaceChildren();
      }
      updateControls();
    };
    let stopPending = false;
    const updateControls = () => {
      if (els.input) {
        const disabled = state.composer.can_edit === false
          || (state.composer.can_send === false && state.composer.input_read_only === true);
        const editable = String(options.editable !== false && !disabled);
        if (els.input.getAttribute("contenteditable") !== editable) els.input.setAttribute("contenteditable", editable);
        els.input.setAttribute("aria-disabled", String(disabled));
        const placeholder = window.PortalI18n.t(disabled
          ? state.composer.disabled_reason || "当前对话暂不可发送"
          : state.composer.placeholder || "Ctrl/⌘ + Enter 发送");
        els.input.setAttribute("data-placeholder", placeholder);
        els.input.setAttribute("aria-label", disabled ? placeholder : COMPOSER_INPUT_LABEL);
        els.input.style.opacity = "";
        els.input.style.backgroundColor = disabled ? "color-mix(in srgb, var(--panel, #fff) 75%, var(--muted, #64748b) 25%)" : "";
        els.input.style.cursor = disabled ? "not-allowed" : "";
      }
      const uploading = state.attachments.some(item => item.uploading);
      const failed = state.attachments.some(item => item.error);
      const canStopByContract = !!state.composer.can_stop;
      if (els.send) {
        els.send.disabled = !canSubmit();
        els.send.title = state.composer.can_send === false ? state.composer.disabled_reason || window.PortalI18n.t("当前对话暂不可发送") : window.PortalI18n.t("发送");
      }
      if (els.stop) {
        els.stop.disabled = stopPending || (state.contract ? !canStopByContract : !(canStopByContract || (options.canStop && options.canStop())));
        els.stop.textContent = stopPending ? window.PortalI18n.t("正在停止…") : window.PortalI18n.t("Stop");
        els.stop.title = stopPending ? window.PortalI18n.t("已请求停止，等待当前任务确认") : window.PortalI18n.t("停止当前任务");
        els.stop.setAttribute("aria-label", els.stop.title);
      }
      if (els.status) {
        const transientStatus = state.busy
          ? window.PortalI18n.t(options.busyText || "发送中…")
          : uploading
            ? window.PortalI18n.t("附件上传中...")
            : failed
              ? window.PortalI18n.t("有附件上传失败")
              : "";
        renderSubtitle(transientStatus);
      }
      renderComposerQuote();
    };
    // Show the draft of a conversation in the composer.
    const restoreDraftScope = (scope, { force = false, focus = document.activeElement === els.input } = {}) => {
      const nextScope = String(scope || "").trim();
      if (!nextScope || !els.input) return false;
      if (!force && state.activeDraftScope === nextScope) return false;
      closeMentionMenu();
      const draft = openDraftScope(nextScope);
      state.restoringDraft = true;
      try {
        withoutAttachmentReconcile(() => {
          state.attachments = normalizeComposerAttachments(draft.attachments);
          state.refs = normalizeRefs(draft.refs);
          restoreQuote(draft.quote, nextScope);
          if (draft.input_height > 0) state.composerInputHeight = draft.input_height;
          setComposerDraftInput(els.input, draft.text, state.attachments, {
            ...attachmentPreviewOptions(),
            focus,
          });
          renderAttachmentTrayOnly({ notify: false });
          refreshSlashCommandMenu();
          controller.refreshRefs();
          applyComposerInputLayout();
          if (focus && draft.selection) restoreComposerSelection(els.input, draft.selection);
          updateControls();
        });
      } finally {
        state.restoringDraft = false;
      }
      markDraftSaved();
      return true;
    };
    const clearComposerInput = ({ notify = true, focus = true } = {}) => {
      const restoring = state.restoringDraft;
      state.restoringDraft = true;
      state.recoveredSubmission = null;
      try {
        setInputText(els.input, "", { focus });
        releaseAttachmentPreviews(state.attachments);
        state.attachments = [];
        forgetComposerUndo();
        renderAttachments({ notify });
        closeSlashCommandMenu();
        closeMentionMenu();
      } finally {
        state.restoringDraft = restoring;
      }
    };
    const patchComposerElement = (current, desired) => {
      if (!current || !desired) return;
      for (const attribute of [...current.attributes]) {
        if (attribute.name.endsWith("-bound") || attribute.name === "data-portal-icon-mounted") continue;
        if (!desired.hasAttribute(attribute.name)) current.removeAttribute(attribute.name);
      }
      for (const attribute of [...desired.attributes]) {
        current.setAttribute(attribute.name, attribute.value);
      }
      if (current.innerHTML !== desired.innerHTML) current.replaceChildren(...desired.cloneNode(true).childNodes);
    };
    const composerControlKey = node => {
      if (!node) return "";
      if (node.classList?.contains("refsWrap")) return "__refs__";
      return String(node.id || node.dataset?.workspaceComposerControl || "");
    };
    const patchComposerShell = (composerOptions = {}) => {
      const template = document.createElement("template");
      template.innerHTML = window.PortalI18n.html`<div>${workspaceComposerHtml(composerShellOptions(composerOptions))}</div>`;
      const desired = template.content.firstElementChild;
      if (!desired || !els.input) return false;

      const desiredInput = desired.querySelector(`#${CSS.escape(dom.inputId)}`);
      if (desiredInput) {
        for (const [name, value] of [
          ["data-placeholder", desiredInput.dataset.placeholder || ""],
          ["contenteditable", desiredInput.getAttribute("contenteditable") || "true"],
          ["role", desiredInput.getAttribute("role") || "textbox"],
          ["aria-multiline", desiredInput.getAttribute("aria-multiline") || "true"],
        ]) {
          // Reapplying contenteditable can disturb a native composition even
          // when a background update has not changed the editing capability.
          if (els.input.getAttribute(name) !== value) els.input.setAttribute(name, value);
        }
      }

      for (const position of ["before", "after"]) {
        const selector = `[data-workspace-composer-extension="${position}"]`;
        const current = composer.querySelector(selector);
        const next = desired.querySelector(selector);
        if (current && next && current.innerHTML !== next.innerHTML) current.innerHTML = next.innerHTML;
      }
      for (const selector of ["[data-workspace-queue-host]", "[data-workspace-composer-meta]"]) {
        const current = composer.querySelector(selector);
        const next = desired.querySelector(selector);
        if (current && next && current.innerHTML !== next.innerHTML) current.innerHTML = next.innerHTML;
      }

      const currentControls = composer.querySelector("[data-workspace-composer-controls]");
      const desiredControls = desired.querySelector("[data-workspace-composer-controls]");
      if (currentControls && desiredControls) {
        const currentByKey = new Map(
          [...currentControls.children].map(node => [composerControlKey(node), node]).filter(([key]) => key),
        );
        const retained = new Set();
        [...desiredControls.children].forEach((next, index) => {
          const key = composerControlKey(next);
          let current = currentByKey.get(key) || null;
          if (current && key === "__refs__") {
            retained.add(current);
          } else if (current) {
            patchComposerElement(current, next);
            retained.add(current);
          } else {
            current = next.cloneNode(true);
            retained.add(current);
          }
          const position = currentControls.children[index] || null;
          if (position !== current) currentControls.insertBefore(current, position);
        });
        [...currentControls.children].forEach(node => {
          if (retained.has(node)) return;
          if (node.classList.contains("refsWrap")) {
            refsControlBinding?.destroy();
            refsControlBinding = null;
          }
          node.remove();
        });
      }

      const currentSummary = composer.querySelector(`[data-refs-summary="${CSS.escape(refsScope)}"]`);
      const desiredSummary = desired.querySelector(`[data-refs-summary="${CSS.escape(refsScope)}"]`);
      if (!desiredSummary && currentSummary) currentSummary.remove();
      else if (desiredSummary && !currentSummary) {
        const after = composer.querySelector('[data-workspace-composer-extension="after"]');
        composer.insertBefore(desiredSummary.cloneNode(true), after || null);
      }
      window.PortalUIPrimitives?.mountIcons?.(composer);
      return true;
    };
    const renderComposerNow = (normalizedComposer, signature) => {
      state.composer = normalizedComposer;
      state.composerSignature = signature;
      const existingInput = els.input;
      const composerOptions = {
        placeholder: state.composer.placeholder,
        meta: state.composer.meta,
        metaHtml: state.composer.metaHtml || options.metaHtml || "",
        beforeComposerHtml: state.composer.beforeComposerHtml ?? options.beforeComposerHtml ?? "",
        afterComposerHtml: state.composer.afterComposerHtml || options.afterComposerHtml || "",
        send_label: state.composer.send_label,
        queue: state.composer.queue || null,
        can_attach: state.composer.can_attach,
        refs_enabled: state.composer.refs_enabled,
        can_edit: state.composer.can_edit,
        can_stop: state.composer.can_stop,
        requires_text: state.composer.requires_text,
        capabilities: state.composer.capabilities,
      };
      if (existingInput) {
        if (!patchComposerShell(composerOptions)) {
          throw new Error("PortalChatWorkspace failed to patch the mounted composer");
        }
      } else {
        renderComposerShell(composerOptions);
      }
      state.composerQueueSignature = JSON.stringify(state.composer.queue || null);
      Object.assign(els, {
        composer,
        input: root.querySelector(`#${CSS.escape(dom.inputId)}`),
        tray: root.querySelector(`#${CSS.escape(dom.trayId)}`),
        fileInput: root.querySelector(`#${CSS.escape(dom.fileInputId)}`),
        attach: root.querySelector(`#${CSS.escape(dom.attachId)}`),
        send: root.querySelector(`#${CSS.escape(dom.sendId)}`),
        stop: root.querySelector(`#${CSS.escape(dom.stopId)}`),
        auto: root.querySelector(`#${CSS.escape(dom.autoId)}`),
        slashCommands: root.querySelector("[data-composer-slash-command-host]"),
        mentions: root.querySelector("[data-composer-mention-host]"),
      });
      if (existingInput && els.input !== existingInput) {
        throw new Error("PortalChatWorkspace contract update replaced the composer input");
      }
      if (!existingInput) {
        state.composerInputFocused = false;
        state.composerImeActive = false;
      }
      bindComposer();
      bindAttachmentRefs(els.composer, {
        previewUrlForPath: options.previewUrlForPath,
      });
      renderAttachments();
      refreshSlashCommandMenu();
      controller.refreshRefs();
      refsControlBinding?.refresh?.();
      options.onComposerRendered?.(controller);
      updateControls();
    };
    const controller = {
      captureReadingPosition,
      restoreReadingPosition(position) {
        if (position) state.messageTailFollowIntent = position.followTail;
        syncMessageScrollMode();
        restoreReadingPosition(position);
      },
      root,
      els,
      state,
      setLoading(message) {
        setWorkspaceLoading(message);
      },
      clearLoading() {
        clearWorkspaceLoading();
      },
      isLoading: () => state.loading,
      addFiles,
      addReference,
      retryAttachment(id) {
        return uploadComposerAttachment(id);
      },
      attachments: () => state.attachments.slice(),
      messages: () => state.messages.slice(),
      roundNavigationTarget: key => roundRail.requestFor(key),
      toggleRoundFollow: key => roundRail.toggle(key),
      isRoundFollowed: key => roundRail.isFollowed(key),
      setRequestProgress: snapshot => roundRail.updateProgress(snapshot),
      setRoundRailPresented: value => roundRail.setPresented(value),
      cancelMessageNavigation,
      requestProgressDisconnected: () => roundRail.connectionLost(),
      setAttachments,
      setTitle(title) {
        const node = root.querySelector(".portalWorkspaceHead .paneTitle");
        if (node) { node.textContent = workspaceTitleText(title); node.title = node.textContent; }
      },
      setSubtitle(subtitle, parts = []) {
        state.statusNotice = "";
        state.subtitle = String(subtitle || "");
        state.subtitleParts = normalizeWorkspaceSubtitleParts(parts);
        renderSubtitle();
      },
      setStopPending(value) { stopPending = Boolean(value); updateControls(); },
      setComposer(nextComposer = {}) {
        if (!state.contract) {
          throw new Error("PortalChatWorkspace composer requires a Chat Workspace contract");
        }
        const rawNext = nextComposer || {};
        const { force_render: _forceRenderSnake, forceRender: _forceRenderCamel, ...next } = { ...rawNext };
        const defaultSendLabel = String(options.send_label || "").trim();
        const normalizedComposer = {
          ...next,
          can_attach: next.can_attach !== false,
          refs_enabled: next.refs_enabled !== false,
          can_edit: next.can_edit !== false,
          can_stop: !!next.can_stop || !!next.canStop,
          can_auto: next.can_auto !== false && next.canAuto !== false,
          requires_text: next.requires_text === true,
          send_label: String(next.send_label ?? defaultSendLabel).trim(),
          capabilities: Array.isArray(next.capabilities) ? next.capabilities.map(item => String(item || "").trim()).filter(Boolean) : [],
          slash_commands: normalizeSlashCommands(next.slash_commands || options.slash_commands),
        };
        const nextDraftScope = configuredHistoryScope(normalizedComposer).trim() || id;
        const draftScopeChanged = state.activeDraftScope !== nextDraftScope;
        if (draftScopeChanged && state.activeDraftScope) saveActiveDraft({ immediate: true });
        const signature = JSON.stringify({
          placeholder: normalizedComposer.placeholder || "",
          meta: normalizedComposer.meta || "",
          can_attach: normalizedComposer.can_attach,
          refs_enabled: normalizedComposer.refs_enabled,
          can_edit: normalizedComposer.can_edit,
          can_stop: normalizedComposer.can_stop,
          can_auto: normalizedComposer.can_auto,
          requires_text: normalizedComposer.requires_text,
          capabilities: normalizedComposer.capabilities,
          runtime_settings: normalizedComposer.runtime_settings || null,
          runtime_backend: normalizedComposer.runtime_backend || "",
          runtime_resident_id: contractResidentId(),
          metaHtml: normalizedComposer.metaHtml || options.metaHtml || "",
          beforeComposerHtml: normalizedComposer.beforeComposerHtml ?? options.beforeComposerHtml ?? "",
          afterComposerHtml: normalizedComposer.afterComposerHtml || options.afterComposerHtml || "",
          send_label: normalizedComposer.send_label,
          slash_commands: normalizedComposer.slash_commands,
          queue: JSON.stringify(normalizedComposer.queue || null),
        });
        state.composer = normalizedComposer;
        renderSubtitle();
        syncHistory();
        if (signature === state.composerSignature) {
          if (draftScopeChanged) restoreDraftScope(nextDraftScope, { force: true });
          updateControls();
          return;
        }
        renderComposerNow(normalizedComposer, signature);
        if (draftScopeChanged) restoreDraftScope(nextDraftScope, { force: true });
        updateControls();
      },
      updateAttachment,
      refs: () => normalizeRefs(state.refs),
      setRefs(refs) {
        state.refs = normalizeRefs(refs);
        renderRefsSummary(els.composer, { scope: refsScope, selection: state.refs, contextOptions: contextOptions() });
        saveActiveDraft();
      },
      payload() {
        const nextScope = historyScope();
        if (nextScope && state.activeDraftScope !== nextScope) restoreDraftScope(nextScope, { force: true });
        reconcileAttachmentsFromInput();
        return {
          ...serializeComposerPayload(els.input, state.attachments),
          attachments: state.attachments.filter(item => !item.uploading && !item.error),
          refs: normalizeRefs(state.refs),
        };
      },
      refreshRefs() {
        const bindingOptions = {
          scope: refsScope,
          contextOptions: contextOptions(),
          catalogStatus: refsCatalog.status,
          onLoad: loadRefsCatalog,
          getSelection: () => state.refs,
          setSelection: refs => { state.refs = normalizeRefs(refs); },
          getCollapsed: () => state.refsCollapsed,
          setCollapsed: collapsed => { state.refsCollapsed = collapsed || {}; },
          onChange: refs => {
            saveActiveDraft();
            options.onRefsChange?.(refs, controller);
          },
        };
        refsControlBinding = refsControlBinding || bindRefsControl(els.composer, bindingOptions);
        refsControlBinding?.update(bindingOptions).refresh();
      },
      clear(clearOptions = {}) {
        const preserveDraft = clearOptions.clearDraft === false;
        if (preserveDraft) saveActiveDraft({ immediate: true });
        clearComposerInput({ notify: !preserveDraft });
        if (!preserveDraft) clearActiveDraft();
        else markDraftSaved();
      },
      inputText() {
        return serializeComposerInput(els.input, state.attachments, { mode: "plain" });
      },
      draftText() {
        reconcileAttachmentsFromInput();
        return serializeComposerInput(els.input, state.attachments, { mode: "draft" });
      },
      setInputText(value) {
        state.recoveredSubmission = null;
        setInputText(els.input, value || "");
        refreshSlashCommandMenu();
        updateControls();
      },
      setDraftText(value, attachments = null) {
        state.recoveredSubmission = null;
        withoutAttachmentReconcile(() => {
          if (attachments !== null) state.attachments = normalizeComposerAttachments(attachments);
          setComposerDraftInput(els.input, value || "", state.attachments, attachmentPreviewOptions());
          renderAttachments({ notify: true });
          refreshSlashCommandMenu();
        });
        updateControls();
        saveActiveDraft();
      },
      draftScope() {
        return state.activeDraftScope || historyScope();
      },
      saveDraft(saveOptions = {}) {
        saveActiveDraft({ immediate: saveOptions.immediate !== false });
      },
      restoreDraft(scope = historyScope(), restoreOptions = {}) {
        return restoreDraftScope(scope, { force: restoreOptions.force !== false });
      },
      clearDraft(scope = state.activeDraftScope || historyScope(), expected = null) {
        return clearDraft(scope, expected);
      },
      confirmSubmittedMessages(messageIds, scope = state.activeDraftScope || historyScope()) {
        if (!forgetConfirmedSubmission(messageIds, scope)) return;
        // Clear only this unedited recovery, leaving a newer shared draft intact.
        clearComposerInput({ focus: false });
        state.refs = normalizeRefs({});
        restoreQuote(null, scope);
        controller.refreshRefs();
        markDraftSaved();
      },
      quote: composerQuote,
      clearDraftQuote,
      messageQuoteTarget,
      toggleMessagePin,
      isMessagePinned,
      setQuote,
      // Drops a conversation's quote; given a message ID, only while it still quotes that message.
      clearQuote,
      // Shows a message of this conversation, loading earlier history until it is there.
      revealMessage,
      async submit(send, submitOptions = {}) {
        if (typeof send !== "function") throw new Error("workspace.submit requires a send function");
        const nextScope = historyScope();
        if (nextScope && state.activeDraftScope !== nextScope) restoreDraftScope(nextScope, { force: true });
        const scope = state.activeDraftScope || historyScope();
        const sequence = ++state.submissionSequence;
        const snapshot = composerSnapshot();
        const draftSnapshot = captureWorkspaceDraft();
        const payload = submitOptions.payload && typeof submitOptions.payload === "object"
          ? submitOptions.payload
          : controller.payload();
        const refsSnapshot = refsPayload(payload.refs || state.refs);
        const historyText = String(submitOptions.historyText ?? payload.plainText ?? payload.text ?? "").trim();
        const historyDraftText = String(draftSnapshot.text || historyText).trim();
        const context = {
          scope,
          sequence,
          payload,
          refs: refsSnapshot,
          snapshot,
          workspace: controller,
          messageIdentity: submitOptions.messageIdentity || newMessageIdentity(),
          submittedAt: new Date().toISOString(),
        };
        const optimistic = submitOptions.optimistic === true;
        if (submitOptions.clear !== false) controller.clear();
        if (optimistic && submitOptions.clear !== false) {
          state.refs = normalizeRefs({});
          controller.refreshRefs();
          controller.clearQuote({ scope });
          clearActiveDraft();
        }
        const submissionComposerSignature = () => JSON.stringify([
          composerMutationSignature(), composerQuote(state.activeDraftScope),
        ]);
        const submittedSignature = submissionComposerSignature();
        if (!optimistic && submitOptions.busy !== false) controller.setBusy(true);
        if (optimistic && submitOptions.focus !== false) els.input?.focus?.();
        let committed = false;
        const accept = () => {
          if (!optimistic && submitOptions.clearRefsOnSuccess && state.activeDraftScope === scope) {
            const refsUnchanged = JSON.stringify(refsPayload(state.refs)) === JSON.stringify(refsSnapshot);
            if (refsUnchanged) {
              state.refs = normalizeRefs({});
              controller.refreshRefs();
            }
            saveActiveDraft({ immediate: true });
          }
        };
        try {
          const result = await send(payload, context);
          committed = true;
          context.result = result;
          accept();
          if (submitOptions.rememberHistory !== false && historyDraftText) {
            history.remember(scope, {
              // A conversation that names the message itself (a Chatroom) gives its ID back.
              id: submitOptions.sentMessageId?.(result) || context.messageIdentity,
              created_at: context.submittedAt,
              text: historyDraftText,
              meta: { attachments: draftSnapshot.attachments },
            });
          }
          await submitOptions.onSuccess?.(result, context);
          return result;
        } catch (error) {
          context.error = error;
          const sameScope = state.activeDraftScope === scope;
          const composerUntouched = submissionComposerSignature() === submittedSignature;
          if (!committed && !optimistic && submitOptions.clear !== false && sameScope && composerUntouched && state.submissionSequence === sequence) {
            restoreComposerSnapshot(snapshot);
            state.refs = normalizeRefs(refsSnapshot);
            controller.refreshRefs();
            recoverSubmission(context.messageIdentity);
          } else if (!committed && !optimistic && submitOptions.clear !== false && !sameScope) {
            keepSubmissionDraft(scope, draftSnapshot, context.messageIdentity);
          }
          if (!committed) await submitOptions.onRollback?.(error, context);
          else await submitOptions.onSuccessError?.(error, context);
          throw error;
        } finally {
          if (!optimistic && submitOptions.busy !== false && state.submissionSequence === sequence) controller.setBusy(false);
          if (!optimistic && submitOptions.focus !== false && state.activeDraftScope === scope) els.input?.focus?.();
        }
      },
      setBusy(value) {
        state.busy = !!value;
        updateControls();
      },
      updateControls,
      setStatus(text) {
        state.subtitle = String(text || "");
        state.statusNotice = state.subtitle;
        state.subtitleParts = [];
        renderSubtitle();
      },
      followLatest() {
        state.messageTailFollowIntent = true;
        syncMessageScrollMode();
        if (messageViewportMeasurable()) {
          els.messages.scrollTop = els.messages.scrollHeight;
        }
      },
      appendMessage,
      setMessages,
      setRuntime,
      applyUpdate(update, renderOptions = {}) {
        if (!update || typeof update !== "object") return false;
        const workspaceKey = String(update.workspace_key || "");
        const contractKey = String(state.contract?.workspace_key || "");
        if (workspaceKey && contractKey && workspaceKey !== contractKey) return false;
        const revision = String(update.revision || update.content_signature || "");
        if (revision && revision === state.updateRevision && update.force !== true) return false;
        if (update.contract && typeof update.contract === "object") {
          controller.applyContract(update.contract, renderOptions);
        } else {
          if (update.composer && typeof update.composer === "object") controller.setComposer({ ...state.composer, ...update.composer });
          const runtime = update.runtime && typeof update.runtime === "object" ? update.runtime : {};
          const incoming = Array.isArray(update.messages) ? update.messages : [];
          if (Array.isArray(update.messages) || update.reset === true || update.mode === "reset") {
            const messages = update.reset === true || update.mode === "reset"
              ? incoming
              : [...state.messages, ...incoming];
            controller.setMessages(messages, {
              ...renderOptions,
              runtimeDetails: Array.isArray(runtime.details) ? runtime.details : state.runtimeDetails,
              runtimeLive: runtime.live === undefined ? state.runtimeLive : !!runtime.live,
              runtimePhase: runtime.phase === undefined ? state.runtimePhase : String(runtime.phase || ""),
            });
          } else if (update.runtime && typeof update.runtime === "object") {
            controller.setRuntime(
              Array.isArray(runtime.details) ? runtime.details : state.runtimeDetails,
              runtime.live === undefined ? state.runtimeLive : !!runtime.live,
              {
                ...renderOptions,
                runtimePhase: runtime.phase === undefined ? state.runtimePhase : String(runtime.phase || ""),
              },
            );
          }
        }
        state.updateRevision = revision;
        return true;
      },
      quotaSubmitted,
      applyContract(contract, renderOptions = {}) {
        if (!contract || typeof contract !== "object") return;
        state.contract = contract;
        followContractResident();
        const runtime = contract.runtime && typeof contract.runtime === "object" ? contract.runtime : {};
        const rendering = contract.rendering && typeof contract.rendering === "object" ? contract.rendering : {};
        const composerCfg = contract.composer && typeof contract.composer === "object" ? { ...contract.composer } : {};
        if (!Array.isArray(composerCfg.capabilities) && Array.isArray(contract.capabilities)) {
          composerCfg.capabilities = contract.capabilities;
        }
        const header = contract.header && typeof contract.header === "object" ? contract.header : {};
        controller.setTitle(contract.title || options.title || "Chat Workspace");
        controller.setSubtitle(
          contract.subtitle || composerCfg.meta || options.subtitle || "",
          header.subtitle_parts || [],
        );
        controller.setComposer(composerCfg);
        controller.setMessages(Array.isArray(contract.messages) ? contract.messages : [], {
          ...renderOptions,
          runtimeDetails: Array.isArray(runtime.details) ? runtime.details : [],
          runtimeLive: !!runtime.live,
          runtimePhase: String(runtime.phase || ""),
          emptyText: window.PortalI18n.t(rendering.empty_text || renderOptions.emptyText || options.emptyText || "暂无对话。"),
          userName: rendering.user_name || renderOptions.userName || options.userName,
          assistantName: rendering.assistant_name || renderOptions.assistantName || options.assistantName || "Agent",
          history: contract.history && typeof contract.history === "object" ? contract.history : {},
          inheritance: contract.inheritance && typeof contract.inheritance === "object" ? contract.inheritance : null,
          autoCollapseAgentGroups: rendering.auto_collapse_agent_groups === undefined
            ? renderOptions.autoCollapseAgentGroups
            : !!rendering.auto_collapse_agent_groups,
        });
        clearWorkspaceLoading();
        roundRail.updateProgress(contract.request_progress);
        updateControls();
        options.onContractApplied?.(contract, controller);
      },
      // The host is changing the Resident; the runtime controls wait for its contract.
      releaseResidentRuntime() {
        releaseRuntimeTarget();
      },
      destroy() {
        destroyRuntimeControls();
        conversationSearch?.destroy();
        roundRail?.destroy();
        refsCatalog.disposed = true;
        destroyMentionMenu();
        destroyComposerDrafts();
        destroyComposerAttachments();
        refsControlBinding?.destroy();
        refsControlBinding = null;
        destroyMessageViewport();
        destroyMessageActions();
        destroyMessageFolds();
        destroyMessageHistory();
        destroyComposerHeight();
        if (root.__portalChatWorkspaceController === controller) {
          delete root.__portalChatWorkspaceController;
        }
      },
    };
    const bindComposer = () => {
      bindWorkspaceComposer({
        input: els.input,
        sendButton: els.send,
        stopButton: els.stop,
        attachButton: els.attach,
        fileInput: els.fileInput,
        historyScope,
        history,
        onNavigateUserMessage: navigateUserMessage,
        canSend: canSubmit,
        onSend: () => {
          const payload = controller.payload();
          options.onSend?.(payload, controller);
        },
        onStop: () => options.onStop?.(controller),
        onFiles: files => addFiles(files).catch(reportAttachmentError),
        onMoveAttachment: (token, event) => {
          const moved = moveComposerAttachmentRef(els.input, token, event);
          if (moved) {
            reconcileAttachmentsFromInput({ notify: true });
            options.onInput?.(controller.payload(), controller);
          }
          return moved;
        },
        onBeforeManualTextPaste: () => pushComposerUndoSnapshot(),
        onCancelManualTextPaste: frame => dropComposerUndoSnapshot(frame),
        onAfterManualTextPaste: frame => markComposerUndoAfterSnapshot(frame),
        onUndo: () => undoComposerMutation(),
        onBeforeKeydown: event => handleSlashCommandKey(event) || handleMentionKey(event),
        onInputActivityChange: markComposerInputActivity,
        onInput: (_event, meta = {}) => {
          state.recoveredSubmission = null;
          const recalled = meta?.source === "history";
          if (!recalled) history.reset(historyScope());
          reconcileAttachmentsFromInput({ notify: true });
          if (recalled) {
            // A recalled input is not being typed: its "/" or "@" opens no
            // menu, so the next Arrow key goes on through the history.
            closeSlashCommandMenu();
            closeMentionMenu();
          } else {
            refreshSlashCommandMenu();
            refreshMentionMenu();
          }
          updateControls();
          saveActiveDraft();
          options.onInput?.(controller.payload(), controller);
        },
      });
      bindComposerAttachmentActions(els.composer, {
        onRetry: id => uploadComposerAttachment(id).catch(reportAttachmentError),
        onRemove: removeComposerAttachment,
      });
      controller.refreshRefs();
      bindWorkspaceQueue(els.composer, {
        onInject: id => options.onQueueInject?.(id, controller),
        onDelete: id => options.onQueueDelete?.(id, controller),
        onClear: () => options.onQueueClear?.(controller),
        onMergeAll: () => options.onQueueMergeAll?.(controller),
        onMailbox: () => options.onQueueMailbox?.(controller),
      });
      if (els.mentions && els.mentions.dataset.workspaceMentionsBound !== "1") {
        els.mentions.dataset.workspaceMentionsBound = "1";
        // Choosing keeps the caret in the input.
        els.mentions.addEventListener("mousedown", event => {
          if (event.target.closest("[data-portal-mention-index]")) event.preventDefault();
        });
        els.mentions.addEventListener("click", event => {
          const button = event.target.closest("[data-portal-mention-index]");
          if (button) chooseMention(Number(button.dataset.portalMentionIndex));
        });
      }
      if (els.input && typeof options.mentionCandidates === "function" && els.input.dataset.workspaceMentionBlurBound !== "1") {
        els.input.dataset.workspaceMentionBlurBound = "1";
        // Copying a labelled mention must preserve its target when pasted elsewhere.
        const copyMentions = event => {
          const selection = window.getSelection();
          if (!event.clipboardData || !selection?.rangeCount || selection.isCollapsed) return;
          const range = selection.getRangeAt(0);
          if (!els.input.contains(range.commonAncestorContainer)) return;
          const fragment = document.createElement("div");
          fragment.append(range.cloneContents());
          if (!fragment.querySelector("[data-mention-value]")) return;
          event.preventDefault();
          event.clipboardData.setData("text/plain", serializeComposerInput(fragment, state.attachments, { mode: "draft" }));
          if (event.type === "cut") {
            range.deleteContents();
            els.input.dispatchEvent(new Event("input", { bubbles: true }));
          }
        };
        els.input.addEventListener("copy", copyMentions);
        els.input.addEventListener("cut", copyMentions);
        els.input.addEventListener("blur", () => closeMentionMenu());
        els.input.addEventListener("compositionend", () => {
          refreshMentionMenu();
          scheduleMentionRender();
        });
      }
      if (els.slashCommands && els.slashCommands.dataset.workspaceSlashCommandsBound !== "1") {
        els.slashCommands.dataset.workspaceSlashCommandsBound = "1";
        els.slashCommands.addEventListener("mousedown", event => {
          if (event.target.closest("[data-portal-slash-command]")) event.preventDefault();
        });
        els.slashCommands.addEventListener("click", event => {
          const button = event.target.closest("[data-portal-slash-command]");
          if (!button) return;
          chooseSlashCommand(button.dataset.portalSlashCommand || "");
        });
      }
      bindRuntimeButton();
      if (els.auto && els.auto.dataset.workspaceAutoBound !== "1") {
        els.auto.dataset.workspaceAutoBound = "1";
        els.auto.addEventListener("click", () => options.onAuto?.(controller));
      }
    };
    conversationSearch = createConversationSearch({
      root, scope: historyScope, messages: () => state.messages,
      onResults: items => roundRail.setSearch(items),
      cancelReveal: cancelMessageNavigation,
      rendering: () => ({ ...options, ...state.messageRenderOptions }),
      search: options.onSearchMessages,
      canLoadOlder: () => !!options.onLoadOlder && !!state.messageRenderOptions?.history?.can_load_older,
      loadOlder: () => options.onLoadOlder?.(controller),
      reveal: key => controller.revealMessage(key),
    });
    updateControls();
    root.__portalChatWorkspaceController = controller;
    if (options.contract && typeof options.contract === "object") {
      controller.applyContract(options.contract, options.renderOptions || {});
    }
    return controller;
  }

  function normalizeResidentTarget(value = {}) {
    const target = value && typeof value === "object" ? value : {};
    const residentId = String(target.resident_id || "").trim();
    return Object.freeze({
      resident_id: residentId,
      lineage_id: String(target.lineage_id || "").trim(),
      lineage_resident_id: String(target.lineage_resident_id || "").trim(),
      title: String(target.title || target.name || "").trim(),
      backend: String(target.backend || "").trim(),
    });
  }

  function residentSessionScope(value = {}) {
    const target = normalizeResidentTarget(value);
    return target.resident_id ? `resident-session:${target.resident_id}` : "resident-session:none";
  }

  // A time inside a message reads like the message's own: local and compact.
  function footerTime(value) {
    return window.PortalUI?.formatDateTime?.(value, { style: "compact" }) || String(value || "");
  }

  // The record of a message a Family sent another Resident in its name: in the
  // facade's Conversation it stays one line and opens on demand.
  function outwardToResidents(item) {
    const recipients = (Array.isArray(item?.recipients) ? item.recipients : []).filter(recipient => recipient?.id);
    return messageRole(item) !== "human" && recipients.length > 0 && recipients.every(recipient => recipient.kind === "resident");
  }

  class ResidentChatPanel {
    constructor(options = {}) {
      const hostOptions = Object.fromEntries([
        "root", "id", "panelId", "target", "autoLoad", "title", "emptyText", "placeholder",
        "draftOwner", "historyLimit", "residentFeatures", "pendingHistoryScope",
        "resolveResident", "resolveBeforeSend", "resolveBeforeSettings", "resourceProjectContext", "initialContext", "submissionContext", "onDetail", "onAcknowledgement", "emit",
        "onSent", "onRollback", "onError", "onForkCreated", "conversationView", "onDisplayAction", "onWatchboardAction", "onInteractionChange",
      ].filter(key => Object.prototype.hasOwnProperty.call(options, key)).map(key => [key, options[key]]));
      this.options = hostOptions;
      this.displayActions = window.PortalChatDisplayActions.create({residentId: () => this.target().resident_id, onOpen: action => this.options.onDisplayAction?.(action)});
      this.initialContext = null;
      this.selectionController = null;
      this.selectionRoot = null;
      this.actionInFlight = false;
      this.preparingResident = false;
      this.targetRevision = 0;
      this.detail = null;
      this.residentProjection = null;
      this.protocol = null;
      this.pendingProtocol = null;
      this.pendingSnapshot = null;
      this.unsubscribeProjection = null;
      this.pendingTurnSubmissions = new Map();
      this.withdrawnEdits = new Set();
      this.stopRequest = null;
      this.conversationResetInFlight = false;
      this.conversationResetSuppressSnapshots = false;
      this.conversationResetScope = "";
      this.surfaceRevision = 0;
      this.surfaceTarget = null;
      this.projectContext = null;
      this.selectedProjectId = "";
      this.workspace = new ResidentChatWorkspace({
        ...hostOptions,
        onFamilyStatus: button => this.openFamilyStatus(button),
        onMenu: () => this.openMenu().catch(error => this.reportError(error)),
        target: normalizeResidentTarget(options.target || options),
        onSend: (payload, _workspace, submitOptions) => this.send(payload, submitOptions).catch(error => this.reportError(error)),
        onStop: () => this.stop().catch(error => this.reportError(error)),
        onRefresh: () => this.reload().catch(error => this.reportError(error)),
        onLoadOlder: () => this.loadOlder(),
        onRoundStatusRefresh: () => this.protocol?.load({ force: true }),
        onLoadInputHistory: (scope, pageToken) => this.loadInputHistory(scope, pageToken),
        onLoadInheritedContext: () => window.PortalResidentService.inheritedContext(this.target().resident_id),
        onQueueInject: id => this.queueAction("injectInput", id),
        onQueueDelete: id => this.queueAction("cancelInput", id, { withdraw: true }),
        onQueueClear: () => this.clearQueue(),
        onQueueMergeAll: () => this.mergeQueue(),
        onQueueMailbox: () => this.openQueueMailbox(),
        onCompact: () => this.runAction(() => this.send({ text: "/compact", refs: [], attachments: [] }, { clear: false, focus: false, rememberHistory: false })),
        onResetContext: () => this.resetContext(),
        onForward: items => openResidentForwardDialog(items, {
          preferredLineageId: this.target().lineage_id,
          loadTargets: query => window.PortalResidentService.forwardTargets(query),
          loadChatrooms: () => window.PortalResidentService.forwardChatrooms(),
          submit: body => window.PortalResidentService.forward({ ...body, source_resident_id: this.target().resident_id }),
          onSuccess: () => this.workspace.clearForwardSelection(),
        }),
        attachmentUploadContext: controller => ({ resident_id: controller.target().resident_id }),
        previewUrlForPath: path => window.PortalFileLinks.imagePreviewUrl(path),
        renderMarkdown: (text, renderOptions) => window.MD?.render?.(text, renderOptions) || escapeHtml(text).replace(/\n/g, window.PortalI18n.markup("<br>")),
        renderMessageBody: (item, context) => this.displayActions.render(item, context)
          ?? this.conversationView()?.renderMessageBody?.(item, context)
          ?? residentMessageBody(item, context),
        pinMessages: true,
        renderMessageFooter: residentMessageFooter,
        renderAfterMessage: residentMessageAfter,
        formatTime: value => window.PortalUI?.formatDateTime?.(value, { style: "compact" }) || String(value || ""),
        enableLinkPreview: true,
        enableWithdrawnEdit: true,
        handoffInputStates: () => this.snapshot()?.input_states || [],
        showMessageActions: item => !item.local_delivery && this.conversationView()?.messageActions !== false,
        renderMessageMenuItems: item => (messageQuotable(item) && this.target().resident_id
          ? window.PortalI18n.markup('<button type="button" data-portal-message-action="quote">引用回复</button>')
          : "") + (messageRole(item) === "human" && this.target().resident_id
          && this.detail?.backend_capabilities?.portal_fork === true && this.detail?.allows?.ForkResident === true
          ? window.PortalI18n.markup('<button type="button" data-portal-message-action="fork-current">在当前 Lineage 中创建分支</button><button type="button" data-portal-message-action="fork-other">在其他 Lineage 中创建分支…</button>')
          : "") + familyReassignMenuItems(item, this.familyStatusFamily),
        onMessageAction: ({ action, key, item, button }) => (action === "submission-retry"
          ? window.PortalResidentProtocol.retrySubmission(this.target().resident_id, key).catch(error => this.reportError(error))
          : action === "submission-dismiss"
          ? window.PortalResidentProtocol.dismissSubmission(this.target().resident_id, key)
          : action === "submission-check"
          ? window.PortalResidentProtocol.checkSubmissions(this.target().resident_id)
          : action === "family-reassign"
          ? this.reassignFamilyRequest(item, String(button?.dataset.familyMember || ""))
          : action === "family-request-correct"
          ? this.correctFamilyRoute(item)
          : action === "family-recovery-choose"
          ? this.chooseFamilyRecovery(item, String(button?.dataset.recoveryRequest || ""))
          : action === "family-recovery-view"
          ? this.workspace.revealMessage(item?.family_status?.original_message_id)
          : FAMILY_REQUEST_ACTIONS[action]
          ? this.familyRequestAction(action, item)
          : this.messageAction(action, key)),
        onMessagesRendered: (root, _controller, _workspace, incremental = false) => {
          this.bindMessageSelection(root);
          this.familyReplyControls?.render();
          if (!incremental) this.questions?.render(this.snapshot() || {});
          this.readObserver?.schedule();
          this.conversationView()?.onMessagesRendered?.(root, this);
        },
        onSubagentFinished: run => this.noticeSubagentFinished(run),
      }).mount();
      this.workspace.root?.addEventListener("click", event => this.onSubagentClick(event));
      this.openDisplayAction = event => { void this.displayActions.open(event).catch(error => this.reportError(error)); };
      this.workspace.root?.addEventListener("click", this.openDisplayAction);
      this.questions = new ResidentQuestionCards(this);
      this.readObserver = new ResidentReadObserver(this);
      if (options.autoLoad !== false && this.workspace.target().resident_id) {
        // Initial load failures already have a local, non-editable Panel state.
        // Restoring Editors must not turn that same failure into global toasts.
        this.setResident(this.workspace.target(), { load: true }).catch(() => {});
      }
    }

    reportError(error) {
      if (error?.localSubmission) return;
      if (this.options.onError) this.options.onError(error, this);
      else window.PortalUI?.toast?.(error?.message || String(error), "error");
    }

    reportBackgroundSyncError(error) {
      if (this.rejectUnavailableTarget(error)) return;
      if (window.PortalResidentProtocol.isTransientSyncError(error)) return;
      this.reportError(error);
    }

    bindMessageSelection(root) {
      if (this.selectionRoot === root) return;
      this.selectionController?.destroy();
      this.selectionRoot = root;
      this.selectionController = createMessageSelectionController({
        root,
        onAdd: selection => {
          if (!this.workspace.addReference(selection)) throw new Error("无法添加对话选段");
          this.workspace.element("input")?.focus();
        },
        onError: error => this.reportError(error),
      });
    }

    async runAction(callback) {
      if (this.actionInFlight) return null;
      this.actionInFlight = true;
      this.syncActions();
      try {
        return await callback();
      } catch (error) {
        this.reportError(error);
        return null;
      } finally {
        this.actionInFlight = false;
        this.syncActions();
      }
    }

    syncActions() {
      this.workspace.root?.querySelectorAll(".familyRequestAction").forEach(button => {
        button.disabled = this.actionInFlight || button.dataset.actionUnavailable === "true";
      });
      const board = this.detail?.watchboard_capabilities;
      const boardButton = this.extensionContainer?.querySelector("[data-watchboard-action]");
      if (boardButton) {
        boardButton.disabled = this.actionInFlight || !(board?.installed ? board.can_remove : board?.can_install);
      }
      const composer = this.detail?.chat_workspace?.composer || {};
      if (composer.queue) {
        const queue = normalizeWorkspaceQueue(composer.queue);
        const actionInFlight = this.actionInFlight || queue.actionInFlight;
        // The contract already applied the queue. Only a local action changing
        // its busy state needs another composer update during streaming.
        if (actionInFlight !== normalizeWorkspaceQueue(this.workspace.state.composer.queue).actionInFlight) {
          this.workspace.setComposer({
            ...this.workspace.state.composer,
            queue: { ...queue, action_in_flight: actionInFlight },
          });
        }
      }
      const workState = this.snapshot()?.state?.work_state;
      const active = !!this.target().resident_id;
      this.workspace.root?.toggleAttribute("data-subagent-stop", this.canStopSubagents());
      this.workspace.root?.toggleAttribute("data-subagent-steer", this.canSteerSubagents());
      this.workspace.setResidentActionVisibility(residentSessionActions({
        active,
        runtimeCapabilities: this.detail?.backend_capabilities?.runtime_capabilities,
        compactBusy: this.actionInFlight || composer.can_send === false,
        resetContext: active,
        resetContextDisabled: this.actionInFlight || ["running", "queued", "stopping"].includes(workState),
      }));
    }

    renderExtensions(container = this.extensionContainer) {
      const menu = container;
      this.extensionContainer = container;
      if (!menu || menu.dataset.residentId !== this.target().resident_id) return;
      if (this.detail?.binding_state === "unbound") {
        menu.innerHTML = window.PortalI18n.markup('<div class="paneNote" role="status">发送第一条消息后可配置会话扩展。</div>');
        return;
      }
      menu.replaceChildren();
      const board = this.detail?.watchboard_capabilities;
      if (this.options.residentFeatures?.watchboard && board && this.options.onWatchboardAction) {
        const action = board.installed ? "remove" : "add";
        const allowed = action === "remove" ? board.can_remove : board.can_install;
        const button = document.createElement("button");
        button.type = "button";
        button.className = "portalButton";
        button.dataset.watchboardAction = action;
        button.textContent = board.installed ? window.PortalI18n.t("移除 Watchboard") : window.PortalI18n.t("安装 Watchboard");
        button.disabled = this.actionInFlight || !allowed;
        const residentId = this.target().resident_id;
        button.addEventListener("click", () => this.runAction(() =>
          this.target().resident_id === residentId ? this.options.onWatchboardAction(action, residentId) : undefined));
        menu.append(button);
      }
      menu.hidden = !menu.childElementCount;
    }

    queueAction(command, messageId, { withdraw = false } = {}) {
      const target = this.target();
      const revision = this.targetRevision;
      return this.runAction(async () => {
        const result = await window.PortalResidentProtocol[command]({
          resident_id: target.resident_id,
          lineage_id: target.lineage_id,
          message_id: messageId,
        });
        if (withdraw) noticeQueueWithdrawn(result);
        if (command === "injectInput" && revision === this.targetRevision) {
          await this.protocol?.load({ force: true });
        }
        return result;
      });
    }

    openQueueMailbox(residentId = this.target().resident_id) {
      if (!residentId || !window.PortalNav?.openResidentMenu) return undefined;
      return window.PortalNav.openResidentMenu({
        residentId,
        tab: "mailbox",
        onChanged: () => this.target().resident_id === residentId ? this.reload() : undefined,
      });
    }

    mergeQueue() {
      const target = this.target();
      const revision = this.targetRevision;
      const isCurrent = () => revision === this.targetRevision
        && residentSessionScope(this.target()) === residentSessionScope(target);
      if (!target.resident_id) return null;
      return this.runAction(async () => {
        try {
          const view = await window.PortalResidentProtocol.loadMailbox(target.resident_id);
          if (!isCurrent()) return null;
          if (!view?.can_organize) throw new Error(window.PortalI18n.t("没有整理此 Mailbox 的权限"));
          // Use the current Mailbox, including requests outside the Chat preview.
          const pending = (Array.isArray(view.pending) ? view.pending : [])
            .filter(isQueueMergeCandidate);
          if (pending.length < 2) {
            window.PortalUI?.toast?.(window.PortalI18n.t("至少两项未暂存的待处理请求或群体消息才能合并"));
            await this.protocol?.load({ force: true });
            return null;
          }
          const result = await window.PortalResidentProtocol.mergeMailboxItems({
            resident_id: target.resident_id,
            message_ids: pending.map(item => item.message_id),
          });
          if (!isCurrent()) return result;
          window.PortalUI?.toast?.(window.PortalI18n.t("已合并未暂存的待处理请求和群体消息"), "success");
          await this.protocol?.load({ force: true });
          return result;
        } catch (error) {
          if (isCurrent()) throw error;
          return null;
        }
      });
    }

    clearQueue() {
      const target = this.target();
      const revision = this.targetRevision;
      const isCurrent = () => revision === this.targetRevision
        && residentSessionScope(this.target()) === residentSessionScope(target);
      return this.runAction(async () => {
        const confirmed = await window.PortalUI.confirm({
          title: window.PortalI18n.t("清除全部排队消息？"),
          message: window.PortalI18n.t("将清除当前 Resident 所有可撤回的排队消息。正在执行的消息不受影响，接单状态保持不变。"),
          confirmText: window.PortalI18n.t("全部清除"),
          danger: true,
        });
        if (!confirmed || !isCurrent()) return null;
        const result = await window.PortalResidentProtocol.clearMailbox({
          resident_id: target.resident_id,
          lineage_id: target.lineage_id,
        });
        if (!isCurrent()) return result;
        noticeQueueCleared(result);
        return result;
      });
    }

    async resetContext() {
      const target = this.target();
      const confirmed = await window.PortalUI.confirm({
        title: window.PortalI18n.t("清空 Resident 上下文？"),
        message: window.PortalI18n.t("这会清空此前对话和 Provider 上下文，并保留私有归档。"),
        confirmText: window.PortalI18n.t("清空上下文"),
        danger: true,
      });
      if (!confirmed || residentSessionScope(this.target()) !== residentSessionScope(target)) return null;
      return this.runAction(() => this.resetConversation(() => window.PortalResidentService.resetContext(target)));
    }

    // Cancellation resolves through the facade. Injection uses the exact member
    // copy in the relay projection; the facade itself has no active turn.
    familyRequestAction(action, item) {
      if (action === "family-request-inject") return this.injectFamilyRequest(item);
      const messageId = String(item?.family_status?.request_message_id || "");
      const target = this.target();
      if (!messageId || !target.resident_id) return null;
      return this.runAction(async () => {
        const result = await window.PortalResidentProtocol[FAMILY_REQUEST_ACTIONS[action]]({
          lineage_id: target.lineage_id,
          resident_id: target.resident_id,
          message_id: messageId,
        });
        if (action === "family-request-withdraw") noticeQueueWithdrawn(result);
        return result;
      });
    }

    injectFamilyRequest(item) {
      const status = item?.family_status || {};
      const residentId = String(status.resident_id || "");
      const messageId = String(status.message_id || "");
      const requestId = String(status.request_message_id || "");
      const revision = this.targetRevision;
      if (status.state !== "queued" || !residentId || !messageId || !requestId) return null;
      const isCurrent = () => revision === this.targetRevision && this.workspace.state.messages.some(message => {
        const current = message.family_status;
        return current?.request_message_id === requestId && current.state === "queued"
          && current.resident_id === residentId && current.message_id === messageId;
      });
      return this.runAction(async () => {
        // Read the actual member's current capability, not the facade's Provider.
        const result = await window.PortalResidentService.loadStates([residentId], { includeViewerState: false });
        if (!isCurrent()) return null;
        const member = result.states?.find(entry => entry.resident_id === residentId);
        if (!member) throw new Error(window.PortalI18n.t("暂时无法读取承接成员状态，请稍后重试"));
        if (typeof member.controls?.active_turn_input !== "boolean") {
          throw new Error(window.PortalI18n.t("暂时无法确认承接成员的注入能力，请稍后重试"));
        }
        if (member.controls?.active_turn_input !== true) {
          throw new Error(window.PortalI18n.t("承接成员不支持运行中接收消息；消息保留在队列中"));
        }
        // A state snapshot can lag completion, stopping or queue promotion.
        // The service decides current-turn delivery versus next-turn admission.
        const receipt = await window.PortalResidentProtocol.injectInput({ resident_id: residentId, message_id: messageId });
        if (revision !== this.targetRevision) return receipt;
        const delivered = receipt.injected === true || receipt.status === "delivered";
        const nextTurn = receipt.scheduled_next_turn === true || receipt.status === "next_turn";
        window.PortalUI?.toast?.(window.PortalI18n.t(delivered ? "已交给承接成员当前的工作"
          : nextTurn ? "消息已排到下一轮；暂停接单时会等待恢复" : "已提交注入请求，等待承接成员当前的工作接收"), "success");
        await this.protocol?.load({ force: true });
        return receipt;
      });
    }

    chooseFamilyRecovery(item, messageId) {
      const candidate = (item?.family_status?.candidates || []).find(entry => entry.message_id === messageId);
      if (!candidate) return false;
      this.workspace.setQuote({ message_id: candidate.message_id, author_id: candidate.author_id, text: candidate.text || candidate.message_id });
      if (!this.workspace.inputText().trim()) this.workspace.setInputText("continue");
      return true;
    }

    async reassignFamilyRequest(item, memberId) {
      const target = this.target();
      const member = (this.familyStatusFamily?.members || []).find(entry => entry?.resident_id === memberId);
      const messageId = String(item?.message_id || "");
      if (!member || !messageId || !target.resident_id) return null;
      const name = member.title || memberId;
      const reason = await window.PortalUI.prompt({
        title: window.PortalI18n.text`改派给 ${name}`,
        message: window.PortalI18n.t("这条请求会交给所选成员重新处理。原成员还没开始时会撤回原副本；正在处理时请先停止本轮。理由会记入改派纠正，供以后选人参考。"),
        label: window.PortalI18n.t("理由（可留空）"),
        placeholder: window.PortalI18n.t("例如：这是 steward 设计，应由 family 设计负责"),
        confirmLabel: "改派",
      });
      if (reason === null) return null;
      return this.submitFamilyReassign(messageId, member, reason);
    }

    // 纠正 Router on a queued request's progress: the user picks the member that
    // should take it and writes the correction, which the reassignment records for the Router.
    async correctFamilyRoute(item) {
      const status = item?.family_status || {};
      const messageId = String(status.request_message_id || "");
      const current = String(status.resident_id || "");
      if (!messageId || !this.target().resident_id) return null;
      const members = (this.familyStatusFamily?.members || []).filter(member => member?.resident_id && member.resident_id !== current);
      if (!members.length) {
        window.PortalUI?.toast?.(window.PortalI18n.t("这个 Family 没有其他成员可以改派"), "error");
        return null;
      }
      const answer = await window.PortalUI.prompt({
        title: window.PortalI18n.t("纠正 Router"),
        message: window.PortalI18n.text`这条请求现在交给了 ${String(status.title || current)}。选择应该处理它的成员并写下纠正内容：请求改派给所选成员，原成员的排队副本撤回；纠正内容记入 Family 的路由纠正并告诉 steward，Router 以后选人时参考。`,
        choiceLabel: window.PortalI18n.t("改派给"),
        choices: members.map(member => ({ value: member.resident_id, label: member.title || member.resident_id })),
        label: window.PortalI18n.t("纠正内容（可留空）"),
        placeholder: window.PortalI18n.t("例如：登录页样式问题归 family 设计负责"),
        multiline: true,
        confirmLabel: window.PortalI18n.t("改派"),
      });
      if (answer === null) return null;
      const member = members.find(entry => entry.resident_id === answer.choice);
      return member ? this.submitFamilyReassign(messageId, member, answer.value) : null;
    }

    submitFamilyReassign(messageId, member, reason) {
      const target = this.target();
      const name = member.title || member.resident_id;
      return this.runAction(async () => {
        const result = await window.PortalResidentService.reassignFamilyRequest({
          resident_id: target.resident_id, message_id: messageId, member_id: member.resident_id, reason,
        });
        window.PortalUI?.toast?.(`已改派给 ${name}`, "success");
        await this.reload();
        return result;
      });
    }

    // Subagent cards (decision_b1ab45c4b3ec): a running card opens its run,
    // stops it or starts a correction; a result card opens its run, quotes,
    // copies or saves its result.
    canStopSubagents() {
      const harness = this.detail?.backend_capabilities?.runtime_capabilities?.harness_capabilities || [];
      return harness.includes("subagent_stop") && this.snapshot()?.controls?.can_stop === true;
    }

    canSteerSubagents() {
      return this.snapshot()?.controls?.can_send === true;
    }

    onSubagentClick(event) {
      const target = event.target instanceof Element ? event.target : null;
      const button = target?.closest("[data-subagent-action]");
      const liveCard = target?.closest("[data-subagent-live]");
      if (!button && !(liveCard && !target.closest("a, button, summary, input, textarea"))) return;
      if (button?.disabled) return;
      const request = liveCard?.closest("[data-family-request]");
      if (request) {
        if (button && button.dataset.subagentAction !== "detail") return;
        const requestId = request.dataset.familyRequest;
        const toolUseId = liveCard.dataset.subagentLive;
        const statusForRequest = () => this.workspace.state.messages
          .find(item => item.family_status?.request_message_id === requestId)?.family_status;
        const residentId = statusForRequest()?.resident_id;
        const scope = residentSessionScope(this.target());
        const getLiveRun = () => {
          if (!residentId || scope !== residentSessionScope(this.target())) return null;
          const status = statusForRequest();
          if (status?.resident_id !== residentId || status.state !== "running") return null;
          return subagentLiveRuns(status.activities).find(run => run.tool_use_id === toolUseId) || null;
        };
        const run = getLiveRun();
        if (!run) return;
        event.preventDefault();
        event.stopPropagation();
        return openSubagentDetail({ residentId, run, live: true, getLiveRun });
      }
      const resultCard = target?.closest("[data-subagent-run]");
      const run = liveCard
        ? subagentLiveById.get(liveCard.dataset.subagentLive)
        : (this.workspace.state?.messages || []).find(item => String(item?.id || "") === resultCard?.dataset.subagentRun)
          ?.content_parts?.find(part => part?.type === "subagent_run");
      if (!run) return;
      event.preventDefault();
      event.stopPropagation();
      return this.subagentAction(button?.dataset.subagentAction || "detail", run, { live: !!liveCard });
    }

    subagentAction(action, run, { live = false } = {}) {
      if (action === "detail") return this.openSubagentRun(run, live);
      if (action === "stop") return this.stopSubagent(run);
      if (action === "steer") return this.steerSubagent(run);
      if (action === "quote") return this.quoteSubagentResult(run);
      if (action === "copy") return this.copySubagentResult(run);
      if (action === "save") return this.saveSubagentResult(run);
      return null;
    }

    openSubagentRun(run, live) {
      return openSubagentDetail({
        residentId: this.target().resident_id,
        run,
        live,
        actions: isLive => isLive
          ? [
            { action: "steer", label: window.PortalI18n.t("纠偏"), title: window.PortalI18n.t("在输入框写给父 Resident 的纠偏，发送后立即进入当前这一轮"), hidden: !this.canSteerSubagents() },
            { action: "stop", label: window.PortalI18n.t("停止这个子 agent"), danger: true, hidden: !this.canStopSubagents() },
          ]
          : [
            { action: "quote", label: window.PortalI18n.t("引用到输入框") },
            { action: "copy", label: window.PortalI18n.t("复制结果") },
            { action: "save", label: window.PortalI18n.t("保存为文件") },
          ],
        onAction: (name, context) => {
          if (name === "steer" || name === "quote") context.close();
          return this.subagentAction(name, context.run, { live: context.live });
        },
      });
    }

    subagentName(run) {
      return String(run?.description || "").trim() || subagentTypeLabel(run?.agent_type) || window.PortalI18n.t("子 agent");
    }

    async stopSubagent(run) {
      const target = this.target();
      if (!target.resident_id || !run?.tool_use_id || !run.execution_id) return null;
      const confirmed = await window.PortalUI.confirm({
        title: window.PortalI18n.t("停止这个子 agent？"),
        message: window.PortalI18n.text`只停止子 agent「${this.subagentName(run)}」。父 Resident 的这一轮继续，它会得知这个子 agent 已停止。`,
        confirmLabel: window.PortalI18n.t("停止"),
        tone: "danger",
      });
      if (!confirmed || residentSessionScope(this.target()) !== residentSessionScope(target)) return null;
      return this.runAction(async () => {
        const result = await window.PortalInstructionClient.execute("CancelSubagent", {
          resident_id: target.resident_id, execution_id: run.execution_id, tool_use_id: run.tool_use_id,
        }, { idempotencyKey: `subagent-stop-${run.tool_use_id}-${Date.now().toString(36)}` });
        if (result?.status === "failed") {
          const reason = SUBAGENT_STOP_REASONS[result.error];
          throw new Error(reason ? window.PortalI18n.t(reason) : window.PortalI18n.text`没有停下：${result.error || "Provider 没有说明原因"}`);
        }
        window.PortalUI?.toast?.(window.PortalI18n.t("已请求停止；子 agent 停下后卡片显示已停止"), "success");
        return result;
      });
    }

    // Text the reader goes on writing: after the draft, the caret at its end.
    appendToComposer(text) {
      const draft = this.workspace.draftText();
      this.workspace.setDraftText(draft.trim() ? `${draft.replace(/\s+$/, "")}\n\n${text}` : text, this.workspace.attachments());
      this.workspace.element("input")?.dispatchEvent(new Event("input", { bubbles: true }));
      this.workspace.updateControls();
    }

    steerSubagent(run) {
      if (!this.canSteerSubagents()) {
        window.PortalUI?.toast?.(window.PortalI18n.t("当前对话不能发送消息"), "warning");
        return null;
      }
      const prefix = window.PortalI18n.text`关于子 agent「${this.subagentName(run)}」：`;
      this.subagentSteer = { scope: residentSessionScope(this.target()), prefix };
      this.appendToComposer(prefix);
      return prefix;
    }

    // Send now: a correction about a running subagent leaves the queue for the
    // current turn when the Provider takes input mid-turn; otherwise it waits
    // its turn like any message.
    sendSubagentSteerNow(target, messageId) {
      const snapshot = this.protocol?.snapshot?.() || {};
      if (!messageId || snapshot.controls?.active_turn_input !== true || !snapshot.state?.active_message_id) return;
      window.PortalResidentProtocol.injectInput({
        resident_id: target.resident_id, lineage_id: target.lineage_id, message_id: messageId,
      }).catch(() => window.PortalUI?.toast?.(window.PortalI18n.t("纠偏没能进入当前这一轮，已排队在这一轮之后处理"), "warning"));
    }

    quoteSubagentResult(run) {
      const result = String(run?.result || "").trim();
      const excerpt = result.length > 600 ? `${result.slice(0, 600).trimEnd()}…` : result;
      const lines = [window.PortalI18n.text`子 agent「${this.subagentName(run)}」的结果：`, ...(excerpt ? excerpt.split("\n") : [window.PortalI18n.t("子 agent 没有返回文字结果")])];
      this.appendToComposer(`${lines.map(line => `> ${line}`.trimEnd()).join("\n")}\n\n`);
      return true;
    }

    async copySubagentResult(run) {
      const text = await subagentFullResult(this.target().resident_id, run);
      return window.PortalUI.copyText(text, window.PortalI18n.t("子 agent 结果"));
    }

    saveSubagentResult(run) {
      const residentId = this.target().resident_id;
      if (!residentId) return null;
      return this.runAction(async () => {
        const workspace = await window.PortalResidentService.workspaces(residentId);
        const workspaceId = String(workspace?.workspace_id || "");
        if (!workspaceId) throw new Error(window.PortalI18n.t("找不到这个 Resident 自己的 Workspace"));
        const moment = new Date(Date.parse(String(run.finished_at || "")) || Date.now());
        const stamp = moment.toISOString().replace(/[-:]/g, "").replace("T", "-").slice(0, 15);
        const path = `subagent-results/${stamp}-${subagentSlug(run.description || run.agent_type)}.md`;
        const result = await subagentFullResult(residentId, run);
        await window.PortalResidentService.saveFile({ address: `${workspaceId}/file/${path}`, content: subagentResultMarkdown(run, result) });
        window.PortalUI?.toast?.(window.PortalI18n.text`已保存到 Workspace：${path}`, "success");
        return path;
      });
    }

    // A run this Chat showed running ended: a reader looking elsewhere hears it.
    noticeSubagentFinished(run) {
      const status = run?.status === "failed" ? window.PortalI18n.t("失败") : run?.status === "stopped" || run?.status === "cancelled" ? window.PortalI18n.t("已停止") : window.PortalI18n.t("已完成");
      if (document.hidden) {
        badgeTitleForSubagent();
        return;
      }
      const root = this.workspace.root;
      const rect = root?.getBoundingClientRect?.();
      const visible = !!rect && rect.width > 0 && rect.height > 0 && rect.bottom > 0 && rect.top < window.innerHeight;
      if (!visible) window.PortalUI?.toast?.(window.PortalI18n.text`子 agent「${this.subagentName(run)}」${status}`, run?.status === "failed" ? "warning" : "success");
    }

    // Quote replies (decision_f560803947c6): the quote bar shows the quoted message until it is sent.
    quoteMessage(key) {
      const target = this.workspace.messageQuoteTarget(key);
      return target ? this.workspace.setQuote(target) : false;
    }

    async reeditWithdrawnMessage(key) {
      const item = this.workspace.state?.messages?.find(message => messageIdentity(message) === key);
      const target = this.target();
      const revision = this.targetRevision;
      if (!item?.withdrawn || !messageAuthoredByViewer(item) || !target.resident_id
        || this.withdrawnEdits.has(key)) return;
      this.withdrawnEdits.add(key);
      try {
        // The conversation keeps only the annotation; fetch the original only on demand.
        const { message } = await window.PortalInstructionClient.execute("GetMessage", {
          resident_id: target.resident_id, message_id: item.message_id,
        });
        if (revision !== this.targetRevision || residentSessionScope(target) !== residentSessionScope(this.target())) return;
        if (message?.message_id !== item.message_id || !messageAuthoredByViewer(message)) return;
        const restored = messageHistoryDraft(residentProtocolMessageToWorkspace(message), {
          previewUrlForPath: path => window.PortalFileLinks.imagePreviewUrl(path),
        });
        // Keep anything typed while the read was in flight, including its attachments and quote.
        const draft = this.workspace.draftText();
        const attachments = [...new Map([...this.workspace.attachments(), ...restored.attachments]
          .map(attachment => [attachment.id, attachment])).values()];
        this.workspace.setDraftText(draft ? `${draft}\n\n${restored.text}` : restored.text, attachments);
        if (message.quote && !this.workspace.quote()) this.workspace.setQuote(message.quote);
        this.workspace.element("input")?.dispatchEvent(new Event("input", { bubbles: true }));
      } finally {
        this.withdrawnEdits.delete(key);
      }
    }

    messageAction(action, key) {
      if (action === "withdrawn-edit") return this.reeditWithdrawnMessage(key);
      if (action === "quote") return this.quoteMessage(key);
      if (!["fork-current", "fork-other"].includes(action)) return;
      const source = { ...this.target() };
      const item = this.workspace.state?.messages?.find(message => messageIdentity(message) === key);
      if (!item || messageRole(item) !== "human") return;
      const fork = async target => {
        const lineageId = target.lineage_id;
        if (!lineageId) throw new Error("Resident 缺少所属 Lineage");
        const societyService = window.PortalSocietyService.createClient();
        const graph = await societyService.loadLineage(lineageId);
        const nodes = graph?.graph?.nodes || graph?.nodes || [];
        const parent = nodes.find(node => node.id === target.resident_id);
        if (!parent) throw new Error("目标 Lineage 中找不到父 Resident");
        const result = await societyService.branchNode({
          lineage_id: lineageId,
          source_resident_id: parent.id,
          context_source_resident_id: source.resident_id,
          fork_mode: "message",
          message: { message_id: item.id },
        });
        const residentId = String(result?.resident_id || "");
        if (this.options.onForkCreated) {
          await this.options.onForkCreated({ lineageId, residentId, lineage: result?.lineage, result }, this);
        } else if (!residentId || result?.lineage?.lineage_id !== lineageId) {
          window.PortalUI?.toast?.("分支已创建，但返回结果不完整；请刷新 Lineage 后定位新 Resident。", "warning");
        } else {
          window.PortalUI?.toast?.("分支已创建。", "success");
        }
        return result;
      };
      if (action === "fork-current") return this.runAction(() => fork(source));
      return openResidentForwardDialog([{ content: item.content || "对话分支" }], {
        title: window.PortalI18n.t("在其他 Lineage 中创建分支"),
        submitLabel: "创建分支",
        summary: "选择新分支所属的 Lineage 和父 Resident。",
        selectTargetOnly: true,
        successMessage: "已创建分支。",
        preferredLineageId: source.lineage_id,
        loadTargets: query => window.PortalResidentService.forwardTargets(query),
        submit: body => fork({ lineage_id: body.target_lineage_id, resident_id: body.target_resident_id }),
      });
    }

    rejectUnavailableTarget(error) {
      const status = Number(error?.status || 0);
      const deleted = error?.code === "resident.deleted";
      if (!deleted && status !== 404 && status !== 403) return false;
      if (deleted || status === 404) this.options.emit?.("binding-unavailable");
      this.questions.reset();
      const target = this.workspace.target();
      window.PortalConversationStore?.discardResident?.(target.resident_id);
      const currentDetail = this.detail?.resident?.resident_id === target.resident_id ? this.detail : null;
      const title = currentDetail?.chat_workspace?.title || target.title || target.resident_id || window.PortalI18n.t("Resident 不可用");
      // Detach this target before rendering its error contract. Late protocol
      // events and metadata responses must not restore the previous capabilities.
      this.targetRevision += 1;
      this.unavailableTargetRevision = this.targetRevision;
      this.unsubscribeProjection?.();
      this.unsubscribeProjection = null;
      this.pendingProtocol?.destroy?.();
      this.pendingProtocol = null;
      this.protocol?.destroy?.();
      this.protocol = null;
      this.pendingSnapshot = null;
      this.detail = null;
      this.residentProjection = null;
      this.showError(
        deleted || status === 404 ? window.PortalI18n.t("该 Resident 已删除或不存在。") : window.PortalI18n.t("没有查看这个 Resident 的权限。"),
        {
          title,
          subtitle: window.PortalI18n.t("Resident 不可用"),
          header: {
            subtitle_parts: target.resident_id ? [{
              identity: "resident",
              text: target.resident_id,
              copy_value: target.resident_id,
              copy_label: "Resident ID",
            }] : [],
          },
          placeholder: window.PortalI18n.t("Resident 不可用"),
          canEdit: false,
          meta: window.PortalI18n.t(deleted ? "请打开其他 Resident。" : "请打开其他 Resident，或刷新后重试。"),
          historyScope: residentSessionScope(target),
        },
      );
      return true;
    }

    instanceId() {
      return String(this.options.panelId || this.workspace?.id || "");
    }

    isReadyFor(target = {}) {
      return Boolean(
        this.protocol
        && residentSessionScope(this.workspace.target()) === residentSessionScope(target),
      );
    }

    async requestDetail(target, options = {}) {
      if (options.detail && typeof options.detail === "object") {
        if (this.contractFromDetail(options.detail, target)) return options.detail;
        return window.PortalResidentProjection.load(target.resident_id, {
          force: options.force === true,
        });
      }
      return window.PortalResidentProjection.load(target.resident_id, {
        force: options.force === true,
      });
    }

    contractFromDetail(detail, target = this.workspace.target()) {
      const contract = detail?.chat_workspace;
      if (!contract || typeof contract !== "object") return null;
      const contractTarget = contract.target && typeof contract.target === "object"
        ? contract.target
        : {};
      if (contractTarget.kind !== "resident") return null;
      if (
        String(contractTarget.kind || "") === "resident"
        && String(contractTarget.id || "") !== String(target?.resident_id || "")
      ) {
        throw new Error("Resident projection returned a mismatched Chat target");
      }
      if (Array.isArray(contract.messages)) return contract;
      return { ...contract, messages: [] };
    }

    conversationView() {
      if (!this.workspace) return null;
      return this.options.conversationView?.(this.target(), this) || null;
    }

    projectContract(contract, detail, snapshot = null, update = null) {
      // A capability may present its actor-scoped requests in the same Resident
      // Editor. Identity, permissions, session controls and menus remain native.
      const projected = this.conversationView()?.project?.(contract, detail, snapshot, update) || contract;
      const composer = projected.composer || {};
      // Reconcile this Editor's accepted input before rendering. Applying an
      // idle server composer first would remove and recreate an actionable Stop,
      // losing its focus/pointer target on every unrelated stream update.
      return { ...projected, composer: { ...composer,
        can_stop: this.pendingTurnStopCapability(composer, snapshot),
      } };
    }

    async setResident(residentId, options = {}) {
      const target = normalizeResidentTarget(
        residentId && typeof residentId === "object"
          ? residentId
          : { ...options, resident_id: residentId },
      );
      const scope = target.resident_id && options.load !== false ? residentSessionScope(target) : "";
      if (scope) window.PortalNav?.preloadResidentMenu?.();
      const installed = Boolean(this.protocol) && residentSessionScope(this.workspace.target()) === scope;
      // A repeated request for a Resident whose first load is still running joins
      // that load. Restarting it on every page refresh never finishes when one load
      // takes longer than the refresh interval, and the Chat stays "loading".
      if (scope && !installed && options.force !== true && this.initialLoad?.scope === scope) {
        return this.initialLoad.promise;
      }
      const promise = this.loadResidentTarget(residentId, options);
      if (scope && !installed) {
        const entry = { scope, promise };
        this.initialLoad = entry;
        const settle = () => { if (this.initialLoad === entry) this.initialLoad = null; };
        promise.then(settle, settle);
      } else {
        this.initialLoad = null;
      }
      return promise;
    }

    async loadResidentTarget(residentId, options = {}) {
      const target = normalizeResidentTarget(
        residentId && typeof residentId === "object"
          ? residentId
          : { ...options, resident_id: residentId },
      );
      const current = this.workspace.target();
      const sameTarget = residentSessionScope(current) === residentSessionScope(target);
      this.readingPositions ||= new Map();
      const readingKey = value => `${window.PortalIdentity?.username?.() || ""}:${residentSessionScope(value)}`;
      if (!sameTarget && this.protocol) {
        const position = this.workspace.controller.captureReadingPosition();
        if (position) {
          const { anchor, ...saved } = position;
          this.readingPositions.delete(readingKey(current));
          this.readingPositions.set(readingKey(current), saved);
          while (this.readingPositions.size > 8) this.readingPositions.delete(this.readingPositions.keys().next().value);
        }
      }
      this.workspace.setHistoryTarget(target);
      if (sameTarget && this.protocol && options.force !== true) {
        if (this.pendingProtocol) {
          this.targetRevision += 1;
          const pendingProtocol = this.pendingProtocol;
          this.pendingProtocol = null;
          pendingProtocol.destroy?.();
          this.workspace.clearLoading?.();
        }
        if (options.detail && typeof options.detail === "object") {
          this.applyDetail(options.detail);
        }
        return target;
      }
      const revision = ++this.targetRevision;
      const releaseInstalledTarget = () => {
        if (!sameTarget) this.updateFamilyStatus(null);
        this.readObserver.observation = null;
        this.selectionController?.clear();
        this.workspace.extensionPopover?.close?.();
        if (!sameTarget) this.initialContext = null;
        this.questions.reset();
        this.unsubscribeProjection?.();
        this.unsubscribeProjection = null;
      };
      this.pendingProtocol?.destroy?.();
      this.pendingProtocol = null;
      if (!target.resident_id || options.load === false) {
        releaseInstalledTarget();
        this.protocol?.destroy?.();
        this.protocol = null;
        this.pendingSnapshot = null;
        this.detail = null;
        this.residentProjection = null;
        this.workspace.setTarget(target);
        this.showEmpty();
        return target;
      }
      const previousProtocol = this.protocol;
      if (!sameTarget || !previousProtocol) this.workspace.setLoading("正在加载 Resident 和对话状态；加载完成后恢复本地草稿…");
      if (!sameTarget && previousProtocol) {
        // The old conversation is no longer the navigation target. Keeping its
        // subscription until the new snapshot finishes lets a stream reset
        // start another GetConversation for a Resident that is already gone.
        previousProtocol.destroy?.();
        this.protocol = null;
        this.unsubscribeProjection?.();
        this.unsubscribeProjection = null;
      }
      if (!window.PortalResidentProtocol?.acquire) {
        const error = new Error("PortalResidentProtocol is unavailable");
        releaseInstalledTarget();
        this.workspace.setTarget(target);
        this.protocol = null;
        this.detail = null;
        this.residentProjection = null;
        this.showError(error, {
          title: target.title || this.options.title,
          historyScope: residentSessionScope(target),
        });
        previousProtocol?.destroy?.();
        throw error;
      }
      let stagedSnapshot = null;
      let stagedProtocol = null;
      let loadTimer = 0;
      try {
        stagedProtocol = window.PortalResidentProtocol.acquire(
          target.resident_id,
          update => {
            const installed = this.protocol === stagedProtocol;
            const pending = revision === this.targetRevision && this.pendingProtocol === stagedProtocol;
            if (!installed && !pending) return;
            if (installed && this.pendingProtocol && this.pendingProtocol !== stagedProtocol) return;
            if (update.type === "error") {
              // While staged, load() owns the error through its rejected promise.
              // Only an installed protocol owns asynchronous error notifications.
              if (installed) {
                this.workspace.controller.requestProgressDisconnected();
                this.reportBackgroundSyncError(update.error);
              }
            } else if (installed && update.snapshot) {
              this.applySnapshot(update.snapshot, update);
            } else if (pending && update.snapshot) {
              stagedSnapshot = update.snapshot;
            }
          },
          { load: false, consumer: "chat", observationRoot: this.workspace.root },
        );
        this.pendingProtocol = stagedProtocol;
        const detailRequest = this.requestDetail(target, options);
        const [detail, loadedSnapshot] = await Promise.race([
          Promise.all([
            detailRequest,
            stagedProtocol.load({
              resume: true,
              force: options.force === true,
              historyLimit: Number(
                this.options.historyLimit || DEFAULT_RESIDENT_HISTORY_PAGE_SIZE,
              ),
            }),
          ]),
          new Promise((_resolve, reject) => {
            loadTimer = window.setTimeout(() => {
              reject(new Error("Resident 和对话加载超时，请重试。"));
            }, RESIDENT_INITIAL_LOAD_TIMEOUT_MS);
          }),
        ]);
        if (revision !== this.targetRevision) {
          stagedProtocol.destroy?.();
          return target;
        }
        releaseInstalledTarget();
        this.workspace.setTarget({
          ...target,
          lineage_id: String(detail?.resident?.lineage_id || detail?.chat_workspace?.target?.lineage_id || loadedSnapshot?.resident?.lineage_id || target.lineage_id || ""),
        });
        this.protocol = stagedProtocol;
        this.pendingProtocol = null;
        this.pendingSnapshot = stagedProtocol.snapshot?.() || stagedSnapshot || loadedSnapshot || null;
        this.applyDetail(detail && typeof detail === "object" ? detail : {});
        if (loadedSnapshot?.cache_restored) {
          this.workspace.controller.restoreReadingPosition(this.readingPositions.get(readingKey(target)));
          this.workspace.controller.requestProgressDisconnected();
          stagedProtocol.load({ force: true }).catch(() => {});
        }
        this.options.emit?.("binding-ready");
        this.unsubscribeProjection = window.PortalResidentProjection?.subscribe?.(
          target.resident_id,
          update => {
            if (this.protocol !== stagedProtocol) return;
            if (this.pendingProtocol && this.pendingProtocol !== stagedProtocol) return;
            if (update.error) this.reportBackgroundSyncError(update.error);
            else this.applyDetail(update.detail);
          },
        );
        previousProtocol?.destroy?.();
        return target;
      } catch (error) {
        if (this.pendingProtocol === stagedProtocol) this.pendingProtocol = null;
        stagedProtocol?.destroy?.();
        if (revision === this.targetRevision) {
          releaseInstalledTarget();
          this.workspace.setTarget(target);
          this.protocol = null;
          this.pendingSnapshot = null;
          this.detail = null;
          this.residentProjection = null;
          if (!this.rejectUnavailableTarget(error)) {
            this.showError(error, {
              title: target.title || this.options.title,
              historyScope: residentSessionScope(target),
            });
          }
          previousProtocol?.destroy?.();
        }
        throw error;
      } finally {
        window.clearTimeout(loadTimer);
      }
    }

    openResource(resource = {}) {
      return this.setResident(resource, { ...resource, load: true });
    }

    setContext(context = {}) {
      const candidate = context.conversationTarget
        || context.resident
        || (context.residentId ? { resident_id: context.residentId } : null);
      if (!candidate) return this.workspace.target();
      const target = normalizeResidentTarget(candidate);
      const current = this.workspace.target();
      const targetPanelId = String(candidate.panelId || candidate.panel_id || "").trim();
      if (current.resident_id && targetPanelId !== this.instanceId()) return current;
      if (!target.resident_id || residentSessionScope(target) === this.workspace.sessionScope()) {
        return current;
      }
      return this.setResident(target, { load: true });
    }

    projectSurfaceTarget(target) {
      return this.options.resourceProjectContext && this.selectedProjectId
        ? { ...target, project_id: this.selectedProjectId } : target;
    }

    updateProjectContext(context) {
      if (!this.options.resourceProjectContext) return;
      this.projectContext = context || null;
      this.selectedProjectId = String(context?.selected_project_id || "");
      this.renderProjectContext();
    }

    renderProjectContext() {
      if (!this.options.resourceProjectContext) return;
      if (!this.projectContextControl) {
        const label = document.createElement("label");
        label.className = "paneNote";
        label.dataset.resourceProjectContext = "";
        label.append(document.createTextNode(window.PortalI18n.t("讨论背景项目") + " "));
        const select = document.createElement("select");
        select.className = "portalSelect";
        select.setAttribute("aria-label", window.PortalI18n.t("讨论背景项目"));
        select.addEventListener("change", () => {
          if (this.preparingResident) return;
          this.selectedProjectId = select.value;
        });
        label.append(select);
        this.workspace.root.querySelector(".chatHead")?.after(label);
        this.projectContextControl = label;
      }
      this.projectContextControl.hidden = !this.projectContext;
      const select = this.projectContextControl.querySelector("select");
      const projects = this.projectContext?.projects || [];
      select.replaceChildren();
      const add = (value, title) => {
        const option = document.createElement("option");
        option.value = value; option.textContent = title; select.append(option);
      };
      if (!this.selectedProjectId) add("", window.PortalI18n.t("请选择项目或仅当前资源"));
      projects.forEach(project => add(project.project_id, project.title || project.project_id));
      add("@none", window.PortalI18n.t("仅当前资源"));
      select.value = this.selectedProjectId;
      select.disabled = this.preparingResident;
    }

    async openSurface(surfaceTarget = {}, options = {}) {
      if (typeof this.options.resolveResident !== "function") {
        throw new Error("ResidentChatPanel surface binding requires resolveResident");
      }
      const revision = ++this.surfaceRevision;
      const requested = Object.freeze({ ...(surfaceTarget || {}) });
      if (
        options.force !== true
        && this.surfaceTarget
        && JSON.stringify(this.surfaceTarget) === JSON.stringify(requested)
        && (this.workspace.target().resident_id || (this.options.resourceProjectContext && this.detail?.binding_state === "unbound"))
      ) {
        return this.detail;
      }
      this.surfaceTarget = null;
      this.updateProjectContext(null);
      void this.setResident("", { load: false });
      const binding = { revision, targetRevision: this.targetRevision };
      this.pendingSurfaceBinding = binding;
      this.workspace.setLoading("正在解析当前页面的 Resident 和对话…");
      const isCurrent = () => revision === this.surfaceRevision && binding.targetRevision === this.targetRevision;
      try {
        const detail = await this.options.resolveResident(requested, this, options);
        if (!isCurrent()) return null;
        this.updateProjectContext(detail?.project_context);
        const residentId = String(
          detail?.resident_id
          || detail?.resident?.resident_id
          || (detail?.chat_workspace?.target?.kind === "resident" ? detail.chat_workspace.target.id : "")
          || "",
        ).trim();
        if (!residentId) {
          if (detail?.binding_state !== "unbound" || !this.options.resolveBeforeSend) {
            throw new Error("Resident Chat surface did not resolve resident_id");
          }
          this.surfaceTarget = requested;
          this.detail = detail;
          this.initialContext = this.options.initialContext?.(requested, detail) || null;
          this.showState(detail.chat_workspace);
          this.workspace.clearLoading();
          this.options.onDetail?.(detail, this);
          return detail;
        }
        this.surfaceTarget = requested;
        const loading = this.setResident({
          resident_id: residentId,
          lineage_id: String(detail?.lineage_id || detail?.resident?.lineage_id || ""),
        }, {
          ...options,
          load: true,
        });
        binding.targetRevision = this.targetRevision;
        await loading;
        if (!isCurrent()) return null;
        this.initialContext = this.options.initialContext?.(requested, detail) || null;
        return this.detail;
      } catch (error) {
        if (!isCurrent()) return null;
        this.surfaceTarget = null;
        this.workspace.clearLoading();
        this.showError(error);
        throw error;
      } finally {
        if (this.pendingSurfaceBinding === binding) this.pendingSurfaceBinding = null;
      }
    }

    closeSurface() {
      this.surfaceRevision += 1;
      this.surfaceTarget = null;
      this.updateProjectContext(null);
      return this.setResident("", { load: false });
    }

    updateFamilyStatus(detail) {
      const family = detail?.family_facade;
      const roster = value => JSON.stringify([value?.family_id, value?.title,
        value?.chat_preferences,
        (value?.nodes || value?.members || []).map(node => [node.resident_id, node.title, node.role])]);
      const changed = roster(this.familyStatusFamily) !== roster(family);
      const residentId = String(detail?.resident?.resident_id || detail?.resident_id || "");
      if (!family?.family_id || !residentId || this.familyStatusResidentId !== residentId) {
        this.familyStatusView?.destroy(); this.familyStatusView = null;
        this.familyStatusButton = null;
      }
      this.familyStatusFamily = family?.family_id ? family : null;
      this.familyStatusResidentId = this.familyStatusFamily ? residentId : "";
      if (this.familyReplyControlsResidentId !== this.familyStatusResidentId) {
        this.familyReplyControls?.destroy(); this.familyReplyControls = null;
        this.familyReplyControlsResidentId = this.familyStatusResidentId;
        if (this.familyStatusResidentId) this.familyReplyControls = createFamilyReplyControls(residentId, this.workspace.root);
      }
      this.familyReplyControls?.update(this.familyStatusFamily);
      const member = detail?.snapshot?.resident || detail?.resident;
      const memberKey = member?.family?.family_id
        ? JSON.stringify([member.resident_id, member.lineage_id, member.family.family_id]) : '';
      if (this.familyNavigationKey !== memberKey) {
        this.familyMemberNavigation?.destroy(); this.familyMemberNavigation = null;
        this.familyNavigationKey = memberKey;
        if (memberKey) this.familyMemberNavigation = createFamilyMemberNavigation(member,
          this.workspace.root.querySelector('.chatTitleLine'),
          target => this.setResident(target, { load: true }));
      }
      this.familyMemberNavigation?.update(member);
      if (changed) this.familyStatusView?.refresh();
    }

    openFamilyStatus(button) {
      if (!this.familyStatusResidentId) return;
      if (this.familyStatusButton !== button) { this.familyStatusView?.destroy(); this.familyStatusView = null; }
      this.familyStatusButton = button;
      this.familyStatusView ||= createFamilyStatusView(this.familyStatusResidentId, button,
        summary => { button.title = window.PortalI18n.text`查看 Family 成员状态 · ${summary}`; }, () => this.familyStatusFamily);
      if (this.familyStatusView.isOpen()) this.familyStatusView.close();
      else this.familyStatusView.open();
    }

    applySnapshot(snapshot, update = null) {
      if (
        this.conversationResetSuppressSnapshots
        && this.conversationResetScope === this.workspace.sessionScope()
      ) {
        return this.detail;
      }
      if (!this.residentProjection) {
        this.pendingSnapshot = snapshot;
        return null;
      }
      this.pendingSnapshot = null;
      if (this.appendSnapshotMessage(snapshot, update)) return this.detail;
      const detail = this.residentProjection;
      const contract = this.contractFromDetail(detail);
      if (!contract) throw new Error("Resident projection is missing Chat Workspace contract");
      const cache = this.messageProjectionCache;
      const key = update?.messageProjectionKey;
      const reused = key && cache?.key === key && cache.metadata === detail ? cache : null;
      const projected = projectResidentConversation({ ...detail, chat_workspace: contract }, snapshot, reused);
      this.messageProjectionCache = key ? { key, metadata: detail, messages: projected.messages,
        relays: projected.chat_workspace?.request_progress?.relays } : null;
      // Only a completed protocol snapshot (not a cached event projection)
      // establishes status certainty after a transport interruption.
      projected.chat_workspace.request_progress.verified = !update || update.type === "snapshot";
      const chatContract = this.projectContract(projected.chat_workspace, projected, snapshot, update);
      this.detail = {
        ...projected,
        chat_workspace: chatContract,
        snapshot,
        state: projected.resident_state,
      };
      this.updateFamilyStatus(this.detail);
      this.workspace.applyContract(chatContract, { messageProjectionKey: key });
      this.questions.render(snapshot);
      this.confirmSubmittedDraft(snapshot);
      this.refreshPendingTurnStopCapability();
      this.readObserver.update(snapshot);
      this.options.onDetail?.(this.detail, this, update);
      this.syncActions();
      return this.detail;
    }

    appendSnapshotMessage(snapshot, update) {
      if (update?.type !== "event" || update.event?.event_type !== "conversation.message.appended"
        || snapshot.local_submissions?.length || this.workspace.state.messages.some(item => item.local_delivery)
        || snapshot.family_facade || this.conversationView()?.project || !this.detail?.chat_workspace) return false;
      const messages = snapshot.messages;
      const prior = this.detail.messages;
      const incoming = update.event?.payload?.message;
      if (!Array.isArray(messages) || !Array.isArray(prior) || !incoming?.message_id
        || incoming.released_with || messages.length !== prior.length + 1
        || String(messages[messages.length - 1]?.message_id || "") !== String(incoming.message_id)
        || (prior.length && String(messages[messages.length - 2]?.message_id || "")
          !== String(prior[prior.length - 1]?.message_id || ""))) return false;
      const projected = residentProtocolMessageToWorkspace(incoming);
      if (!this.workspace.appendMessage(projected)) return false;
      this.detail = {
        ...this.detail,
        messages: this.workspace.state.messages,
        chat_workspace: this.workspace.contract(),
        snapshot,
      };
      const parts = Array.isArray(incoming.content_parts) ? incoming.content_parts : [];
      if (parts.some(part => part?.type === "async_questions" || nativeInteractionNames.has(part?.tool_name))) {
        this.questions.render(snapshot);
      }
      this.workspace.confirmSubmittedMessages([incoming.message_id]);
      this.refreshPendingTurnStopCapability();
      this.readObserver.update(snapshot);
      this.options.onDetail?.(this.detail, this, update);
      this.syncActions();
      return true;
    }

    confirmSubmittedDraft(snapshot, scope) {
      if (!snapshot) return;
      this.workspace.confirmSubmittedMessages([
        ...(snapshot.messages || []).map(message => message.message_id),
        ...(snapshot.input_states || []).map(input => input.message_id),
      ], scope);
    }

    applyDetail(detail, expectedScope = this.workspace.sessionScope()) {
      if (expectedScope !== this.workspace.sessionScope()) return null;
      this.residentProjection = detail;
      this.updateFamilyStatus(detail);
      this.detail = detail;
      const snapshot = this.protocol?.snapshot?.() || this.pendingSnapshot;
      if (snapshot) return this.applySnapshot(snapshot);
      const contract = this.contractFromDetail(detail);
      if (contract) {
        const chatContract = this.projectContract(contract, detail, null, null);
        this.detail = { ...detail, chat_workspace: chatContract };
        this.workspace.applyContract(chatContract);
        this.refreshPendingTurnStopCapability();
      }
      this.options.onDetail?.(this.detail, this, null);
      this.syncActions();
      return this.detail;
    }

    async reload(options = {}) {
      if (this.options.resourceProjectContext && this.surfaceTarget) {
        return this.openSurface(this.surfaceTarget, { ...options, force: true });
      }
      if (!this.workspace.target().resident_id) return null;
      return this.setResident(this.workspace.target(), {
        load: true,
        force: options.force !== false,
      });
    }

    // What this person typed in the conversation, newest first, a page at a
    // time for the input history: the server lists it.
    async loadInputHistory(scope, pageToken = "") {
      const residentId = this.workspace.target().resident_id;
      const revision = this.targetRevision;
      // Navigation moves the history scope before installing the conversation.
      // Never cache the installed Resident's history under that pending scope.
      if (!residentId || scope !== this.workspace.inputHistoryScope()
        || scope !== this.workspace.sessionScope()) return null;
      // Rendering the unavailable state can refresh input history as the old
      // messages disappear. Keep its identity without reading that binding again;
      // an explicit reload or target switch creates a new revision.
      if (revision === this.unavailableTargetRevision) return null;
      const isCurrent = () => revision === this.targetRevision
        && residentId === this.workspace.target().resident_id
        && scope === this.workspace.sessionScope()
        && scope === this.workspace.inputHistoryScope();
      let page;
      try {
        page = await window.PortalResidentService.inputHistory(residentId, { pageToken });
      } catch (error) {
        if (!isCurrent()) return null;
        if ((error?.code === "resident.deleted" || Number(error?.status) === 404)
          && this.rejectUnavailableTarget(error)) return null;
        throw error;
      }
      if (!isCurrent()) return null;
      return {
        messages: (Array.isArray(page?.messages) ? page.messages : []).map(residentProtocolMessageToWorkspace),
        next_page_token: String(page?.next_page_token || ""),
      };
    }

    async loadOlder() {
      if (!this.protocol) return null;
      return this.protocol.loadOlder({
        limit: Number(
          this.options.historyLimit
          || DEFAULT_RESIDENT_HISTORY_PAGE_SIZE,
        ),
      });
    }

    async resetConversation(operation) {
      if (this.conversationResetInFlight) return null;
      if (typeof operation !== "function") {
        throw new Error("Resident Chat reset requires an operation");
      }
      this.questions.reset();
      const targetScope = this.workspace.sessionScope();
      const contract = this.contractFromDetail(this.detail || {});
      this.conversationResetInFlight = true;
      this.conversationResetSuppressSnapshots = true;
      this.conversationResetScope = targetScope;
      this.pendingSnapshot = null;
      if (contract) {
        const resetContract = {
          ...contract,
          messages: [],
          runtime: { live: false, details: [] },
          composer: {
            ...(contract.composer || {}),
            can_send: false,
            can_stop: false,
          },
        };
        this.detail = { ...(this.detail || {}), chat_workspace: resetContract };
        this.workspace.applyContract(resetContract);
        this.options.onDetail?.(this.detail, this, { type: "conversation.reset.pending" });
      }
      try {
        const result = await operation(this);
        window.PortalResidentProjection?.invalidate?.(
          this.workspace.target().resident_id,
        );
        if (targetScope === this.workspace.sessionScope()) {
          this.conversationResetSuppressSnapshots = false;
          await this.reload({ force: true });
        }
        return result;
      } catch (error) {
        if (targetScope === this.workspace.sessionScope()) {
          this.conversationResetSuppressSnapshots = false;
          try {
            await this.reload({ force: true });
          } catch (_reloadError) {
            // Preserve the original reset failure; normal protocol recovery remains active.
          }
        }
        throw error;
      } finally {
        this.conversationResetSuppressSnapshots = false;
        this.conversationResetInFlight = false;
        this.conversationResetScope = "";
      }
    }

    refreshView() {
      const projection = this.residentProjection;
      if (!projection) return null;
      const snapshot = this.protocol?.snapshot?.() || this.pendingSnapshot;
      const contract = this.contractFromDetail(projection);
      if (!contract) return this.detail;
      const detail = snapshot
        ? projectResidentConversation({ ...projection, chat_workspace: contract }, snapshot)
        : projection;
      const chatContract = this.projectContract(
        detail.chat_workspace || contract,
        detail,
        snapshot,
        { type: "view.refreshed" },
      );
      this.detail = { ...detail, chat_workspace: chatContract };
      this.workspace.applyContract(chatContract);
      this.readObserver.update(snapshot);
      return this.detail;
    }

    showState(next = {}) {
      if (!next || typeof next !== "object" || Array.isArray(next)) {
        throw new TypeError("Resident Chat Workspace state must be an object");
      }
      const normalized = {
        schema: RESIDENT_CHAT_WORKSPACE_SCHEMA,
        title: String(next.title || this.options.title || window.PortalI18n.t("Chat Workspace")),
        subtitle: String(next.subtitle || ""),
        header: next.header && typeof next.header === "object" ? next.header : {},
        messages: Array.isArray(next.messages) ? next.messages : [],
        runtime: next.runtime && typeof next.runtime === "object"
          ? next.runtime
          : { live: false, details: [] },
        rendering: next.rendering && typeof next.rendering === "object"
          ? next.rendering
          : {},
        composer: next.composer && typeof next.composer === "object"
          ? next.composer
          : { can_send: false, can_stop: false },
        actions: next.actions && typeof next.actions === "object" ? next.actions : {},
      };
      this.detail = { ...(this.detail || {}), chat_workspace: normalized };
      this.workspace.applyContract(normalized);
      return this.detail;
    }

    showEmpty(options = {}) {
      return this.showState({
        schema: RESIDENT_CHAT_WORKSPACE_SCHEMA,
        title: options.title || this.options.title || window.PortalI18n.t("Chat Workspace"),
        subtitle: options.subtitle || "",
        rendering: {
          empty_text: options.emptyText || "暂无对话。",
          user_name: options.userName,
          assistant_name: options.assistantName,
        },
        composer: {
          placeholder: options.placeholder || window.PortalI18n.t("选择会话后开始对话"),
          meta: options.meta || "当前没有可用会话",
          can_send: false,
          can_edit: false,
          can_stop: false,
          can_attach: false,
          refs_enabled: false,
          can_auto: false,
          history_scope: options.historyScope || "",
        },
      });
    }

    showError(error, options = {}) {
      const message = String(error?.message || error || window.PortalI18n.t("Resident Chat 加载失败"));
      return this.showState({
        schema: RESIDENT_CHAT_WORKSPACE_SCHEMA,
        title: options.title || this.options.title || window.PortalI18n.t("Chat Workspace"),
        subtitle: options.subtitle || window.PortalI18n.t("Resident Chat 加载失败"),
        header: options.header || {},
        messages: [{
          id: newMessageIdentity(),
          role: "portal",
          name: "Portal",
          content: message,
        }],
        rendering: {
          user_name: options.userName,
          assistant_name: options.assistantName,
        },
        composer: {
          placeholder: options.placeholder || window.PortalI18n.t("加载失败"),
          meta: options.meta || "等待服务恢复…",
          can_send: false,
          can_edit: options.canEdit !== false,
          can_stop: false,
          can_attach: false,
          refs_enabled: false,
          can_auto: false,
          history_scope: options.historyScope || "",
        },
      });
    }

    pendingTurnForTarget(target = this.workspace.target()) {
      return [...this.pendingTurnSubmissions.values()].find(pending => pending.scope === residentSessionScope(target)) || null;
    }

    pendingTurnStopCapability(composer, snapshot) {
      const scope = residentSessionScope(this.workspace.target());
      for (const [id, pending] of this.pendingTurnSubmissions) {
        if (!pending.acknowledged || pending.scope !== scope) continue;
        // DeliverMessage can commit before its input state exists. Keep this
        // Editor's exact-message cancellation handle until an authoritative
        // active control, visible queue item or terminal state takes over.
        // A receipt or an unrelated event cursor alone is not that handoff.
        const terminal = (snapshot?.input_states || []).some(input => input.message_id === id
          && ["completed", "failed", "cancelled"].includes(input.state));
        const active = snapshot?.state?.active_message_id === id && snapshot?.controls?.can_stop === true;
        const queued = (snapshot?.queue?.items || []).some(input => input.message_id === id);
        if (terminal || active || queued) this.pendingTurnSubmissions.delete(id);
      }
      const stop = this.stopRequest;
      if (stop && (stop.scope !== residentSessionScope(this.workspace.target())
        || (snapshot?.input_states || []).some(input => input.message_id === stop.messageId
          && ["completed", "failed", "cancelled"].includes(input.state))
        || (Number(snapshot?.cursor || 0) > stop.cursor
          && snapshot?.state?.active_message_id !== stop.messageId
          && this.pendingTurnForTarget()?.messageId !== stop.messageId))) {
        this.stopRequest = null;
      }
      const stopping = Boolean(this.stopRequest);
      this.workspace.setStopPending(stopping);
      // A facade's Stop stops the requests this viewer sees executing. Its
      // work state and controls cover the whole Family, ignore personal settings and
      // differ between the Conversation and Resident state reads, so the
      // Solo-filtered requests decide, as they do for what Stop cancels.
      const protocolCanStop = snapshot?.family_facade
        ? familyExecution(snapshot).active.length > 0
        : snapshot
          ? snapshot.controls?.can_stop === true
          : Boolean(composer.can_stop);
      return stopping || protocolCanStop || Boolean(this.pendingTurnForTarget());
    }

    refreshPendingTurnStopCapability() {
      const composer = this.workspace?.state?.composer;
      if (!this.workspace?.state?.contract || !composer) return;
      const canStop = this.pendingTurnStopCapability(composer, this.protocol?.snapshot?.() || this.pendingSnapshot);
      if (Boolean(composer.can_stop) === canStop) {
        this.workspace.updateControls();
        return;
      }
      this.workspace.setComposer({ ...composer, can_stop: canStop });
    }

    async openMenu() {
      if (this.pendingSurfaceBinding || this.preparingResident) return null;
      if (!this.target().resident_id) {
        if (!this.surfaceTarget || !this.options.resolveBeforeSettings) {
          window.PortalUI?.toast?.("发送第一条消息后可配置此对话的模型与运行设置。", "info");
          return null;
        }
        if (!await this.prepareSurfaceResident(this.options.resolveBeforeSettings)) return null;
      } else if (!this.protocol) {
        const loading = this.reload();
        const binding = this.pendingSurfaceBinding;
        const revision = this.targetRevision;
        await loading;
        // A surface reload advances the Resident revision as its target resolves.
        if ((binding && binding.revision !== this.surfaceRevision)
          || (binding?.targetRevision ?? revision) !== this.targetRevision
          || !this.protocol) return null;
      }
      const residentId = this.target().resident_id;
      return window.PortalNav.openResidentMenu({
        residentId,
        renderExtensions: (container, id) => {
          if (id === residentId && this.target().resident_id === id) this.renderExtensions(container);
        },
        onChanged: () => this.target().resident_id === residentId ? this.reload() : undefined,
      });
    }

    // Both the first send and explicit settings bind the same discussion. Keep
    // its draft, references and context together while the identity is loaded.
    async prepareSurfaceResident(resolve, payload) {
      if (this.preparingResident) return null;
      const revision = this.targetRevision;
      let preparationRevision = revision;
      let identity = null;
      const initialDraft = this.workspace.draftText();
      this.preparingResident = true;
      this.renderProjectContext();
      this.workspace.setBusy(true);
      this.workspace.setStatus(window.PortalI18n.t("正在准备 Resident…"));
      try {
        const surface = this.projectSurfaceTarget(this.surfaceTarget);
        try {
          identity = await resolve(surface, payload);
        } catch (error) {
          if (revision !== this.targetRevision) return null;
          // Sending a resource discussion requires this POST's fresh context.
          // A GET can confirm identity, but cannot replace send preparation.
          if (this.options.resourceProjectContext && payload) throw error;
          if (!isInterruptedResidentRequest(error) || !this.options.resolveResident) throw error;
          // A lost POST response does not tell us whether preparation committed.
          // Confirm the authenticated surface binding; never repeat the write.
          this.workspace.setStatus(window.PortalI18n.t("连接中断，正在确认 Resident…"));
          const confirmed = await this.options.resolveResident(surface);
          if (revision !== this.targetRevision) return null;
          if (!String(confirmed?.resident_id || "").trim()) throw error;
          identity = confirmed;
        }
        if (revision !== this.targetRevision) return null;
        this.updateProjectContext(identity?.project_context);
        if (!String(identity?.resident_id || "").trim()) throw new Error(window.PortalI18n.t("未能取得对话的 Resident，请重试。"));
        const draft = this.workspace.draftText();
        const attachments = this.workspace.attachments();
        const refs = this.workspace.refs();
        const pendingDraftScope = this.workspace.draftScope();
        try {
          for (let attempt = 0; attempt < 2; attempt += 1) {
            const binding = this.setResident(identity, { force: attempt > 0 });
            preparationRevision = this.targetRevision;
            try {
              await binding;
              break;
            } catch (error) {
              if (preparationRevision !== this.targetRevision) return null;
              if (attempt || !isInterruptedResidentRequest(error)) throw error;
              this.workspace.setStatus(window.PortalI18n.t("Resident 已准备，正在重新加载对话…"));
            }
          }
        } finally {
          if (preparationRevision === this.targetRevision) {
            this.workspace.setDraftText(draft, attachments);
            this.workspace.setRefs(refs);
            this.workspace.saveDraft({ immediate: true });
            if (pendingDraftScope !== this.workspace.draftScope()) {
              this.workspace.clearDraft(pendingDraftScope, { text: draft, attachments, refs });
            }
            this.initialContext = this.options.initialContext?.(surface || identity, surface ? identity : this.detail) || null;
          }
        }
        if (preparationRevision !== this.targetRevision) return null;
        return { draftChanged: draft !== initialDraft };
      } catch (error) {
        if (preparationRevision !== this.targetRevision) return null;
        const message = identity?.resident_id
          ? window.PortalI18n.text`Resident 已准备，但对话加载失败；请重试：${error?.message || window.PortalI18n.t("加载请求未完成")}`
          : window.PortalI18n.text`Resident 准备失败，结果未确认；请重试：${error?.message || window.PortalI18n.t("准备请求未完成")}`;
        this.workspace.setStatus(message);
        throw Object.assign(new Error(message), { cause: error, status: error?.status, code: error?.code });
      } finally {
        this.preparingResident = false;
        this.renderProjectContext();
        if (preparationRevision === this.targetRevision) this.workspace.setBusy(false);
      }
    }

    async send(payload = this.workspace.payload(), submitOptions = {}) {
      if (this.pendingSurfaceBinding?.targetRevision === this.targetRevision) return null;
      // An attachment-only message still names what it sends, so it has a text part.
      const attachmentText = composerPayloadContentParts(payload).filter(part => part.type === "text")
        .map(part => String(part.text || "")).join("\n").trim();
      if (!String(payload?.text || payload?.plainText || "").trim() && attachmentText) {
        payload = { ...payload, text: attachmentText, plainText: attachmentText };
      }
      if (!String(payload?.text || payload?.plainText || "").trim()) return null;
      const view = this.conversationView();
      if (view?.send && !String(payload.text || payload.plainText || "").startsWith("/")) return view.send(payload, submitOptions, this);
      if (this.options.resolveBeforeSend && (!this.target().resident_id || this.options.resourceProjectContext)) {
        if (this.options.resourceProjectContext && this.projectContext?.selection_required && !this.selectedProjectId) {
          this.projectContextControl?.querySelector("select")?.focus();
          throw new Error(window.PortalI18n.t("请选择讨论背景项目，或选择仅当前资源。"));
        }
        const prepared = await this.prepareSurfaceResident(this.options.resolveBeforeSend, payload);
        if (!prepared) return null;
        if (prepared.draftChanged) submitOptions = { ...submitOptions, clear: false };
      }
      const target = this.workspace.target();
      const content = String(payload?.text || payload?.plainText || "").trim();
      if (!target.resident_id || !content) return null;
      const submittedTarget = normalizeResidentTarget({
        ...target,
        title: this.detail?.resident?.title || target.title,
      });
      const pending = {
        scope: residentSessionScope(target),
        messageId: "",
        promise: null,
        stopPromise: null,
      };
      // A quote names only the quoted message; the platform fills in its author and excerpt (decision_c524c775e0be).
      const quote = content.startsWith("/") || submitOptions.quote === false ? null : submitOptions.quote || this.workspace.quote();
      // A correction written from a running subagent's card goes into the current turn once sent.
      const steer = this.subagentSteer?.scope === residentSessionScope(target) && content.includes(this.subagentSteer.prefix)
        ? this.subagentSteer
        : null;
      if (steer) this.subagentSteer = null;
      const initialContext = this.initialContext;
      const submission = this.workspace.submit(async (submitted, context) => {
        pending.messageId = context.messageIdentity;
        this.pendingTurnSubmissions.set(context.messageIdentity, pending);
        this.refreshPendingTurnStopCapability();
        const contentParts = composerPayloadContentParts(submitted);
        if (refCount(submitted.refs)) {
          contentParts.push({ type: "context_reference", context: refsPayload(submitted.refs) });
        }
        const submittedDetail = this.detail;
        return window.PortalResidentProtocol.sendInput({
          lineage_id: target.lineage_id,
          resident_id: target.resident_id,
          message: {
            message_id: context.messageIdentity,
            role: "user",
            content_parts: contentParts,
            ...(quote ? { quote: { message_id: quote.message_id } } : {}),
          },
        }, {
          preview: quote ? { quote } : {},
          prepare: async (body, snapshot) => {
            if (submitOptions.includeContext === false) return;
            const currentContext = await this.options.submissionContext?.(submittedTarget, submittedDetail);
            const firstMessage = !(snapshot?.messages || []).some(item => messageRole(item) === "human");
            if (currentContext || (initialContext && (firstMessage || this.options.resourceProjectContext))) {
              body.message.content_parts.push({ type: "context_reference", context: currentContext || initialContext });
            }
          },
        });
      }, {
        payload,
        historyText: String(payload?.plainText || content).trim(),
        rememberHistory: submitOptions.rememberHistory,
        messageIdentity: submitOptions.messageIdentity,
        clear: submitOptions.clear,
        optimistic: true,
        focus: submitOptions.focus,
        clearRefsOnSuccess: submitOptions.clearRefsOnSuccess !== false,
        onSuccess: (result, context) => {
          pending.acknowledged = true;
          if (context.scope === this.workspace.sessionScope()) {
            this.initialContext = null;
            this.workspace.quotaSubmitted(context.messageIdentity);
          }
          if (steer) this.sendSubagentSteerNow(target, context.messageIdentity);
          // Host callbacks describe the submitted conversation even if this
          // Editor was retargeted while waiting for its acknowledgement.
          const sentContext = { ...context, target: submittedTarget };
          this.options.onAcknowledgement?.(result, sentContext, this);
          this.options.onSent?.(result, this, sentContext);
        },
        onRollback: (error, context) => {
          const snapshot = this.snapshot();
          if (snapshot?.resident_id === target.resident_id) this.confirmSubmittedDraft(snapshot, context.scope);
          return this.options.onRollback?.(error, context, this);
        },
      });
      pending.promise = submission;
      try {
        return await submission;
      } finally {
        if (!pending.acknowledged) this.pendingTurnSubmissions.delete(pending.messageId);
        this.refreshPendingTurnStopCapability();
      }
    }

    async stop() {
      if (this.familyStatusFamily) return this.stopFamily();
      const target = this.workspace.target();
      const snapshot = this.protocol?.snapshot?.() || {};
      const pending = this.pendingTurnForTarget(target);
      const messageId = String(pending?.messageId || snapshot?.state?.active_message_id || "").trim();
      if (!target.resident_id || !messageId) return null;
      const scope = residentSessionScope(target);
      if (this.stopRequest?.scope === scope && this.stopRequest.messageId === messageId) {
        return this.stopRequest.promise;
      }
      // This is this Editor's pending action, not a persisted message or an
      // optimistic change to the Resident's authoritative work/input state.
      const request = { scope, messageId, cursor: Number(snapshot.cursor || 0), promise: null };
      this.stopRequest = request;
      this.refreshPendingTurnStopCapability();
      request.promise = this.requestStop(target, pending, messageId).then(result => {
        if ((!result || ["completed", "failed", "cancelled"].includes(result.input_state?.state)) && this.stopRequest === request) {
          this.stopRequest = null;
          this.refreshPendingTurnStopCapability();
        }
        return result;
      }).catch(error => {
        if (this.stopRequest === request) {
          this.stopRequest = null;
          this.refreshPendingTurnStopCapability();
        }
        throw error;
      });
      return request.promise;
    }

    // A facade's Stop stops every request shown here at once, so it asks first and
    // points to each request's own Stop: each running request is stopped at its
    // member, each one being routed is withdrawn. Solo-hidden members keep working.
    async stopFamily() {
      const target = this.target();
      const snapshot = this.protocol?.snapshot?.() || {};
      const { active, waiting } = familyExecution(snapshot);
      if (!target.resident_id || !active.length) return null;
      const counts = new Map();
      active.forEach(request => {
        const label = request.state === "routing" ? window.PortalI18n.t("正在选择成员") : request.member;
        counts.set(label, (counts.get(label) || 0) + 1);
      });
      const preferences = snapshot.family_facade?.chat_preferences || {};
      const filtered = Boolean(preferences.solo_member_id);
      const confirmed = await window.PortalUI.confirm({
        title: window.PortalI18n.t("停止这里显示的全部请求？"),
        message: window.PortalI18n.text`这个 Stop 会一次停止这里正在执行的全部 ${active.length} 条请求：成员正在处理的停止本轮，正在选择成员的撤回。`,
        description: [
          window.PortalI18n.t("只想停止某位成员时，请取消，再点那条请求状态栏里的“停止”。"),
          filtered ? window.PortalI18n.t("Solo 视图以外的成员不受影响。") : "",
          waiting ? window.PortalI18n.text`排队中的 ${waiting} 条请求不受影响，会照常开始；需要时可以逐条撤回。` : "",
        ].filter(Boolean).join(" "),
        metadata: [...counts].map(([label, count]) => ({ label, value: `${count} 条` })),
        confirmLabel: window.PortalI18n.t("全部停止"),
        tone: "danger",
      });
      if (!confirmed) return null;
      return this.runAction(async () => {
        const results = await Promise.allSettled(active.map(request => window.PortalResidentProtocol.cancelInput(
          { lineage_id: target.lineage_id, resident_id: target.resident_id, message_id: request.message_id })));
        const failed = results.filter(result => result.status === "rejected");
        if (failed.length === results.length) throw failed[0].reason;
        if (failed.length) {
          window.PortalUI?.toast?.(`已停止 ${results.length - failed.length} 条，另有 ${failed.length} 条没有停止：${failed[0].reason?.message || failed[0].reason}`, "warning");
        }
        return results;
      });
    }

    async requestStop(target, pending, messageId) {
      if (pending?.messageId) {
        if (pending.stopPromise) return pending.stopPromise;
        pending.stopPromise = (async () => {
          try {
            await pending.promise;
          } catch (_error) {
            return null;
          }
          if (pending.scope !== residentSessionScope(this.workspace.target())) return null;
          return window.PortalResidentProtocol.cancelInput({
            lineage_id: target.lineage_id,
            resident_id: target.resident_id,
            message_id: pending.messageId,
          });
        })().catch(error => {
          pending.stopPromise = null;
          throw error;
        });
        return pending.stopPromise;
      }
      return window.PortalResidentProtocol.cancelInput({
        lineage_id: target.lineage_id,
        resident_id: target.resident_id,
        message_id: messageId,
      });
    }

    // Hover hosts change presentation without resizing the mounted workspace.
    setPresented(presented) {
      this.presented = Boolean(presented);
      this.workspace.controller.setRoundRailPresented(this.presented);
      this.readObserver.schedule();
    }
    target() { return this.workspace.target(); }
    surface() { return this.surfaceTarget; }
    currentDetail() { return this.detail; }
    sessionScope() { return this.workspace.sessionScope(); }
    snapshot() { return this.protocol?.snapshot?.() || this.pendingSnapshot; }
    restore(saved = {}) {
      const target = normalizeResidentTarget(saved.target || {});
      if (!target.resident_id) return;
      // Restore only the Editor binding. Conversation data and permissions must
      // come from a new server read, never from the saved protocol snapshot.
      this.workspace.setTarget(target);
      this.setResident(target, { load: true }).catch(() => {});
    }
    isConversationResetPending() {
      return Boolean(
        this.conversationResetInFlight
        && this.conversationResetScope === this.workspace.sessionScope()
      );
    }
    attachments() { return this.workspace.attachments(); }
    setBusy(value) { return this.workspace.setBusy(value); }
    setStatus(value) { return this.workspace.setStatus(value); }
    updateControls() { return this.workspace.updateControls(); }
    destroy() {
      this.displayActions.clear();
      this.workspace.root?.removeEventListener("click", this.openDisplayAction);
      this.readObserver.destroy();
      this.updateFamilyStatus(null);
      this.selectionController?.destroy();
      this.surfaceRevision += 1;
      this.targetRevision += 1;
      this.unsubscribeProjection?.();
      this.unsubscribeProjection = null;
      this.pendingTurnSubmissions.clear();
      this.pendingProtocol?.destroy?.();
      this.pendingProtocol = null;
      this.protocol?.destroy?.();
      this.protocol = null;
      this.workspace.destroy();
      this.questions.destroy();
    }
  }

  function createResidentPanel(options = {}) {
    return new ResidentChatPanel(options);
  }

  window.PortalChatWorkspace = {
    workspaceTitleText,
    residentHandoffParts,
    messageRole,
    messageQuoteExcerpt,
    messageQuotable,
    residentMessageFooter,
    noticeQueueCleared,
    formatTokenCount,
    residentMessageBody,
    requestProgressHtml,
    messageAttachmentRefHtml,
    resourceSupportsTextPreview,
    loadResourcePreview,
    bindResourceChips,
    renderMarkdownWithAttachmentRefs,
    normalizeMessageStream,
    newMessageIdentity,
    messageIdentity,
    openImagePreview,
    closeImagePreview,
    bindImagePreview,
    attachmentKind,
    normalizeComposerAttachments,
    inputMediaPayload,
    composerPayloadContentParts,
    persistedDraftAttachments,
    composerAttachmentPlaceholder,
    insertComposerAttachmentRef,
    removeComposerAttachmentRef,
    refreshComposerAttachmentRefs,
    serializeComposerInput,
    setComposerDraftInput,
    renderComposerAttachmentTray,
    bindComposerAttachmentActions,
    inputText,
    setInputText,
    createDraftStore,
    insertPlainText,
    handleAttachmentPaste,
    handleAttachmentDrop,
    handleAttachmentDragOver,
    bindWorkspaceComposer,
    normalizeRefs,
    refCount,
    refsPayload,
    messageListHtml,
    createMessageSelectionController,
    defaultWorkspaceUpload,
    residentRuntimeStatusText,
    residentRuntimeSettingRows,
    showResidentBackendNotices,
    createRuntimeSettingsDialog,
    notifyRuntimeSettingsSaved,
    createRuntimePanel,
    createSessionRestartDialog,
    openFamilyStatus,
    mountFamilyStatus,
    residentAgentHarnessSettings,
    residentHarnessMenuHtml,
    mountResidentHarnessPanel,
    residentSessionScope,
    openResidentForwardDialog,
    createWorkspace,
    residentProtocolMessageToWorkspace,
    projectResidentConversation,
    loadResidentConversation,
  };
  const panelPackage = {
    type: "chat",
    version: 1,
    component: "PortalChatWorkspace.ResidentChatPanel",
    presentation: { title: window.PortalI18n.t("Chat Workspace"), icon: "chat" },
    sizing: { minWidth: window.PortalUIPrimitives.panelSizing.conversationMinWidth, minHeight: 220 },
    instances: "multiple",
    capabilities: ["conversation", "runtime-settings", "references", "snapshot", "restore"],
    behavior: { canHide: true, canCollapse: true, canMove: true, closable: true },
    context: { channels: ["conversationTarget", "resident", "residentId", "runtime"] },
    commands: [{
      id: "send",
      title: window.PortalI18n.t("发送 Chat 消息"),
      capability: "conversation",
      execute: ({ panel, args }) => panel.send(args?.payload),
    }, {
      id: "stop",
      title: window.PortalI18n.t("停止 Chat 任务"),
      capability: "conversation",
      execute: ({ panel }) => panel.stop(),
    }, {
      id: "refresh",
      title: window.PortalI18n.t("刷新 Chat Workspace"),
      capability: "conversation",
      execute: ({ panel }) => panel.reload(),
    }],
    persistence: {
      schemaVersion: 2,
      serialize: (_snapshot, { runtime }) => ({ target: runtime.target() }),
    },
    create: createResidentPanel,
  };
  window.PortalChatWorkspace.panelPackage = Object.freeze(panelPackage);
  if (window.PortalWorkbench) {
    if (typeof window.PortalWorkbench.registerPanelPackage !== "function") {
      throw new Error("PortalChatWorkspace requires the PortalWorkbench Panel Package registry.");
    }
    window.PortalWorkbench.registerPanelPackage(panelPackage);
  }
  requireImageEditor().catch(error => window.PortalUI.toast(error.message, "error"));
}());
