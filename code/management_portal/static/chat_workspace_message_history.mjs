import PortalChatWorkspaceMessageContent from "./chat_workspace_message_content.mjs";
export default (() => {
  // One Workspace's way back through its conversation. The load-earlier button
  // asks the host for the page before; the Fork card reads the compaction the
  // Fork opened with, once, when it is first opened; a message is revealed by
  // loading earlier pages until it is there. The message being written can
  // quote one message per conversation, shown in the quote bar, and a sent
  // message's quote block goes to the message it quotes. A failed click goes to
  // the host's onError, or else to a toast.
  const DEPENDENCIES = Object.freeze([
    "bindResourceChips", "composerQuoteHtml", "currentController", "els", "draftScope", "historyScope", "inheritanceCardHtml", "prepareMessageNavigation",
    "messageRenderKey", "messageQuoteExcerpt", "messageQuotable", "messageRole", "contractResidentId", "isFollowing", "options", "projection", "groups", "updateFollow", "toggleMessageFold",
  ]);

  function createMessageHistory(dependencies) {
    const missing = DEPENDENCIES.filter(name => dependencies?.[name] === undefined);
    if (missing.length) throw new Error(`PortalChatWorkspaceMessageHistory is missing: ${missing.join(", ")}`);
    const {
      bindResourceChips, composerQuoteHtml, currentController, els, draftScope, historyScope, inheritanceCardHtml, prepareMessageNavigation,
      messageRenderKey, messageQuoteExcerpt, messageQuotable, messageRole, contractResidentId, isFollowing, options, projection, groups, updateFollow, toggleMessageFold,
    } = dependencies;

    let destroyed = false;
    let revealRevision = 0;
    const cancelMessageNavigation = () => { revealRevision += 1; };
    const cancelForReadingKey = event => {
      if (['ArrowUp', 'ArrowDown', 'PageUp', 'PageDown', 'Home', 'End'].includes(event.key)) cancelMessageNavigation();
    };
    for (const name of ['wheel', 'touchstart', 'pointerdown']) els.messages?.addEventListener(name, cancelMessageNavigation, { passive: true });
    els.messages?.addEventListener('keydown', cancelForReadingKey);
    const reportError = error => {
      if (options.onError) options.onError(error);
      else window.PortalUI?.toast?.(error?.message || String(error), "error");
    };

    // The scroll box can extend under the frosted title. Navigate relative
    // to the visible frame shared with the round rail.
    const readingFrame = () => (els.messages.closest(".chatRoundViewport") || els.messages).getBoundingClientRect();
    // Shows a message of this conversation, loading earlier history until it is there.
    const revealMessage = async (messageId, { alignStart = false } = {}) => {
      const key = String(messageId || "").trim();
      if (!key || !els.messages) return false;
      const scope = historyScope();
      const revision = ++revealRevision;
      const find = () => els.messages.querySelector(`.messageList > [data-message-key="${CSS.escape(key)}"]`);
      let row = find();
      while (!row) {
        if (!options.onLoadOlder || !projection.options?.history?.can_load_older) break;
        const before = `${projection.items.length}:${messageRenderKey(projection.items[0] || {})}`;
        await options.onLoadOlder(currentController());
        await new Promise(resolve => window.requestAnimationFrame(resolve));
        if (destroyed || historyScope() !== scope || revision !== revealRevision) return false;
        row = find();
        if (!row && before === `${projection.items.length}:${messageRenderKey(projection.items[0] || {})}`) break;
      }
      if (row?.dataset.workGroupId && groups.workCollapsed(row.dataset.workGroupId)) {
        els.messages.querySelector(`[data-portal-work-group-toggle="${CSS.escape(row.dataset.workGroupId)}"]`)?.click();
        row = find();
      }
      if (row?.hidden && row.dataset.agentGroupId) {
        els.messages.querySelector(`[data-portal-agent-group-toggle="${CSS.escape(row.dataset.agentGroupId)}"]`)?.click();
        row = find();
      }
      if (!row || row.hidden) {
        window.PortalUI?.toast?.("这条消息已不在当前对话中。", "warning");
        return false;
      }
      const fold = row.querySelector('[data-message-fold-toggle][aria-expanded="false"]');
      if (fold) toggleMessageFold(fold);
      prepareMessageNavigation();
      const box = row.getBoundingClientRect();
      const view = readingFrame();
      els.messages.scrollTop += box.top - view.top - (alignStart ? 12 : Math.max(12, (view.height - box.height) / 2));
      updateFollow();
      row.classList.remove("messageQuoteTarget");
      void row.offsetWidth;
      row.classList.add("messageQuoteTarget");
      window.setTimeout(() => row.classList.remove("messageQuoteTarget"), 1600);
      return true;
    };

    // Navigate the rendered conversation, independently of the composer's input
    // history. Keep a message cursor because scrolling clamps near either end.
    let userMessageCursor = null;
    const navigateUserMessage = direction => {
      if (destroyed || !els.messages) return;
      const rows = Array.from(els.messages.querySelectorAll('.messageList > [data-message-key]')).filter(row => {
        const item = projection.get(row.dataset.messageKey);
        const sender = item?.origin?.sender?.kind;
        return item && messageRole(item) === "human" && (!sender || sender === "user");
      });
      const scope = historyScope();
      const cursor = userMessageCursor?.scope === scope
        && Math.abs(userMessageCursor.scrollTop - els.messages.scrollTop) < 1
        ? rows.findIndex(row => row.dataset.messageKey === userMessageCursor.key) : -1;
      let target;
      if (cursor >= 0) target = rows[cursor + direction];
      else if (isFollowing()) target = direction < 0 ? rows.at(-1) : null;
      else {
        const top = readingFrame().top + 12;
        const visibleRows = rows.filter(row => row.getClientRects().length);
        target = direction < 0
          ? visibleRows.filter(row => row.getBoundingClientRect().top < top - 1).at(-1)
          : visibleRows.find(row => row.getBoundingClientRect().top > top + 1);
      }
      if (!target) return;
      // The row already exists: reveal runs synchronously without loading pages.
      revealMessage(target.dataset.messageKey, { alignStart: true }).catch(reportError);
      userMessageCursor = { scope, key: target.dataset.messageKey, scrollTop: els.messages.scrollTop };
    };

    const loadOlder = button => {
      if (!options.onLoadOlder || button.disabled) return;
      button.disabled = true;
      button.textContent = window.PortalI18n.t("正在加载…");
      Promise.resolve(options.onLoadOlder(currentController())).catch(reportError).finally(() => {
        button.disabled = false;
        button.textContent = window.PortalI18n.t("加载更早消息");
      });
    };

    // One Fork card per conversation: whether its compaction is open, and what was read.
    let inheritanceView = null;
    const inheritanceViewFor = inheritance => {
      if (!inheritance || typeof inheritance !== "object") return null;
      const key = `${historyScope()}\n${inheritance.source_resident_id || ""}\n${inheritance.forked_from_at || ""}`;
      if (inheritanceView?.key !== key) inheritanceView = { key, expanded: false, status: "idle", compaction: null, error: "" };
      return inheritanceView;
    };
    const renderInheritanceCard = () => {
      const node = els.messages?.querySelector('.messageList > [data-message-key="__inheritance__"]');
      if (!node) return;
      const renderOptions = { ...options, ...projection.options };
      const template = document.createElement("template");
      template.innerHTML = inheritanceCardHtml(renderOptions.inheritance, inheritanceViewFor(renderOptions.inheritance), renderOptions).trim();
      if (template.content.firstElementChild) node.replaceWith(template.content.firstElementChild);
    };
    const toggleInheritedSummary = async () => {
      const view = inheritanceViewFor(projection.options?.inheritance);
      if (!view) return;
      view.expanded = !view.expanded;
      const load = view.expanded && !["loading", "ready"].includes(view.status) && options.onLoadInheritedContext;
      if (load) Object.assign(view, { status: "loading", error: "" });
      renderInheritanceCard();
      if (!load) return;
      try {
        const inheritance = await options.onLoadInheritedContext(currentController());
        const compaction = inheritance?.opening_compaction;
        Object.assign(view, compaction && typeof compaction === "object"
          ? { status: "ready", compaction }
          : { status: "error", error: window.PortalI18n.t("这次 Fork 已没有可读取的压缩。") });
      } catch (error) {
        Object.assign(view, { status: "error", error: error?.message || String(error) });
      }
      // An answer for another conversation's card leaves the card shown, and its focus, alone.
      if (inheritanceView === view) renderInheritanceCard();
    };

    // Personal navigation bookmarks belong to the viewer and this conversation,
    // independently of the server's messages and of the composition's quote.
    const pinHost = document.createElement("div");
    pinHost.className = "workspacePinnedMessages";
    pinHost.hidden = true;
    pinHost.title = window.PortalI18n.t("仅你可见，保存在当前浏览器");
    pinHost.setAttribute("aria-label", window.PortalI18n.t("置顶消息"));
    if (options.pinMessages) els.head?.after(pinHost);
    const pinKey = () => JSON.stringify(["portal.chat.pins.v1", window.PortalIdentity?.username?.() || "", historyScope()]);
    const readPins = () => {
      try {
        const pins = JSON.parse(window.localStorage.getItem(pinKey()) || "[]");
        return Array.isArray(pins) ? pins.filter(pin => pin && typeof pin.message_id === "string" && typeof pin.text === "string")
          .map(PortalChatWorkspaceMessageContent.displayQuote) : [];
      } catch (_) { return []; }
    };
    let pinSignature = "";
    const renderPinnedMessages = () => {
      if (!options.pinMessages) return;
      const pins = readPins();
      const signature = pinKey() + JSON.stringify(pins);
      if (signature === pinSignature) return;
      pinSignature = signature;
      const esc = window.PortalUIPrimitives.escapeHtml;
      pinHost.hidden = !pins.length;
      pinHost.innerHTML = pins.map(pin => window.PortalI18n.html`<div class="workspacePinnedMessage" data-pinned-id="${esc(pin.message_id)}">
        <button type="button" class="workspacePinnedJump" data-pinned-action="jump" title="跳到置顶消息"><span>置顶</span><span>${esc(pin.text)}</span></button>
        <button type="button" class="portalButton is-quiet is-compact" data-pinned-action="quote">引用回复</button>
        <button type="button" class="portalButton is-quiet is-compact" data-pinned-action="remove" aria-label="取消置顶" title="取消置顶">×</button>
      </div>`).join("");
    };
    const writePins = pins => {
      try {
        window.localStorage.setItem(pinKey(), JSON.stringify(pins));
        renderPinnedMessages();
        window.dispatchEvent(new CustomEvent("portal:chat-pins-changed"));
      } catch (error) { reportError(error); }
    };
    // Quoting and pinning resolve the exact same message, never a reply group or turn.
    const messageQuoteTarget = key => {
      const item = projection.get(String(key));
      if (!item || !messageQuotable(item)) return null;
      return { message_id: String(item.message_id),
        author_id: String(item.origin?.sender?.id || item.author_id
          || (messageRole(item) === "agent" ? contractResidentId() : "") || ""),
        text: messageQuoteExcerpt(item) };
    };
    const toggleMessagePin = key => {
      if (!options.pinMessages || !historyScope()) return;
      const target = messageQuoteTarget(key);
      if (!target) return;
      const id = target.message_id;
      const pins = readPins();
      writePins(pins.some(pin => pin.message_id === id) ? pins.filter(pin => pin.message_id !== id)
        : [...pins, target]);
    };
    const isMessagePinned = key => {
      const item = projection.get(String(key));
      return !!item && readPins().some(pin => pin.message_id === String(item.message_id || item.id || ""));
    };
    const onPinClick = event => {
      const button = event.target.closest("[data-pinned-action]");
      const id = button?.closest("[data-pinned-id]")?.dataset.pinnedId;
      const pin = readPins().find(pin => pin.message_id === id);
      if (!pin) return;
      if (button.dataset.pinnedAction === "jump") revealMessage(id).catch(reportError);
      if (button.dataset.pinnedAction === "quote") setQuote(pin);
      if (button.dataset.pinnedAction === "remove") writePins(readPins().filter(pin => pin.message_id !== id));
    };
    pinHost.addEventListener("click", onPinClick);
    window.addEventListener("storage", renderPinnedMessages);
    window.addEventListener("portal:chat-pins-changed", renderPinnedMessages);
    window.addEventListener(window.PortalIdentity?.eventName || "portal:identity-changed", renderPinnedMessages);

    // The displayed quote is restored and persisted by the composition's draft owner.
    const composerQuotes = new Map();
    const composerQuoteScope = () => historyScope() || draftScope() || "";
    const composerQuote = (scope = composerQuoteScope()) => composerQuotes.get(scope) || null;
    const restoreQuote = (quote, scope = composerQuoteScope()) => {
      if (quote) composerQuotes.set(scope, quote);
      else composerQuotes.delete(scope);
    };
    // The quote bar shows the quote of the conversation shown.
    const renderComposerQuote = () => {
      renderPinnedMessages();
      const host = els.composer?.querySelector("[data-composer-quote-host]");
      if (!host) return;
      const quote = composerQuote();
      const messageId = quote ? quote.message_id : "";
      if ((host.dataset.composerQuote || "") === messageId) return;
      host.dataset.composerQuote = messageId;
      host.innerHTML = quote ? composerQuoteHtml(quote, options) : "";
      if (quote) bindResourceChips(host, options);
      host.hidden = !quote;
      if (quote) window.PortalUIPrimitives?.mountIcons?.(host);
    };
    const setQuote = quote => {
      const scope = composerQuoteScope();
      const messageId = String(quote?.message_id || "").trim();
      const text = String(quote?.text || "").trim();
      if (!scope || !messageId || !text) return false;
      composerQuotes.set(scope, { message_id: messageId, author_id: String(quote.author_id || ""), text });
      renderComposerQuote();
      currentController()?.saveDraft();
      els.input?.focus?.();
      return true;
    };
    // Drops a conversation's quote; given a message ID, only while it still quotes that message.
    const clearQuote = ({ scope = composerQuoteScope(), messageId = "" } = {}) => {
      const current = composerQuotes.get(scope);
      if (!current || (messageId && current.message_id !== messageId)) return false;
      composerQuotes.delete(scope);
      renderComposerQuote();
      currentController()?.clearDraftQuote(scope, current.message_id);
      return true;
    };

    const handleMessagesClick = event => {
      if (event.target.closest("[data-chat-inheritance-summary]")) {
        event.preventDefault();
        toggleInheritedSummary().catch(reportError);
        return;
      }
      const quote = event.target.closest("[data-message-quote]");
      if (quote) {
        event.preventDefault();
        revealMessage(quote.dataset.messageQuote).catch(reportError);
        return;
      }
      const older = event.target.closest("[data-workspace-load-older]");
      if (older) loadOlder(older);
    };
    const handleComposerClick = event => {
      if (!event.target.closest("[data-composer-quote-cancel]")) return;
      event.preventDefault();
      clearQuote();
      els.input?.focus?.();
    };
    els.messages?.addEventListener("click", handleMessagesClick);
    els.composer?.addEventListener("click", handleComposerClick);
    // A destroyed Workspace answers none of these clicks, and a reveal under way stops.
    const destroyMessageHistory = () => {
      cancelMessageNavigation();
      for (const name of ['wheel', 'touchstart', 'pointerdown']) els.messages?.removeEventListener(name, cancelMessageNavigation);
      els.messages?.removeEventListener('keydown', cancelForReadingKey);
      pinHost.remove();
      window.removeEventListener("storage", renderPinnedMessages);
      window.removeEventListener("portal:chat-pins-changed", renderPinnedMessages);
      window.removeEventListener(window.PortalIdentity?.eventName || "portal:identity-changed", renderPinnedMessages);
      destroyed = true;
      els.messages?.removeEventListener("click", handleMessagesClick);
      els.composer?.removeEventListener("click", handleComposerClick);
    };

    return {
      revealMessage, cancelMessageNavigation, navigateUserMessage, inheritanceViewFor, composerQuote, renderComposerQuote, setQuote, clearQuote, messageQuoteTarget, toggleMessagePin, isMessagePinned, renderPinnedMessages, destroyMessageHistory, restoreQuote,
    };
  }

  return Object.freeze({ createMessageHistory, dependencies: DEPENDENCIES });
})();
