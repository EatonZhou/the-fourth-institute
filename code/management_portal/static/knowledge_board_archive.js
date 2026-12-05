// The page keeps the IDs of this archive's inputs. Messages and resource cards come
// from the signed-in user's input-scoped Resident conversation.
let archiveRequest = null;
let visibleArchive = false;
let archiveWatchers = [];

function archiveScope(resident) {
  return "knowledgeArchive:" + JSON.stringify([portalUsername, resident]);
}

function archiveSavedInputs(scope) {
  try {
    const saved = JSON.parse(sessionStorage.getItem(scope) || "[]");
    return Array.isArray(saved) ? saved.filter(id => typeof id === "string") : [];
  } catch {
    return [];
  }
}

function stopArchiveWatches() {
  for (const stream of archiveWatchers) stream.close("archive_closed");
  archiveWatchers = [];
  archiveOpenGeneration++;
}

function renderArchiveMessages(request) {
  const messages = request.ids.flatMap(id => request.messages.get(id) || []);
  archiveChatWorkspace.setMessages(messages.map(window.PortalChatWorkspace.residentProtocolMessageToWorkspace));
}

async function followArchiveInput(request, input) {
  const generation = archiveOpenGeneration;
  const current = () => visibleArchive && request === archiveRequest && generation === archiveOpenGeneration;
  const args = {resident_id: request.resident, input_message_id: input};
  let dirty = false;
  let reading = false;
  async function refresh() {
    dirty = true;
    if (reading) return;
    reading = true;
    try {
      while (current() && dirty) {
        dirty = false;
        const snapshot = await window.PortalInstructionClient.execute("GetConversation", {...args, history_limit: 200});
        if (!current()) return;
        request.messages.set(input, snapshot.messages || []);
        renderArchiveMessages(request);
        if (!request.started.has(input)) {
          const stream = window.PortalInstructionClient.watch("WatchConversationEvents",
            {...args, after_cursor: snapshot.cursor || 0}, items => {
              if (items.some(item => (item.event && !item.event.payload_omitted) || item.snapshot_required)) refresh().catch(alertError);
            });
          request.started.add(input);
          archiveWatchers.push(stream);
          stream.done.catch(error => { if (current()) alertError(error); });
        }
      }
    } finally {
      reading = false;
    }
  }
  await refresh();
}

function createArchiveWorkspace() {
  const chat = window.PortalChatWorkspace;
  return chat.createWorkspace({
    root: el.archiveChatWorkspace,
    id: "knowledgeArchiveChat",
    draftOwner: () => portalUsername,
    historyScope: () => archiveScope(document.body.dataset.archiveResident),
    attachmentUploadContext: () => ({resident_id: document.body.dataset.archiveResident}),
    renderMessageBody: chat.residentMessageBody,
    renderMessageFooter: chat.residentMessageFooter,
    enableLinkPreview: true,
    onSend: (payload, editor) => {
      const request = archiveRequest;
      if (!request) return;
      const previous = request.ids.at(-1);
      const reply = request.messages.get(previous)?.at(-1)?.message_id || previous;
      editor.submit(async (submitted, context) => {
        const id = context.messageIdentity;
        await window.PortalInstructionClient.execute("DeliverMessage", {
          resident_id: request.resident,
          context_policy: "fresh",
          message: {message_id: id, content_parts: chat.composerPayloadContentParts(submitted),
            ...(reply ? {quote: {message_id: reply}} : {})},
        }, {idempotencyKey: id});
        if (request !== archiveRequest) return;
        if (!request.ids.includes(id)) request.ids.push(id);
        try { sessionStorage.setItem(request.scope, JSON.stringify(request.ids)); } catch {}
        if (visibleArchive) followArchiveInput(request, id).catch(alertError);
      }, {payload, optimistic: true}).catch(alertError);
    },
    onError: alertError,
  });
}

async function openArchiveModal() {
  const selectedText = window.getSelection()?.toString().trim();
  const resident = document.body.dataset.archiveResident;
  stopArchiveWatches();
  visibleArchive = true;
  archiveDialogController.open();
  el.archiveChatWorkspace.hidden = !resident;
  el.archiveSub.textContent = resident ? "" : window.PortalI18n.t("尚未配置知识归档 Resident");
  if (!resident) return;
  const scope = archiveScope(resident);
  if (!archiveRequest || archiveRequest.scope !== scope || selectedText) {
    archiveRequest = {scope, resident, ids: selectedText ? [] : archiveSavedInputs(scope), messages: new Map()};
    if (selectedText) {
      try { sessionStorage.removeItem(scope); } catch {}
    }
  }
  archiveRequest.started = new Set();
  archiveChatWorkspace.applyContract({composer: {can_send: true, can_attach: true, refs_enabled: false,
    placeholder: window.PortalI18n.t("输入或附上归档材料，说明目标项目和归档要求"), history_scope: scope}, messages: []});
  archiveChatWorkspace.restoreDraft();
  if (selectedText) {
    const text = [archiveChatWorkspace.draftText().trimEnd(), selectedText].filter(Boolean).join("\n\n");
    archiveChatWorkspace.setDraftText(text, archiveChatWorkspace.attachments());
  }
  await Promise.all(archiveRequest.ids.map(id => followArchiveInput(archiveRequest, id)));
}

function finalizeArchiveClose() {
  visibleArchive = false;
  stopArchiveWatches();
  archiveChatWorkspace.saveDraft({immediate: true});
}

function closeArchiveModal() {
  archiveDialogController.close();
}
