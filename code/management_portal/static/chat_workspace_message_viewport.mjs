export default (() => {
  // One Workspace's message viewport: which scrolls are the reader's (the wheel,
  // scroll keys, a scrollbar drag, a touch), following the tail, and the reading
  // place kept while Workbench Panels lay out. It listens on the message list and
  // the Workspace root from its creation; destroyMessageViewport stops that and
  // drops a pending restore.
  const DEPENDENCIES = Object.freeze([
    "els", "messageInstanceSelector", "messageNodeKey", "messageViewportAtTail", "root",
  ]);

  function createMessageViewport(dependencies) {
    const missing = DEPENDENCIES.filter(name => dependencies?.[name] === undefined);
    if (missing.length) throw new Error(`PortalChatWorkspaceMessageViewport is missing: ${missing.join(", ")}`);
    const {
      els, messageInstanceSelector, messageNodeKey, messageViewportAtTail, root, autoFollowTail = true,
    } = dependencies;

    let followingTail = autoFollowTail;
    let messageScrollGesturePending = false;
    let messageScrollPointerActive = false;
    let messageScrollTouchActive = false;
    const messageViewportMeasurable = () => !!(
      els.messages?.isConnected
      && els.messages.clientHeight > 0
      && els.messages.getClientRects().length
    );
    const syncMessageScrollMode = () => {
      els.messages?.classList.toggle("is-following-tail", followingTail);
      els.messages?.classList.toggle("is-reading-history", !followingTail);
    };
    const setFollowing = requested => {
      const value = autoFollowTail && requested;
      followingTail = value;
      if (pendingWorkbenchViewport && pendingWorkbenchViewport.followTail !== value) {
        if (value) pendingWorkbenchViewport.followTail = true;
        else dropPendingWorkbenchViewport();
      }
      syncMessageScrollMode();
    };
    const updateFollow = () => setFollowing(messageViewportAtTail(els.messages));
    syncMessageScrollMode();
    // Another conversation starts with no scroll gesture in progress.
    const resetMessageScrollGesture = () => {
      messageScrollGesturePending = false;
      messageScrollPointerActive = false;
      messageScrollTouchActive = false;
    };
    const expectMessageScrollFromGesture = () => {
      messageScrollGesturePending = true;
    };
    const endMessageScrollPointerGesture = () => {
      if (!messageScrollPointerActive) return;
      messageScrollPointerActive = false;
    };
    const handleMessageScrollPointerDown = event => {
      if (event.target !== els.messages) return;
      messageScrollPointerActive = true;
      expectMessageScrollFromGesture();
    };
    const beginMessageScrollTouchGesture = () => {
      messageScrollTouchActive = true;
      expectMessageScrollFromGesture();
    };
    const endMessageScrollTouchGesture = () => {
      messageScrollTouchActive = false;
    };
    const handleMessageScrollKeyDown = event => {
      if (!["ArrowUp", "ArrowDown", "PageUp", "PageDown", "Home", "End", " "].includes(event.key)) return;
      expectMessageScrollFromGesture();
    };
    const handleMessageViewportScroll = () => {
      if (!messageScrollGesturePending && !messageScrollPointerActive && !messageScrollTouchActive) return;
      if (!messageViewportMeasurable()) return;
      // A user scroll supersedes the viewport captured before a panel layout.
      // Otherwise its delayed restoration can snap a new reading position back.
      dropPendingWorkbenchViewport();
      updateFollow();
      workbenchAnchorKey = "";
      if (!messageScrollPointerActive && !messageScrollTouchActive) messageScrollGesturePending = false;
    };
    let workbenchAnchorKey = "";
    let pendingWorkbenchViewport = null;
    let workbenchViewportRestoreFrame = 0;
    let workbenchViewportSettleFrame = 0;
    let windowResizeFollowFrame = 0;
    // Forgets the viewport captured before a Workbench layout, with its restores.
    const dropPendingWorkbenchViewport = () => {
      window.cancelAnimationFrame(workbenchViewportRestoreFrame);
      window.cancelAnimationFrame(workbenchViewportSettleFrame);
      workbenchViewportRestoreFrame = 0;
      workbenchViewportSettleFrame = 0;
      if (!pendingWorkbenchViewport) return;
      els.messages.style.overflowAnchor = pendingWorkbenchViewport.overflowAnchorStyle;
      pendingWorkbenchViewport = null;
    };
    const captureReadingPosition = ({ reflow = false } = {}) => {
      // Tail following is restored against the new content height. Measuring
      // the outgoing view here forces layout after navigation changed its DOM.
      if (followingTail) {
        workbenchAnchorKey = "";
        return { followTail: true };
      }
      if (!messageViewportMeasurable()) return null;
      const viewportBox = els.messages.getBoundingClientRect();
      const rows = [...els.messages.querySelectorAll("[data-message-key]")]
        .filter(row => row.dataset.messageKey !== "__scroll_anchor__");
      const intersectsViewport = row => {
        const box = row.getBoundingClientRect();
        return box.height > 0 && box.bottom >= viewportBox.top + 1 && box.top < viewportBox.bottom;
      };
      const leadingEdgeVisible = row => {
        const box = row.getBoundingClientRect();
        return box.height > 0 && box.top >= viewportBox.top + 1 && box.top < viewportBox.bottom;
      };
      // On a content update, keep the offset into the row the reader sees at
      // the top. Appending text below it must not move the existing text.
      let anchor;
      if (reflow) {
        // Width changes rewrap text. Prefer a whole leading edge and reuse
        // it across consecutive layouts so reversing a resize returns to it.
        anchor = rows.find(row => workbenchAnchorKey && messageNodeKey(row) === workbenchAnchorKey && leadingEdgeVisible(row))
          || rows.find(leadingEdgeVisible);
      }
      anchor ||= rows.find(intersectsViewport);
      const anchorBox = anchor?.getBoundingClientRect();
      if (reflow) workbenchAnchorKey = messageNodeKey(anchor);
      const anchorProgress = reflow && anchorBox?.top < viewportBox.top && anchorBox.bottom > viewportBox.bottom
        ? (viewportBox.top - anchorBox.top) / anchorBox.height
        : null;
      return {
        followTail: followingTail,
        scrollTop: els.messages.scrollTop,
        anchor,
        anchorKey: messageNodeKey(anchor),
        anchorOffset: anchorBox ? anchorBox.top - viewportBox.top : 0,
        anchorProgress,
      };
    };
    const handleBeforeWorkbenchLayout = () => {
      // Several synchronous Workbench mutations may precede one painted layout.
      // Keep the first stable viewport, and the message it anchors, instead of
      // recapturing an already-clamped one, unless a user action or
      // history-scope change has since changed the authoritative tail-following
      // intent.
      if (pendingWorkbenchViewport) return;
      const position = captureReadingPosition({ reflow: true });
      // Hidden panels also receive layout events. Tail-following is an intent
      // we can restore later, but a hidden history reader has no measurable offset.
      if (!position && !followingTail) return;
      pendingWorkbenchViewport = {
        ...(position || { followTail: true }),
        overflowAnchorStyle: els.messages.style.overflowAnchor,
      };
      els.messages.style.overflowAnchor = "none";
    };
    const restoreWorkbenchViewport = snapshot => {
      if (!snapshot || !messageViewportMeasurable()) return;
      if (snapshot.followTail) {
        els.messages.scrollTop = els.messages.scrollHeight;
        return;
      }
      const keyedAnchor = snapshot.anchorKey
        ? els.messages.querySelector(messageInstanceSelector(snapshot.anchorKey))
        : null;
      const anchor = snapshot.anchor?.isConnected && els.messages.contains(snapshot.anchor)
        ? snapshot.anchor
        : keyedAnchor;
      if (anchor) {
        const viewportTop = els.messages.getBoundingClientRect().top;
        const anchorBox = anchor.getBoundingClientRect();
        const nextOffset = anchorBox.top - viewportTop;
        const targetOffset = snapshot.anchorProgress === null || snapshot.anchorProgress === undefined
          ? snapshot.anchorOffset
          : -snapshot.anchorProgress * anchorBox.height;
        els.messages.scrollTop += nextOffset - targetOffset;
        return;
      }
      els.messages.scrollTop = snapshot.scrollTop;
    };
    const handleWorkbenchResize = () => {
      if (!pendingWorkbenchViewport) return;
      window.cancelAnimationFrame(workbenchViewportRestoreFrame);
      window.cancelAnimationFrame(workbenchViewportSettleFrame);
      workbenchViewportRestoreFrame = window.requestAnimationFrame(() => {
        workbenchViewportRestoreFrame = 0;
        if (!pendingWorkbenchViewport || !messageViewportMeasurable()) return;
        const snapshot = pendingWorkbenchViewport;
        restoreWorkbenchViewport(snapshot);
        workbenchViewportSettleFrame = window.requestAnimationFrame(() => {
          workbenchViewportSettleFrame = 0;
          if (pendingWorkbenchViewport !== snapshot || !messageViewportMeasurable()) return;
          restoreWorkbenchViewport(snapshot);
          pendingWorkbenchViewport = null;
          els.messages.style.overflowAnchor = snapshot.overflowAnchorStyle;
        });
      });
    };
    // After the window resizes, a reader following the tail stays at it.
    const followTailAfterResize = () => {
      window.cancelAnimationFrame(windowResizeFollowFrame);
      if (!followingTail) return;
      windowResizeFollowFrame = window.requestAnimationFrame(() => {
        windowResizeFollowFrame = 0;
        if (followingTail && messageViewportMeasurable()) {
          els.messages.scrollTop = els.messages.scrollHeight;
        }
      });
    };
    const destroyMessageViewport = () => {
      els.messages?.removeEventListener("scroll", handleMessageViewportScroll);
      els.messages?.removeEventListener("wheel", expectMessageScrollFromGesture);
      els.messages?.removeEventListener("touchstart", beginMessageScrollTouchGesture);
      els.messages?.removeEventListener("touchmove", beginMessageScrollTouchGesture);
      els.messages?.removeEventListener("touchend", endMessageScrollTouchGesture);
      els.messages?.removeEventListener("touchcancel", endMessageScrollTouchGesture);
      els.messages?.removeEventListener("pointerdown", handleMessageScrollPointerDown);
      els.messages?.removeEventListener("keydown", handleMessageScrollKeyDown);
      window.removeEventListener("pointerup", endMessageScrollPointerGesture);
      window.removeEventListener("pointercancel", endMessageScrollPointerGesture);
      root.removeEventListener("portal:workbench-before-layout", handleBeforeWorkbenchLayout);
      root.removeEventListener("portal:workbench-resize", handleWorkbenchResize);
      window.cancelAnimationFrame(windowResizeFollowFrame);
      dropPendingWorkbenchViewport();
    };
    els.messages?.addEventListener("scroll", handleMessageViewportScroll, { passive: true });
    els.messages?.addEventListener("wheel", expectMessageScrollFromGesture, { passive: true });
    els.messages?.addEventListener("touchstart", beginMessageScrollTouchGesture, { passive: true });
    els.messages?.addEventListener("touchmove", beginMessageScrollTouchGesture, { passive: true });
    els.messages?.addEventListener("touchend", endMessageScrollTouchGesture, { passive: true });
    els.messages?.addEventListener("touchcancel", endMessageScrollTouchGesture, { passive: true });
    els.messages?.addEventListener("pointerdown", handleMessageScrollPointerDown, { passive: true });
    els.messages?.addEventListener("keydown", handleMessageScrollKeyDown);
    window.addEventListener("pointerup", endMessageScrollPointerGesture, { passive: true });
    window.addEventListener("pointercancel", endMessageScrollPointerGesture, { passive: true });
    root.addEventListener("portal:workbench-before-layout", handleBeforeWorkbenchLayout);
    root.addEventListener("portal:workbench-resize", handleWorkbenchResize);

    return Object.freeze({
      messageViewportMeasurable, isFollowing: () => followingTail, setFollowing, updateFollow, resetMessageScrollGesture,
      captureReadingPosition,
      restoreReadingPosition: restoreWorkbenchViewport,
      prepareMessageNavigation: () => {
        dropPendingWorkbenchViewport();
        resetMessageScrollGesture();
        workbenchAnchorKey = "";
      },
      followTailAfterResize, destroyMessageViewport,
    });
  }

  return Object.freeze({
    createMessageViewport, dependencies: DEPENDENCIES,
  });
})();
