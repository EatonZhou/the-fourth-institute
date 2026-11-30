// Generated from the matching .mjs by build_portal_classic_scripts.py.
window.PortalChatWorkspaceMessageFolds ??= (() => {
  // One Workspace's long-body folds (decision_f560803947c6): which bodies are
  // long, which messages start expanded, and the reader's fold toggle, which
  // keeps the reading place. It observes the list's width and the images that
  // load in it from its creation; destroyMessageFolds stops that.
  // Reader choices are shared by message identity within this page. Defaults
  // and measured body sizes belong to each mounted viewport, not the message
  // projection or the list renderer. The renderer receives only two queries.
  function createFoldPolicy({ defaultsFor, keyFor }) {
    const choices = new Map();
    const createView = () => {
      let defaults = new Set();
      const sizes = new Map();
      const hasChoice = key => choices.has(key);
      const render = Object.freeze({
        expanded: key => hasChoice(key) ? choices.get(key) === "expanded" : defaults.has(key),
        size: key => sizes.get(key),
      });
      const update = (items, options = {}) => {
        const previous = defaults;
        defaults = defaultsFor(items, options);
        const shown = new Set(items.map(keyFor));
        return [...previous].filter(key => !defaults.has(key))
          .concat([...defaults].filter(key => !previous.has(key)))
          .filter(key => shown.has(key) && !hasChoice(key));
      };
      const needsUpdate = (items, options = {}) => {
        const next = defaultsFor(items, options);
        return next.size !== defaults.size || [...next].some(key => !defaults.has(key));
      };
      return Object.freeze({
        render, update, needsUpdate, hasChoice,
        choose: (key, expanded) => { choices.set(key, expanded ? "expanded" : "collapsed"); },
        measure: (key, size) => { sizes.set(key, size); },
      });
    };
    return Object.freeze({
      createView,
      renderFor(items, options) {
        const view = createView();
        view.update(items, options);
        return view.render;
      },
    });
  }

  const DEPENDENCIES = Object.freeze(["minimumLines", "applyFold", "view", "viewport"]);

  function createMessageFolds({ minimumLines, applyFold, view, viewport }) {
    let destroyed = false;
    // A body folds by its rendered height: measured after each render, when the list
    // changes width or becomes visible, and when an image in it loads.
    const measureMessageFolds = (roots = [viewport.element], { reading = false } = {}) => {
      if (destroyed) return;
      const bodies = roots.flatMap(node => node ? [
        ...(node.matches?.(".messageContent[data-message-fold]") ? [node] : []),
        ...(node.querySelectorAll?.(".messageContent[data-message-fold]") || []),
      ] : []);
      const viewportBox = reading ? viewport.element.getBoundingClientRect() : null;
      // Read every height before writing any, so the list lays out once.
      const measured = bodies.map(body => {
        if (!body.getClientRects().length) return null;
        const lineHeight = Number.parseFloat(getComputedStyle(body).lineHeight) || 21;
        const box = viewportBox ? body.getBoundingClientRect() : null;
        return {
          size: body.scrollHeight > lineHeight * minimumLines + 1 ? "long" : "short",
          inView: !!box && box.bottom > viewportBox.top && box.top < viewportBox.bottom,
        };
      });
      bodies.forEach((body, index) => {
        const key = body.closest("[data-message-key]")?.dataset.messageKey || "";
        const result = measured[index];
        if (!result || !key) return;
        // A body that grows long while the reader looks at it stays open.
        if (result.inView && result.size === "long" && body.dataset.messageFoldSize !== "long"
          && body.dataset.messageFold === "collapsed" && !view.hasChoice(key)) {
          view.choose(key, true);
          applyFold(body.nextElementSibling, true);
        }
        view.measure(key, result.size);
        if (body.dataset.messageFoldSize !== result.size) body.dataset.messageFoldSize = result.size;
      });
    };
    const firstVisibleMessageRow = () => {
      const top = viewport.element.getBoundingClientRect().top + 1;
      const rows = [...viewport.element.querySelectorAll(".messageList > [data-message-key]")];
      return rows.find(row => row.getBoundingClientRect().top >= top)
        || rows.find(row => row.getBoundingClientRect().bottom >= top) || null;
    };
    let messageFoldWidth = 0;
    const messageFoldObserver = viewport.element && typeof ResizeObserver === "function"
      ? new ResizeObserver(() => {
        const width = viewport.element.clientWidth;
        if (width === messageFoldWidth) return;
        messageFoldWidth = width;
        if (!width) return;
        // While the user reads history, the first message starting in view keeps its place.
        const reading = !viewport.isFollowing() && viewport.measurable();
        const anchor = reading ? firstVisibleMessageRow() : null;
        const before = anchor?.getBoundingClientRect().top;
        measureMessageFolds([viewport.element], { reading });
        if (anchor) viewport.element.scrollTop += anchor.getBoundingClientRect().top - before;
      })
      : null;
    messageFoldObserver?.observe(viewport.element);
    const measureLoadedMessageImage = event => {
      const body = event.target?.tagName === "IMG" ? event.target.closest(".messageContent[data-message-fold]") : null;
      if (body) measureMessageFolds([body]);
    };
    viewport.element?.addEventListener("load", measureLoadedMessageImage, true);

    // A newer reply or the end of a turn changes which messages start expanded. A message
    // the user is reading stays open, so its text is not pulled away. Returns the shown
    // messages whose fold changes.
    const updateMessageFoldDefaults = (items, options) => {
      const changed = view.update(items, options);
      if (changed.length && !viewport.isFollowing() && viewport.measurable()) {
        const viewportBox = viewport.element.getBoundingClientRect();
        for (const key of changed) {
          if (view.render.expanded(key)) continue;
          const box = viewport.element.querySelector(`[data-message-key="${CSS.escape(key)}"]`)?.getBoundingClientRect();
          if (box && box.bottom > viewportBox.top && box.top < viewportBox.bottom) view.choose(key, true);
        }
      }
      return changed.filter(key => !view.hasChoice(key));
    };
    // Rows already drawn take the changed defaults in place.
    const showMessageFoldDefaults = keys => {
      for (const key of keys) {
        viewport.element.querySelectorAll(`[data-message-fold-toggle="${CSS.escape(key)}"]`)
          .forEach(button => applyFold(button, view.render.expanded(key)));
      }
    };
    // A choice applies to the message wherever it is shown on the page.
    const toggleMessageFold = button => {
      if (destroyed) return;
      const key = String(button.dataset.messageFoldToggle || "");
      const body = button.previousElementSibling;
      if (!key || !body?.dataset.messageFold) return;
      const expanded = body.dataset.messageFold !== "expanded";
      view.choose(key, expanded);
      // Opening keeps the text in place to read on; closing keeps the button under the pointer.
      const anchor = expanded ? body : button;
      const before = anchor.getBoundingClientRect().top;
      document.querySelectorAll(`[data-message-fold-toggle="${CSS.escape(key)}"]`)
        .forEach(other => applyFold(other, expanded));
      if (!viewport.measurable()) return;
      viewport.element.scrollTop += anchor.getBoundingClientRect().top - before;
      viewport.updateFollow();
    };

    const destroyMessageFolds = () => {
      destroyed = true;
      messageFoldObserver?.disconnect();
      viewport.element?.removeEventListener("load", measureLoadedMessageImage, true);
    };

    return Object.freeze({
      measure: measureMessageFolds, update: updateMessageFoldDefaults, show: showMessageFoldDefaults,
      toggle: toggleMessageFold, destroy: destroyMessageFolds,
      needsUpdate: view.needsUpdate, render: view.render,
    });
  }

  return Object.freeze({ createFoldPolicy, createMessageFolds, dependencies: DEPENDENCIES });
})();
