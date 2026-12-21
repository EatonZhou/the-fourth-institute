// Knowledge, the resource catalog and the article library share this view.
// Owners supply plain text, metadata and their existing navigation hooks.
(() => {
  "use strict";

  function node(tag, className, text) {
    const element = document.createElement(tag);
    element.className = className;
    if (text != null) element.textContent = text;
    return element;
  }

  function createCard({ id, title, type, preview, importance, date, dateLabel, badges = [], match }) {
    const card = node("article", "portalItemCard portalCollectionCard card");
    card.dataset.resourceCard = id || "";
    if (type) card.dataset.type = type;
    const heading = node("div", "portalCardHeading");
    const open = node("button", "cardTitle", title || id);
    open.type = "button";
    open.title = open.textContent;
    heading.append(open);
    // Clicking a metadata label opens the title without covering its tooltip.
    card.addEventListener("click", event => {
      if (event.target.closest("button, a, [data-resource-favorite]")) return;
      event.stopPropagation();
      open.click();
    });
    if (id) {
      const star = node("span", "portalCardFavorite");
      star.dataset.cardFavorite = "";
      star.dataset.resourceFavorite = id;
      heading.append(star);
    }

    const meta = node("div", "cardMeta");
    if (type) meta.append(node("span", "cardType", type));
    if (importance != null && Number.isFinite(Number(importance))) {
      const dots = node("span", "cardImportance");
      dots.title = window.PortalI18n.text`importance ${importance}`;
      dots.setAttribute("aria-label", dots.title);
      for (let index = 0; index < 5; index += 1) {
        dots.append(node("i", index < Math.round(importance / 2) ? "is-filled" : ""));
      }
      meta.append(dots);
    }
    const summary = node("p", "portalCardPreview");
    if (match) {
      card.classList.add("is-semantic-match");
      const score = node("span", "portalCollectionBadge portalCollectionSemanticMatch", match.label);
      score.title = match.reason || match.label;
      summary.append(score);
    }
    for (const { text, className } of badges) {
      const element = node("span", "portalCollectionBadge", text);
      if (className) element.classList.add(className);
      element.title = text;
      summary.append(element);
    }
    if (date) {
      const changed = node("span", "cardChanged", date);
      changed.title = dateLabel || date;
      meta.append(changed);
    }
    const resourceId = node("code", "cardResourceId", String(id || "").replace(/^[a-z]+_/, ""));
    resourceId.title = id || "";
    meta.append(resourceId);
    if (preview) summary.append(preview);
    card.append(heading, summary, meta);
    return { card, open };
  }

  // Keep in step with the grid's 300px minimum, 12px gap and breakpoints.
  function columnCount(width) {
    if (window.innerWidth <= 620) return 1;
    if (window.innerWidth <= 900) return 2;
    if (window.innerWidth <= 1200) return 3;
    return Math.max(1, Math.floor((width + 12) / 312));
  }

  // Preserve input order, including recency or search ranking within a project.
  function projectGroups(items, projectsFor, selected = "") {
    const groups = new Map();
    for (const item of items) {
      const projects = new Set(projectsFor(item));
      for (const project of projects) {
        if (selected && project !== selected) continue;
        if (!groups.has(project)) groups.set(project, []);
        groups.get(project).push(item);
      }
    }
    return groups;
  }

  function grid(items, card) {
    const element = node("div", "portalProjectItems portalCardGrid");
    for (const item of items) element.append(card(item));
    return element;
  }

  function group(name, items, card, { columns, display, onDisplay }) {
    const section = node("section", "portalProjectGroup portalCardGroup");
    section.dataset.resourceProject = name;
    const header = node("header", "portalProjectHeader");
    const title = node("h2", "portalProjectTitle", name);
    title.title = name;
    const actions = node("div", "portalProjectActions");
    const toggle = node("button", "portalProjectToggle");
    toggle.type = "button";
    toggle.dataset.resourceProjectToggle = "";
    actions.append(node("span", "portalProjectCount", window.PortalI18n.text`${items.length} 项`), toggle);
    header.append(title, actions);
    section.append(header);

    const limit = columns * 3;
    const labels = {
      collapsed: window.PortalI18n.t("全部折叠"), three: window.PortalI18n.t("三行"), expanded: window.PortalI18n.t("全部展开"),
    };
    const next = display === "collapsed" ? "three"
      : display === "three" && items.length > limit ? "expanded" : "collapsed";
    section.classList.toggle("collapsed", display === "collapsed");
    toggle.innerHTML = window.PortalUIPrimitives.iconHtml(next === "collapsed" ? "chevron-up" : "chevron-down");
    toggle.title = window.PortalI18n.text`当前：${labels[display]}；点击切换到${labels[next]}`;
    toggle.setAttribute("aria-label", name + " · " + toggle.title);
    toggle.setAttribute("aria-expanded", String(display !== "collapsed"));
    toggle.addEventListener("click", () => onDisplay(next));
    if (display !== "collapsed") {
      section.append(grid(display === "three" ? items.slice(0, limit) : items, card));
    }
    return { section, header };
  }

  // Lists with a virtual window call group directly and own their display state.
  function createBoard(root, repaint) {
    const displays = new Map();
    let columns = 0;
    let scope;
    if (window.ResizeObserver) {
      const observer = new window.ResizeObserver(() => {
        if (root.clientWidth && columns && columns !== columnCount(root.clientWidth)
          && root.querySelector(".portalCardGroup")) repaint();
      });
      observer.observe(root);
    }
    return function render(groups, card, { view, defaultDisplay = "three" } = {}) {
      if (scope !== view) displays.clear();
      scope = view;
      columns = columnCount(root.clientWidth);
      const collection = node("div", "portalProjectCollection");
      for (const [name, items] of groups) {
        const draw = display => {
          const { section } = group(name, items, card, {
            columns, display, onDisplay(next) {
              displays.set(name, next);
              const replacement = draw(next);
              section.replaceWith(replacement);
              replacement.querySelector(".portalProjectToggle").focus({ preventScroll: true });
            },
          });
          return section;
        };
        collection.append(draw(displays.get(name) || defaultDisplay));
      }
      root.replaceChildren(collection);
    };
  }

  window.PortalCollectionBoard = Object.freeze({ createCard, projectGroups, group, columnCount, createBoard });
})();
