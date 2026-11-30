// Generated from the matching .mjs by build_portal_classic_scripts.py.
(() => {
  const PortalChatWorkspaceRefs = window.PortalChatWorkspaceRefs;

window.PortalChatWorkspaceComposerDrafts ??= (() => {
  // One Workspace's drafts: the message being written, saved per conversation
  // (decision_f560803947c6). An edit is saved after a pause, and at once when
  // the page is hidden or left, the conversation changes or the Workspace is
  // destroyed; a composition that was only loaded, shown or cleared is not an
  // edit and is not written. A send that fails is kept as the draft of the
  // message it tried to send until that message turns out to have arrived.
  // Draft identity, recovery and restoration belong to this mounted owner.
  // The composer supplies a snapshot; no other owner can mutate this state.
  const DEPENDENCIES = Object.freeze([
    "store", "capture", "normalizeWorkspaceDraft", "workspaceDraftHasContent",
  ]);

  function createComposerDrafts({ store: draftStore, capture, normalizeWorkspaceDraft, workspaceDraftHasContent }) {
    let activeDraftScope = "";
    let recoveredSubmission = null;
    let restoringDraft = false;
    let destroyed = false;
    const draftScope = () => activeDraftScope;
    const discardRecovery = () => { recoveredSubmission = null; };
    const withoutDraftSaving = callback => {
      const restoring = restoringDraft;
      restoringDraft = true;
      try { return callback(); } finally { restoringDraft = restoring; }
    };
    // What the composition was when it was last loaded or saved.
    let draftBaseline = null;

    const draftContentSignature = draft => JSON.stringify({
      text: draft.text,
      attachments: draft.attachments,
      refs: draft.refs,
      quote: draft.quote || null,
    });
    const draftSignatures = draft => ({
      content: draftContentSignature(draft),
      submission: draft.submitted_message_id || "",
      view: JSON.stringify({ selection: draft.selection, input_height: draft.input_height }),
    });
    // The composition shown, as a draft. It belongs to a recovered send only
    // while its content is what that send tried to send.
    const captureWorkspaceDraft = () => {
      const draft = capture();
      if (recoveredSubmission?.content !== draftContentSignature(draft)) {
        recoveredSubmission = null;
      }
      return { ...draft, submitted_message_id: recoveredSubmission?.messageId || "" };
    };
    // The composition shown is now the saved one; only later edits are saved.
    const markDraftSaved = () => {
      draftBaseline = draftSignatures(captureWorkspaceDraft());
    };
    const saveActiveDraft = ({ immediate = false } = {}) => {
      if (destroyed || restoringDraft || !activeDraftScope) return;
      const draft = captureWorkspaceDraft();
      const signature = draftSignatures(draft);
      // Loading, hiding and destroying an untouched composition are not edits.
      // Selection/layout changes may only update the draft they belong to.
      if (
        signature.content !== draftBaseline?.content
        || signature.submission !== draftBaseline?.submission
        || (signature.view !== draftBaseline?.view
          && signature.content === draftContentSignature(draftStore.read(activeDraftScope)))
      ) {
        draftStore.schedule(activeDraftScope, draft);
      }
      draftBaseline = signature;
      if (immediate) draftStore.flush(activeDraftScope);
    };
    const saveDraftBeforePageLeave = () => saveActiveDraft({ immediate: true });
    const saveDraftWhenHidden = () => {
      if (document.visibilityState === "hidden") saveDraftBeforePageLeave();
    };
    window.addEventListener("pagehide", saveDraftBeforePageLeave);
    document.addEventListener("visibilitychange", saveDraftWhenHidden);

    // Saves the draft of the conversation being left and returns the draft of
    // `scope`, which becomes the conversation shown. The caller loads it and
    // then marks it saved.
    const openDraftScope = scope => {
      if (activeDraftScope && activeDraftScope !== scope) saveActiveDraft({ immediate: true });
      activeDraftScope = scope;
      const draft = draftStore.read(scope);
      recoveredSubmission = draft.submitted_message_id
        ? { messageId: draft.submitted_message_id, content: draftContentSignature(draft) }
        : null;
      return draft;
    };
    const clearActiveDraft = () => {
      if (activeDraftScope) draftStore.clear(activeDraftScope);
      markDraftSaved();
    };
    // A host clears a conversation's draft, if `expected` is given only while it is that draft.
    const clearDraft = (scope, expected = null) => {
      if (expected && draftContentSignature(draftStore.read(scope)) !== draftContentSignature(normalizeWorkspaceDraft(expected))) return false;
      draftStore.clear(scope);
      if (scope === activeDraftScope) markDraftSaved();
      return true;
    };
    const clearDraftQuote = (scope, messageId) => {
      if (scope === activeDraftScope) {
        saveActiveDraft({ immediate: true });
        return;
      }
      const draft = draftStore.read(scope);
      if (draft.quote?.message_id === messageId) draftStore.write(scope, { ...draft, quote: null });
    };

    // A send that failed in the conversation shown: the input, put back, is
    // kept as the draft of the message it tried to send.
    const recoverSubmission = messageId => {
      recoveredSubmission = {
        messageId,
        content: draftContentSignature(captureWorkspaceDraft()),
      };
      saveActiveDraft({ immediate: true });
    };
    // A send that failed after its conversation was left is kept there, unless
    // that conversation has a draft again.
    const keepSubmissionDraft = (scope, draft, messageId) => {
      if (!workspaceDraftHasContent(draftStore.read(scope))) {
        draftStore.write(scope, { ...draft, submitted_message_id: messageId });
      }
    };
    // Messages that arrived: a draft kept for one of them goes. Returns whether
    // the composition shown is that recovered send, unedited, for the caller to clear.
    const forgetConfirmedSubmission = (messageIds, scope) => {
      const accepted = new Set((messageIds || []).filter(Boolean));
      if (!accepted.size) return false;
      if (accepted.has(draftStore.read(scope).submitted_message_id)) draftStore.clear(scope);
      if (destroyed || activeDraftScope !== scope) return false;
      return accepted.has(captureWorkspaceDraft().submitted_message_id);
    };

    const destroyComposerDrafts = () => {
      if (destroyed) return;
      saveActiveDraft({ immediate: true });
      destroyed = true;
      window.removeEventListener("pagehide", saveDraftBeforePageLeave);
      document.removeEventListener("visibilitychange", saveDraftWhenHidden);
    };

    return {
      draftScope, discardRecovery, withoutDraftSaving, isDestroyed: () => destroyed,
      captureWorkspaceDraft, saveActiveDraft, markDraftSaved, openDraftScope, clearActiveDraft, clearDraft,
      recoverSubmission, keepSubmissionDraft, forgetConfirmedSubmission, destroyComposerDrafts, clearDraftQuote,
    };
  }

  function createSubmissionController({ drafts, composer, remember, newMessageIdentity }) {
    let sequenceNumber = 0;
    return { async submit(send, submitOptions = {}) {
      if (drafts.isDestroyed()) throw new Error("Cannot submit a destroyed Chat Workspace");
      const controller = composer.workspace();
      if (typeof send !== "function") throw new Error("workspace.submit requires a send function");
      const nextScope = composer.scope();
      if (nextScope && drafts.draftScope() !== nextScope) composer.restoreScope(nextScope);
      const scope = drafts.draftScope() || composer.scope();
      const sequence = ++sequenceNumber;
      const snapshot = composer.snapshot();
      const draftSnapshot = drafts.captureWorkspaceDraft();
      const payload = submitOptions.payload && typeof submitOptions.payload === "object"
        ? submitOptions.payload
        : composer.payload();
      const refsSnapshot = PortalChatWorkspaceRefs.refsPayload(payload.refs || composer.refs());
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
      if (submitOptions.clear !== false) composer.clear();
      if (optimistic && submitOptions.clear !== false) {
        composer.setRefs([]);
        composer.clearQuote({ scope });
        drafts.clearActiveDraft();
      }
      const submissionComposerSignature = () => JSON.stringify([
        composer.signature(), composer.quote(),
      ]);
      const submittedSignature = submissionComposerSignature();
      if (!optimistic && submitOptions.busy !== false) composer.setBusy(true);
      if (optimistic && submitOptions.focus !== false) composer.focus();
      let committed = false;
      const accept = () => {
        if (!drafts.isDestroyed() && !optimistic && submitOptions.clearRefsOnSuccess && drafts.draftScope() === scope) {
          const refsUnchanged = JSON.stringify(composer.refs()) === JSON.stringify(refsSnapshot);
          if (refsUnchanged) {
            composer.setRefs([]);
          }
          drafts.saveActiveDraft({ immediate: true });
        }
      };
      try {
        const result = await send(payload, context);
        committed = true;
        context.result = result;
        accept();
        if (submitOptions.rememberHistory !== false && historyDraftText) {
          remember(scope, {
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
        const sameScope = !drafts.isDestroyed() && drafts.draftScope() === scope;
        const composerUntouched = sameScope && submissionComposerSignature() === submittedSignature;
        if (!committed && !optimistic && submitOptions.clear !== false && sameScope && composerUntouched && sequenceNumber === sequence) {
          composer.restore(snapshot);
          composer.setRefs(refsSnapshot);
          drafts.recoverSubmission(context.messageIdentity);
        } else if (!committed && !optimistic && submitOptions.clear !== false && !sameScope) {
          drafts.keepSubmissionDraft(scope, draftSnapshot, context.messageIdentity);
        }
        if (!committed) await submitOptions.onRollback?.(error, context);
        else await submitOptions.onSuccessError?.(error, context);
        throw error;
      } finally {
        if (!drafts.isDestroyed() && !optimistic && submitOptions.busy !== false && sequenceNumber === sequence) composer.setBusy(false);
        if (!drafts.isDestroyed() && !optimistic && submitOptions.focus !== false && drafts.draftScope() === scope) composer.focus();
      }
    } };
  }

  return Object.freeze({ createComposerDrafts, createSubmissionController, dependencies: DEPENDENCIES });
})();
})();
