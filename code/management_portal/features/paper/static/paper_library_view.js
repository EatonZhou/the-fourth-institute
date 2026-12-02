(() => {
  "use strict";

  if (window.PortalPaperLibraryView) return;

  // The Library as markup: the folder tree, the Library mode's Paper rows,
  // favorites and the selected Paper in the tree.
  const DEPENDENCIES = Object.freeze([
    "$", "bindPdfSelectionEvents", "chip", "disclosureIcon", "esc", "isCollectionMode", "loadLibrary",
    "paperApi", "paperStateHtml", "paperTags", "renderCcfTree", "state", "updateLeftFaceTabs",
  ]);

  // Display-only cleanup for card previews; never used by search or stored data.
  function abstractPlainText(value) {
    return String(value ?? "")
      .replace(/!?\[([^\]\n]+)\]\((?:[^()\n]|\([^()\n]*\))*\)/g, "$1")
      .replace(/(?<!`)(`+)([^`\n]+?)\1(?!`)/g, "$2")
      .replace(/^\s{0,3}#{1,6}\s+/gm, "")
      .replace(/(\s)#{2,6}\s+/g, "$1")
      .replace(/^\s*(?:[-+*]|\d+[.)])\s+/gm, "")
      .replace(/\*\*/g, "") // Also remove an unmatched delimiter in a truncated preview.
      .replace(/(^|[^\p{L}\p{N}_])__(?=\S)(.+?\S|\S)__(?![\p{L}\p{N}_])/gu, "$1$2")
      .replace(/(^|[^\p{L}\p{N}_])_(?=\S)([^_]*?\S|\S)_(?![\p{L}\p{N}_])/gu, "$1$2")
      .replace(/(^|[\s(（])\*(?=\S)([^*]*?\S|\S)\*(?=$|[\s.,;:!?，。；：！？)）])/g, "$1$2")
      .replace(/\s+/g, " ").trim();
  }

  function paperCountLabel(value) {
    const count = Math.max(0, Number(value) || 0);
    return count === 1 ? window.PortalI18n.text`${count} paper` : window.PortalI18n.text`${count} papers`;
  }

  function renderYearFilter(container, values, selection) {
    const years = [...new Set(values.map(String))].sort((a,b) => b.localeCompare(a));
    const selected = new Set(String(selection || "").split(",").filter(Boolean));
    const summary = container.parentElement.querySelector("summary");
    const value = document.createElement("span");
    value.className = "paperYearSelection";
    value.textContent = selected.size ? [...selected].join(", ") : window.PortalI18n.t("全部年份");
    summary.replaceChildren(document.createTextNode(window.PortalI18n.t("年份")), value);
    const inputs = [...container.querySelectorAll("input")];
    if (years.length === inputs.length && inputs.every((el, i) => el.value === years[i])) {
      inputs.forEach(el => { el.checked = selected.has(el.value); });
      return;
    }
    container.replaceChildren(...years.map(year => {
      const label = document.createElement("label"), input = document.createElement("input");
      input.type = "checkbox"; input.value = year; input.checked = selected.has(year);
      label.append(input, document.createTextNode(year)); return label;
    }));
  }

  function selectedYears(container) {
    return [...container.querySelectorAll("input:checked")].map(el => el.value).join(",");
  }

  function createLibraryView(dependencies) {
    const missing = DEPENDENCIES.filter(name => dependencies?.[name] === undefined);
    if (missing.length) throw new Error(`PortalPaperLibraryView is missing: ${missing.join(", ")}`);
    const {
      $, bindPdfSelectionEvents, chip, disclosureIcon, esc, isCollectionMode, loadLibrary, paperApi,
      paperStateHtml, paperTags, renderCcfTree, state, updateLeftFaceTabs,
    } = dependencies;

    function paperTreeNodeExpanded(key, defaultExpanded, expansion = state.paperTreeExpansion) {
      if (Object.prototype.hasOwnProperty.call(expansion || {}, key)) {
        return !!expansion[key];
      }
      return !!defaultExpanded;
    }

    function renderTree(options = null) {
      const target = options?.target || $("folderTree");
      if (!options && state.leftFace === "ccf") {
        renderCcfTree();
        return;
      }
      if (!options) updateLeftFaceTabs();
      const meta = options?.summary || state.library?.summary || {};
      if (!options) $("libraryMeta").textContent = paperCountLabel(meta.paper_count ?? state.paperOverview?.paper_count ?? 0);
      const papers = options?.papers || state.library?.papers || [];
      if (!papers.length) {
        const hasAny = Number(meta.paper_count || 0) > 0;
        target.innerHTML = hasAny
          ? paperStateHtml("No paper matches current filters.", { density: "inline" })
          : paperStateHtml("No papers registered yet. Use + to register PDF and analysis paths.", {
            density: "inline",
          });
        return;
      }
      const paperLeafHtml = paper => window.PortalI18n.html`
          <div class="paperLeaf">
            <button class="folderLine ${!isCollectionMode() && paper.id === state.selectedId ? "selected" : ""}" type="button" data-paper-id="${esc(paper.id)}">
              <span style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">${esc(paper.title)}</span>
            </button>
            ${paperFavoriteButton(paper.id)}
          </div>
        `;
      const rendered = [];
      const limit = options ? Infinity : state.paperTreeRenderLimit;
      let visibleCount = 0;
      const append = markup => {
        visibleCount += 1;
        if (visibleCount <= limit) rendered.push(markup());
      };
      const projects = new Map();
      for (const paper of papers) {
        const names = paper.projects?.length ? paper.projects : paper.project_ids?.length ? paper.project_ids : [paper.session || ""];
        for (const name of new Set(names)) {
          if (!projects.has(name)) projects.set(name, []);
          projects.get(name).push(paper);
        }
      }
      const ordered = [...projects].sort(([a, first], [b, second]) =>
        second.length - first.length || a.localeCompare(b));
      for (const [name, members] of ordered) {
        const key = JSON.stringify(["project", name]);
        const expanded = paperTreeNodeExpanded(key, !!options, options?.expansion);
        append(() => window.PortalI18n.html`
          <div class="folderNode"><button class="folderLine" type="button"
            data-paper-tree-toggle="${esc(key)}" aria-expanded="${expanded}">
            ${disclosureIcon(expanded)}<svg class="paperFolderIcon" viewBox="0 0 16 16" aria-hidden="true"><path d="M1.5 4V3h5l1.5 2h6.5v8h-13z"/></svg>
            <strong>${esc(name || window.PortalI18n.t("Unsorted"))}</strong><span class="folderCount">${members.length}</span>
          </button></div>`);
        if (expanded) for (const paper of members) append(() => paperLeafHtml(paper));
      }
      if (visibleCount > limit) rendered.push(window.PortalI18n.html`
          <button class="folderLine" type="button" data-paper-tree-more>
            ${window.PortalI18n.t("显示更多目录")} (${visibleCount - limit})
          </button>
        `);
      target.innerHTML = rendered.join("");
    }

    function libraryHeaderMeta() {
      const summary = state.library?.summary || {};
      const semantic = state.mode === "library" && state.activeSemanticSearchId ? summary.semantic_search || null : null;
      const collection = state.mode === "library" && state.activeCollectorJobId ? summary.paper_collection || null : null;
      const chips = [];
      if (semantic) {
        chips.push(chip(window.PortalI18n.t("Semantic search"), "accent"));
        chips.push(chip(window.PortalI18n.text`${summary.visible_count || 0} matches`, "good"));
        chips.push(chip(window.PortalI18n.text`${summary.paper_count || 0} papers in library`));
        if (semantic.updated_at) chips.push(chip(window.PortalI18n.text`updated ${new Date(semantic.updated_at * 1000).toLocaleString(window.PortalI18n.locale?.() || window.__PORTAL_LANGUAGE__ || "zh-CN")}`));
      } else if (collection) {
        chips.push(chip(window.PortalI18n.t("Collect"), "accent"));
        chips.push(chip(window.PortalI18n.text`${summary.visible_count || 0} papers`, "good"));
        chips.push(chip(window.PortalI18n.text`${summary.paper_count || 0} papers in library`));
        if (collection.updated_at) chips.push(chip(window.PortalI18n.text`updated ${new Date(collection.updated_at * 1000).toLocaleString(window.PortalI18n.locale?.() || window.__PORTAL_LANGUAGE__ || "zh-CN")}`));
      } else {
        chips.push(chip(window.PortalI18n.text`${summary.visible_count || 0}/${summary.paper_count || 0} papers`));
        chips.push(chip(window.PortalI18n.text`${summary.analysis_count || 0} analyses`, "good"));
        chips.push(chip(window.PortalI18n.text`${summary.review_count || 0} reviews`));
        const filterLabels = { year: "Year", venue: "Venue", tag: "Tag", project: "Project" };
        const activeFilters = Object.entries(state.filters || {}).filter(([, value]) => String(value || "").trim())
          .map(([key, value]) => `${window.PortalI18n.t(filterLabels[key] || key)}: ${value}`);
        if (state.query) activeFilters.unshift(`${window.PortalI18n.t("Search")}: ${state.query}`);
        if (state.mode === "today") activeFilters.unshift(window.PortalI18n.t("今日新增"));
        if (activeFilters.length) chips.push(chip(activeFilters.join(" · "), "accent"));
      }
      return chips.join("");
    }

    function renderLibraryMode() {
      if (state.libraryLoading) {
        $("workspaceMain").innerHTML = paperStateHtml(
          `Loading ${state.mode === "today" ? window.PortalI18n.t("Today") : window.PortalI18n.t("Paper Library")}…`,
          { state: "loading" },
        );
        return;
      }
      const summary = state.library?.summary || {};
      const personalScope=state.paperListScope;
      const papers = ['recent','favorites'].includes(personalScope)&&['home','list'].includes(state.paperNavigationRoute?.kind)
        ?state.paperPersonalLists?.[personalScope]||[]:state.library?.papers||[];
      const visiblePapers = papers.slice(0, state.libraryRenderLimit);
      // History loads independently of the library. A restored history ID may
      // not have been applied to this response (or may no longer be available).
      // Use the returned scope, not that pending selection, for the overview.
      const showOverview = false; // Only the explicit Home navigation owner adds cards.
      $("workspaceMain").innerHTML = window.PortalI18n.html`
          ${showOverview ? window.PortalI18n.html`<div class="overviewGrid">
            <div class="metric"><div class="metricValue">${summary.paper_count || 0}</div><div class="metricLabel"><!--portal-i18n:"Registered papers"-->Registered papers</div></div>
            <div class="metric"><div class="metricValue">${summary.analysis_count || 0}</div><div class="metricLabel"><!--portal-i18n:"Analysis ready"-->Analysis ready</div></div>
            <div class="metric"><div class="metricValue">${summary.review_count || 0}</div><div class="metricLabel"><!--portal-i18n:"AI reviews"-->AI reviews</div></div>
          </div>` : ""}
          <div class="paperList">
            ${visiblePapers.length ? visiblePapers.map(renderPaperRow).join("") : paperStateHtml("No paper matches current filters.")}
          </div>
          ${visiblePapers.length < papers.length ? window.PortalI18n.html`<div class="portalToolbar paperToolbar" style="justify-content:center;margin-top:10px;"><button class="portalButton is-compact is-quiet" type="button" id="loadMoreLibraryBtn">Show more · ${visiblePapers.length}/${papers.length}</button></div>` : ""}
        `;
      bindPdfSelectionEvents();
    }

    function paperFavoriteButton(paperId) {
      const label = window.PortalI18n.t("添加到档案");
      return window.PortalI18n.html`<button class="portalButton is-icon is-quiet paperFavorite" type="button" data-paper-favorite="${esc(paperId)}" aria-haspopup="dialog" aria-label="${label}" title="${label}">⊞</button>`;
    }

    function syncFavoriteButtons() {
      document.querySelectorAll("[data-paper-favorite]").forEach(button => {
        button.disabled = state.favoritePending.has(button.dataset.paperFavorite);
      });
    }

    function togglePaperFavorite(paperId, button) {
      return window.PortalPaperPersonal.openArchivePicker(paperId, button);
    }

    function renderPaperRow(paper) {
      const tags = paperTags(paper).slice(0, 7).map(t => chip(t, "accent")).join("");
      const relevance = Number.isFinite(Number(paper.semantic_score))
        ? window.PortalI18n.html`<span class="relevanceBadge" title="${esc(paper.semantic_reason || "")}">${esc(window.PortalI18n.text`Relevance ${paper.semantic_score}`)}</span>`
        : Number.isFinite(Number(paper.collection_rank))
          ? window.PortalI18n.html`<span class="relevanceBadge">Collected #${esc(paper.collection_rank)}</span>`
        : "";
      return window.PortalI18n.html`
          <article class="paperRow ${!isCollectionMode() && paper.id === state.selectedId ? "selected" : ""}" data-paper-id="${esc(paper.id)}">
            <div class="paperRowHead">
              <div class="paperRowTitle">${esc(paper.title)}</div>
              <div class="paperRowActions">${relevance}${paperFavoriteButton(paper.id)}</div>
            </div>
            <div class="workspaceMeta">
              ${chip(paper.venue || window.PortalI18n.t("Venue"))} ${paper.year ? chip(paper.year) : ""} ${paper.session ? chip(paper.session) : ""}
              ${paper.has_pdf ? chip("PDF", "good") : chip(window.PortalI18n.t("PDF missing"), "warn")}
              ${paper.has_analysis ? chip(window.PortalI18n.t("Analyzed"), "good") : chip(window.PortalI18n.t("Analysis missing"), "warn")}
            </div>
            ${tags ? window.PortalI18n.html`<div class="chips">${tags}</div>` : ""}
            ${paper.abstract ? window.PortalI18n.html`<div class="paneNote paperCardAbstract">${esc(abstractPlainText(paper.abstract))}</div>` : ""}
          </article>
        `;
    }

    function syncSelectedPaperInTree(previousId = "", nextId = state.selectedId) {
      const tree = $("folderTree");
      if (!tree) return;
      for (const id of [previousId, nextId]) {
        const cleanId = String(id || "").trim();
        if (!cleanId) continue;
        tree.querySelectorAll(`[data-paper-id="${CSS.escape(cleanId)}"]`).forEach(button =>
          button.classList.toggle("selected", cleanId === String(nextId || "")));
      }
    }

    return Object.freeze({
      libraryHeaderMeta, renderLibraryMode, renderTree, syncFavoriteButtons, syncSelectedPaperInTree,
      togglePaperFavorite,
    });
  }

  window.PortalPaperLibraryView = Object.freeze({ renderYearFilter, selectedYears, createLibraryView, abstractPlainText, paperCountLabel, dependencies: DEPENDENCIES });
})();
