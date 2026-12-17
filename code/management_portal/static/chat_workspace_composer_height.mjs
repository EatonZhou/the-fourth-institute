export default (() => {
  // One Workspace's composer height. The reader drags the splitter above the
  // composer, or moves it with the arrow keys, Home and End; when the move
  // ends the height is kept for this Chat and written with the draft. The
  // height stays within limits that follow the Workspace's height, and a
  // window resize brings it back within them. The Workspace's state holds the
  // height (composerInputHeight): it starts from the kept height, the draft
  // saves it and restoring a draft sets it. destroyComposerHeight stops
  // answering the splitter and the window.
  const DEPENDENCIES = Object.freeze([
    "composerResizeEnabled", "els", "followTailAfterResize", "id", "options", "root", "saveActiveDraft", "state",
  ]);

  function createComposerHeight(dependencies) {
    const missing = DEPENDENCIES.filter(name => dependencies?.[name] === undefined);
    if (missing.length) throw new Error(`PortalChatWorkspaceComposerHeight is missing: ${missing.join(", ")}`);
    const { composerResizeEnabled, els, followTailAfterResize, id, options, root, saveActiveDraft, state } = dependencies;

    const storageKey = String(options.composerHeightKey || `portal.workspaceComposerHeight.${id}`);
    const defaultHeight = Math.max(56, Number(options.composerInputHeight || 86));
    const keptHeight = () => {
      const value = Number(window.PortalState.storage.readText(storageKey, ""));
      return Number.isFinite(value) && value > 0 ? value : defaultHeight;
    };
    state.composerInputHeight = keptHeight();
    let destroyed = false;

    const composerInputHeightLimits = (rootHeight = root.getBoundingClientRect().height || window.innerHeight || 800) => {
      const min = Math.max(40, Number(options.composerMinHeight || 56));
      const configuredMax = Math.max(min, Number(options.composerMaxHeight || 360));
      const max = Math.max(min, Math.min(configuredMax, Math.round(rootHeight * 0.46)));
      return { min, max };
    };
    const applyComposerInputLayout = ({ persist = false, height } = {}) => {
      if (!composerResizeEnabled) return;
      const limits = composerInputHeightLimits(height);
      state.composerInputHeight = Math.max(limits.min, Math.min(limits.max, Number(state.composerInputHeight || defaultHeight)));
      root.style.setProperty("--portal-composer-input-h", `${Math.round(state.composerInputHeight)}px`);
      if (persist) {
        window.PortalState.storage.writeText(storageKey, Math.round(state.composerInputHeight));
        saveActiveDraft();
      }
    };
    const handleWindowResize = () => {
      applyComposerInputLayout();
      followTailAfterResize();
    };

    let unbindSplitter = () => {};
    // Workbench panels are also resized by docking and restoring tabs. The
    // observer runs before paint, after layout has resolved the actual panel.
    // Restoring a draft can then reuse that measurement without forcing layout.
    let panelHeight;
    const observer = composerResizeEnabled && typeof ResizeObserver === "function"
      ? new ResizeObserver(([entry]) => {
          const height = entry.borderBoxSize?.[0]?.blockSize || entry.contentRect.height;
          if (destroyed || !height || height === panelHeight) return;
          panelHeight = height;
          applyComposerInputLayout({ height });
        }) : null;
    observer?.observe(root);

    // The history scrolls behind the floating footer. Measure just this Chat,
    // including its fixed-height variant and the notice above the input.
    const footer = [els.composer, els.composerSplitter, root.querySelector(":scope > .portalChatQuotaNotice")].filter(Boolean);
    let lastOverlap = 0;
    const chromeObserver = typeof ResizeObserver === "function" ? new ResizeObserver(entries => {
      if (destroyed) return;
      // The title and actions can wrap independently of the composer.
      for (const entry of entries) {
        if (entry.target === els.head) {
          const height = entry.borderBoxSize?.[0]?.blockSize ?? els.head.offsetHeight;
          root.style.setProperty("--portal-chat-head-height", `${height}px`);
        }
      }
      const overlap = els.composer.offsetHeight ? footer.reduce((sum, element) => {
        if (!element.offsetHeight) return sum;
        const style = getComputedStyle(element);
        return sum + element.offsetHeight + (parseFloat(style.marginTop) || 0) + (parseFloat(style.marginBottom) || 0);
      }, 0) : 0;
      if (overlap === lastOverlap) return;
      lastOverlap = overlap;
      root.style.setProperty("--portal-composer-overlap", `${overlap}px`);
      followTailAfterResize();
    }) : null;
    if (els.head) chromeObserver?.observe(els.head, {box: "border-box"});
    for (const element of footer) chromeObserver?.observe(element, {box: "border-box"});
    let bound = false;
    const bindComposerSplitter = () => {
      if (bound || destroyed || !composerResizeEnabled || !els.composerSplitter) return;
      if (!window.PortalWorkbench?.layout) return;
      bound = true;
      unbindSplitter = window.PortalWorkbench.layout.bindSplitter({
        handle: els.composerSplitter,
        axis: "y",
        direction: -1,
        bodyClass: "resizingComposer",
        boundKey: "portalComposerSplitterBound",
        min: () => composerInputHeightLimits().min,
        max: () => composerInputHeightLimits().max,
        readSize: () => state.composerInputHeight,
        // A drag that began before the Workspace was destroyed changes nothing after it.
        applySize: height => {
          if (destroyed) return;
          state.composerInputHeight = height;
          applyComposerInputLayout();
        },
        onDone: () => {
          if (!destroyed) applyComposerInputLayout({ persist: true });
        },
      });
      window.addEventListener("resize", handleWindowResize);
    };
    bindComposerSplitter();
    applyComposerInputLayout();

    const destroyComposerHeight = () => {
      destroyed = true;
      observer?.disconnect();
      chromeObserver?.disconnect();
      root.style.removeProperty("--portal-chat-head-height");
      root.style.removeProperty("--portal-composer-overlap");
      unbindSplitter();
      window.removeEventListener("resize", handleWindowResize);
    };

    return {
      bindComposerSplitter,
      applyComposerInputLayout: () => applyComposerInputLayout({ height: panelHeight }),
      destroyComposerHeight,
    };
  }

  return Object.freeze({ createComposerHeight, dependencies: DEPENDENCIES });
})();
