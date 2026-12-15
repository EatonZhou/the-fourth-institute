(function () {
  "use strict";

  // A Project's research map (decision_9d15ae2053c4): the goal at the centre,
  // the directions around it sized by the people's stance and lit by recent
  // work, the teams on them, a drawer to steer one direction, and a timeline
  // that replays how the map grew.  Reads GetResearchMap and the team's live
  // state; every change is ApplyResearchMapChanges; dragged positions are
  // UpdateResearchMapLayout; handing a direction to a team is a message from
  // the user to that team's Leader.
  if (window.PortalProjectMap) return;

  const common = () => window.PortalProjectCommon;
  const layout = () => window.PortalProjectMapLayout;
  const t = value => window.PortalI18n.t(value);
  const STANCE_LABELS = Object.freeze({ focus: "主攻", explore: "探索", watch: "观望", candidate: "候选", concluded: "已收束", dropped: "放弃" });
  const ZOOM = Object.freeze({ min: 0.25, max: 2.2 });
  const RETRY_DELAYS = [600, 1800];

  function recoverable(error) {
    const status = Number(error?.status || error?.http_status || 0);
    if (status === 408 || status === 429) return true;
    if ((status >= 400 && status < 500) || /forbidden|permission|unauthenticated|not_found|invalid_arguments/.test(error?.code)) return false;
    return error?.retryable === true || status >= 500 || error?.code === "instruction.owner_unavailable"
      || ["NetworkError", "TimeoutError", "TypeError"].includes(error?.name)
      || (!status && !error?.code && error?.name === "Error");
  }

  function create({ root, onBack, onSelectionChange, onTeam, onOpen, onFrontierSelection, embedded = false } = {}) {
    if (!root) throw new TypeError("PortalProjectMap.create requires root");
    const { esc, execute, avatarHtml, relativeTime } = common();
    const mapCall = (name, args, keyPrefix = "") => window.PortalToolClient.execute(
      "builtin:research_map", name, args,
      keyPrefix ? { idempotencyKey: `${keyPrefix}:${globalThis.PortalUIPrimitives.randomUUID()}` } : {});
    const state = {
      projectId: "", project: null, team: null, map: null, states: new Map(), summaries: new Map(),
      view: { x: 0, y: 0, scale: 1 }, showDropped: false, generation: 0, replay: null,
    };
    let drawer = null, presented = true, destroyed = false;
    const events = new AbortController();
    // One root owns its event listeners, including when an embedding removes it.
    const listen = (type, handler, options = {}) => root.addEventListener(type, handler, { ...options, signal: events.signal });
    let reloadTimer = 0;
    let viewer = window.PortalIdentity?.username?.();
    const delays = new Map();
    const pending = new Map();
    let frontierOpen = !embedded && new URLSearchParams(location.search).get('frontier') === '1';
    let frontierPanel = null, frontierSurface = null, frontierKey = '', frontierSequence = 0, frontierReady = Promise.resolve();
    let viewportSize = '';
    const viewportObserver = typeof ResizeObserver === 'function' ? new ResizeObserver(entries => {
      const {width, height} = entries[0].contentRect;
      const next = `${Math.round(width)}:${Math.round(height)}`;
      if (presented && width && height && !viewportSize) fit();
      if (width && height) viewportSize = next;
    }) : null;

    function closeFrontier() {
      frontierOpen = false;
      void frontierSurface?.setPresented(false);
      frontierPanel?.remove();
      root.querySelector('[data-map-viewport]')?.removeAttribute('hidden');
      const host = root.querySelector('[data-map-drawer]');
      if (host) host.hidden = !drawer?.selected();
      root.querySelector('[data-map-frontier]')?.setAttribute('aria-pressed', 'false');
      applyView();
    }

    function renderFrontier() {
      if (!frontierOpen || state.replay) { frontierPanel?.remove(); root.querySelector('[data-map-viewport]')?.removeAttribute('hidden'); return; }
      if (!frontierPanel) {
        frontierPanel = document.createElement('aside');
        frontierPanel.className = 'mapFrontier';
        frontierPanel.setAttribute('aria-label', t('研究地图中的 Map 图层'));
        frontierPanel.innerHTML = '<div class="mapFrontierBody"></div>';
      }
      root.querySelector('.mapStage').append(frontierPanel);
      root.querySelector('[data-map-viewport]').hidden = true;
      root.querySelector('[data-map-drawer]').hidden = true;
      root.querySelector('[data-map-frontier]')?.setAttribute('aria-pressed', 'true');
      const key = JSON.stringify([state.projectId, state.map.revision,state.showDropped]);
      if (key === frontierKey) { void frontierSurface?.setPresented(presented).catch(error => window.PortalUI.toast(error.message, 'error')); return; }
      frontierKey = key;
      frontierSurface?.destroy(); frontierSurface = null;
      const sequence = ++frontierSequence;
      const host = frontierPanel.querySelector('.mapFrontierBody');
      frontierReady = import('/static/frontier.js').then(module => {
        if (sequence !== frontierSequence) return;
        frontierSurface = module.mountFrontier(host, {project:state.projectId, map:state.map, showDropped:state.showDropped, focusDirection:drawer?.selected(), title:state.map.goal || state.projectId, onOpen, onSelection:onFrontierSelection, onDirection:id=>{ closeFrontier(); select(id); }});
        if (!presented) void frontierSurface.setPresented(false);
        return frontierSurface.ready;
      });
      void frontierReady.catch(error => { if(sequence === frontierSequence) { frontierKey=''; host.textContent=error.message; } });
    }

    const teams = () => {
      const current = state.team || { lineages: [] };
      const lineages = [...(current.lineages || [])];
      if (current.project_lineage_id) {
        lineages.unshift({ lineage_id: current.project_lineage_id, title: t("Project 层团队"), leader_resident_id: current.project_resident_id });
      }
      return lineages;
    };
    const shownMap = () => state.replay ? state.replay.map : state.map;

    // -- rendering -------------------------------------------------------------------

    function nodeHtml(direction, position, latest) {
      const lineages = teams();
      const assigned = direction.teams.map(id => lineages.find(item => item.lineage_id === id)).filter(Boolean);
      const running = assigned.some(item => state.states.get(item.leader_resident_id)?.work_state === "running");
      const count = shownMap().output_counts?.[direction.direction_id];
      const outputs = (shownMap().outputs || {})[direction.direction_id] || [];
      const notes = (shownMap().notes || []).filter(note => note.direction_id === direction.direction_id);
      const summary = assigned.map(item => state.summaries.get(item.leader_resident_id)?.summary).find(Boolean) || {};
      const result = Array.isArray(summary.recent_results) ? summary.recent_results[0] : "";
      const line = direction.conclusion?.text || notes.find(note => note.kind === "progress")?.text || result || direction.question || "";
      const heat = layout().heat([notes[0]?.noted_at, outputs[0]?.modified_at, direction.updated_at, running ? new Date().toISOString() : ""]);
      const avatars = assigned.slice(0, 3).map(item => `<span class="mapNodeTeam" title="${esc(item.title)}">${avatarHtml(item.title, null, 22)}</span>`).join("");
      const selected = drawer?.selected() === direction.direction_id;
      return `<div class="mapNode${selected ? " is-selected" : ""}${running ? " is-running" : ""}${latest.has(direction.direction_id) ? " is-new" : ""}"
          data-node="${esc(direction.direction_id)}" data-stance="${esc(direction.stance)}" tabindex="0" role="button"
          aria-label="${esc(`${t(STANCE_LABELS[direction.stance])} · ${direction.title}`)}"
          style="left:${position.x}px;top:${position.y}px;--heat:${heat.toFixed(2)}">
        <div class="mapNodeHead"><span class="mapNodeStance">${esc(t(STANCE_LABELS[direction.stance]))}</span>${count ? `<span class="mapNodeCount" title="${esc(t("产出"))}">${count}</span>` : ""}</div>
        <strong class="mapNodeTitle">${esc(direction.title)}</strong>
        ${!state.replay ? `<button class="mapNodeFrontier" type="button" data-frontier-direction="${esc(direction.direction_id)}">${esc(t('Map'))} ↗</button>` : ""}
        ${line ? `<p class="mapNodeLine">${esc(line)}</p>` : ""}
        ${direction.stance === "candidate" ? `<div class="mapNodeCandidate"><button type="button" data-accept="${esc(direction.direction_id)}">${esc(t("接纳"))}</button><button type="button" data-discard="${esc(direction.direction_id)}">${esc(t("丢弃"))}</button></div>` : ""}
        ${avatars || running ? `<div class="mapNodeFoot">${avatars}${running ? `<span class="mapNodeLive"><i class="projectPulse" aria-hidden="true"></i>${esc(t("正在工作"))}</span>` : ""}</div>` : ""}
      </div>`;
    }

    function edgesHtml(directions, positions) {
      const curve = (from, to) => {
        const midX = (from.x + to.x) / 2;
        const midY = (from.y + to.y) / 2;
        // Bend away from the centre so the tree reads as rings.
        const bend = 0.12;
        return `M${from.x},${from.y} Q${midX - (to.y - from.y) * bend},${midY + (to.x - from.x) * bend} ${to.x},${to.y}`;
      };
      const tree = directions.map(item => {
        const from = item.parent_id && positions[item.parent_id] ? positions[item.parent_id] : { x: 0, y: 0 };
        const to = positions[item.direction_id];
        return to ? `<path class="mapEdge" data-stance="${esc(item.stance)}" d="${curve(from, to)}" />` : "";
      }).join("");
      const relations = (shownMap().relations || []).map(relation => {
        const from = positions[relation.from];
        const to = positions[relation.to];
        return from && to ? `<path class="mapRelation" data-kind="${esc(relation.kind)}" d="${curve(from, to)}" marker-end="url(#mapArrow)"><title>${esc(t({ builds_on: "建立在……之上", alternative: "互为替代", depends_on: "依赖" }[relation.kind]))}</title></path>` : "";
      }).join("");
      return `<svg class="mapEdges" aria-hidden="true"><defs><marker id="mapArrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse"><path d="M0,0 L10,5 L0,10 z" /></marker></defs>${tree}${relations}</svg>`;
    }

    function toolbarHtml(directions) {
      const counts = layout().counts(directions);
      const map = shownMap();
      const summary = ["focus", "explore", "candidate", "watch", "concluded"].filter(stance => counts[stance])
        .map(stance => `<span class="mapCount" data-stance-tone="${stance}">${esc(t(STANCE_LABELS[stance]))} ${counts[stance]}</span>`).join("");
      const revision = map.revision
        ? window.PortalI18n.text`修订 ${map.revision} · ${relativeTime(map.updated_at)} · ${map.updated_by}`
        : t("还没有修订");
      return window.PortalI18n.html`<header class="mapToolbar">
        <a class="mapBack" href="${esc(common().projectHref(state.projectId))}" data-map-back>← ${esc(state.projectId)}</a>
        <div class="mapTitle"><h1>研究地图</h1><span class="mapRevision">${esc(revision)}</span></div>
        <div class="mapCounts">${summary}</div>
        <span class="mapRevision" role="status" data-map-reads hidden></span>
        <div class="mapActions">
          ${state.replay ? "" : `<button type="button" class="portalButton is-compact" data-map-frontier aria-pressed="${frontierOpen}">${esc(t('Map'))}</button>`}
          ${state.replay ? "" : `<button type="button" class="portalButton is-compact is-primary" data-map-add data-portal-icon="plus"><span>${esc(t("新方向"))}</span></button>`}
          <label class="mapToggle"><input type="checkbox" data-map-dropped${state.showDropped ? " checked" : ""} /> ${esc(t("显示放弃的方向"))}</label>
          <button type="button" class="portalButton is-compact" data-map-fit data-portal-icon="fit-view"><span>${esc(t("适应视图"))}</span></button>
          <button type="button" class="portalButton is-compact${state.replay ? " is-primary" : ""}" data-map-replay data-portal-icon="history" aria-pressed="${Boolean(state.replay)}"><span>${esc(t(state.replay ? "回到现在" : "回放"))}</span></button>
        </div>
      </header>`;
    }

    function replayHtml() {
      const replay = state.replay;
      if (!replay) return "";
      const entries = replay.entries;
      const current = entries[replay.index];
      const titles = new Map(entries.flatMap(entry => entry.directions.map(item => [item.direction_id, item.title])));
      const ticks = entries.map((entry, index) => `<button type="button" class="mapTick${index === replay.index ? " is-current" : ""}${entry.changes.some(change => change.op === "add_note" && change.kind === "decision") ? " is-decision" : ""}" data-replay-index="${index}" style="left:${entries.length > 1 ? (index / (entries.length - 1)) * 100 : 50}%" title="${esc(window.PortalI18n.text`修订 ${entry.revision}`)}"></button>`).join("");
      return window.PortalI18n.html`<footer class="mapReplay" aria-label="回放">
        <button type="button" class="portalButton is-compact" data-replay-play data-portal-icon="${replay.playing ? "stop" : "play"}"><span>${esc(t(replay.playing ? "暂停" : "播放"))}</span></button>
        <div class="mapReplayTrack"><div class="mapReplayLine"></div>${ticks}</div>
        <div class="mapReplayInfo"><strong>${esc(window.PortalI18n.text`修订 ${current?.revision ?? 0}`)}</strong>
          <span>${esc(current ? `${current.changed_by} · ${relativeTime(current.changed_at)}` : "")}</span>
          <p>${esc(current ? layout().describe(current, id => titles.get(id)) : "")}</p></div>
      </footer>`;
    }

    function render({ keepDraft = false } = {}) {
      const map = shownMap();
      if (!map) return;
      const directions = layout().visible(map.directions || [], { showDropped: state.showDropped });
      const positions = layout().radial(directions, state.replay ? {} : map.layout || {});
      const latest = state.replay ? new Set(state.replay.entries[state.replay.index]?.changes
        .filter(change => change.op === "add_direction").map(change => change.direction_id)) : new Set();
      const goal = map.goal || state.project?.description || state.projectId;
      const empty = !directions.length ? window.PortalI18n.html`<div class="mapEmpty"><h2>开始绘制研究地图</h2>
          <p>写下这个项目要攻的几条路线：每条一个方向，主攻、探索或观望由你决定。也可以在右侧请 Project Resident 根据项目的知识起草一版候选方向。</p>
          <button type="button" class="portalButton is-primary" data-map-add data-portal-icon="plus"><span>提出第一个方向</span></button></div>` : "";
      frontierPanel?.remove();
      const retainedDrawer = drawer?.root;
      const editing = drawer?.editing();
      const forms = keepDraft || editing
        ? [...(retainedDrawer?.querySelectorAll("[data-edit-form], [data-note-form]") || [])] : [];
      const focused = forms.some(form => form.contains(document.activeElement)) ? document.activeElement : null;
      retainedDrawer?.remove();
      root.innerHTML = window.PortalI18n.html`<section class="projectMap${state.replay ? " is-replay" : ""}">
        ${toolbarHtml(directions)}
        <div class="mapStage">
          <div class="mapViewport" data-map-viewport>
            <div class="mapWorld" data-map-world style="transform:translate(${state.view.x}px,${state.view.y}px) scale(${state.view.scale})">
              ${edgesHtml(directions, positions)}
              <div class="mapGoal" data-map-goal>${avatarHtml(state.projectId, state.project?.avatar, 56)}<p>${esc(goal)}</p></div>
              ${directions.map(item => nodeHtml(item, positions[item.direction_id], latest)).join("")}
            </div>
            ${empty}
          </div>
          <aside class="mapDrawerHost" data-map-drawer hidden></aside>
        </div>
        ${replayHtml()}
      </section>`;
      window.PortalUIPrimitives.mountIcons(root);
      let host = root.querySelector("[data-map-drawer]");
      if (retainedDrawer) { host.replaceWith(retainedDrawer); host = retainedDrawer; }
      drawer ||= window.PortalProjectMapDrawer.create({
        root: host, apply, assignTeam, formTeam,
        onClose: () => { markSelection(); onSelectionChange?.(null); },
        onSelect: id => select(id),
      });
      drawer.update({ map, teams: teams(), states: state.states, summaries: state.summaries });
      // The drawer normally freezes during edits. Refresh its read-only parts
      // too, so a successful empty response can't leave obsolete details open.
      if (editing) drawer.open(drawer.selected());
      for (const form of forms) {
        const selector = form.hasAttribute("data-edit-form") ? "[data-edit-form]" : "[data-note-form]";
        host.querySelector(selector)?.replaceWith(form);
      }
      focused?.focus({ preventScroll: true });
      showReadStatus();
      markSelection();
      renderFrontier();
      viewportObserver?.disconnect();
      viewportObserver?.observe(root.querySelector('[data-map-viewport]'));
    }

    function markSelection() {
      root.querySelectorAll("[data-node]").forEach(node => node.classList.toggle("is-selected", node.dataset.node === drawer?.selected()));
    }

    function applyView() {
      const world = root.querySelector("[data-map-world]");
      if (world) world.style.transform = `translate(${state.view.x}px,${state.view.y}px) scale(${state.view.scale})`;
    }

    function fit() {
      const viewport = root.querySelector("[data-map-viewport]");
      const map = shownMap();
      if (!viewport || !map) return;
      const directions = layout().visible(map.directions || [], { showDropped: state.showDropped });
      const box = layout().bounds(layout().radial(directions, state.replay ? {} : map.layout || {}));
      const width = viewport.clientWidth || 1000;
      const height = viewport.clientHeight || 700;
      const scale = Math.max(ZOOM.min, Math.min(1.1, Math.min(width / (box.maxX - box.minX), height / (box.maxY - box.minY))));
      state.view = { scale, x: width / 2 - ((box.minX + box.maxX) / 2) * scale, y: height / 2 - ((box.minY + box.maxY) / 2) * scale };
      applyView();
    }

    // -- data ------------------------------------------------------------------------

    function invalidateReads() {
      state.generation++;
      window.clearTimeout(reloadTimer);
      for (const [timer, resolve] of delays) {
        window.clearTimeout(timer);
        resolve();
      }
      delays.clear();
      pending.clear();
    }

    function clearTeam() {
      const hadTeam = !!state.team;
      state.project = state.team = null;
      state.states.clear();
      state.summaries.clear();
      if (hadTeam) onTeam?.({});
    }

    function clearMap() {
      invalidateReads();
      window.clearInterval(state.replay?.timer);
      state.map = state.replay = drawer = drag = null;
      frontierSequence++;
      frontierSurface?.destroy();
      frontierSurface = frontierPanel = null;
      frontierKey = "";
      root.replaceChildren();
      clearTeam();
    }

    function showReadStatus() {
      const status = root.querySelector("[data-map-reads]");
      if (!status) return;
      const messages = new Set();
      for (const { label, phase } of pending.values()) messages.add(`${t(label)} · ${t(phase)}`);
      status.textContent = [...messages].join(" / ");
      status.hidden = !messages.size;
      // Until the output scan succeeds an empty timeline isn't authoritative.
      const empty = drawer?.root.querySelector("[data-note-form] + .is-empty");
      if (empty) empty.hidden = pending.has("outputs");
    }

    // Only reads enter this loop. A reload cancels both queued retries and
    // publication of in-flight responses, including those for the same project.
    async function read(current, key, label, request) {
      for (let attempt = 0; current === state.generation; attempt++) {
        try {
          const result = await request();
          if (current !== state.generation) return null;
          pending.delete(key);
          return result;
        } catch (error) {
          if (current !== state.generation) return null;
          const delay = recoverable(error) && RETRY_DELAYS[attempt];
          pending.set(key, { label, resume: !delay && recoverable(error), phase: delay ? "读取失败，正在重试…" : "读取失败" });
          showReadStatus();
          if (!delay) throw error;
          await new Promise(resolve => {
            const timer = window.setTimeout(() => { delays.delete(timer); resolve(); }, delay);
            delays.set(timer, resolve);
          });
        }
      }
      return null;
    }

    function supplement(current, key, label, request, accept, discard) {
      pending.set(key, { label, phase: "加载中…" });
      return read(current, key, label, request).then(result => {
        if (result && current === state.generation) {
          accept(result);
          if (!state.replay) render({ keepDraft: true });
        }
      }, error => {
        if (current !== state.generation || recoverable(error)) return;
        if ((error.status || error.http_status) === 401 || error.code === "instruction.unauthenticated") {
          resetAccess();
          return;
        }
        discard();
        render({ keepDraft: true });
      });
    }

    async function loadLive(current) {
      const assigned = new Set(state.map.directions.flatMap(direction => direction.teams));
      const leaders = new Set(teams().filter(item => assigned.has(item.lineage_id))
        .map(item => item.leader_resident_id).filter(Boolean));
      for (const cache of [state.states, state.summaries]) {
        for (const id of cache.keys()) if (!leaders.has(id)) cache.delete(id);
      }
      const ids = [...leaders];
      // Bound concurrent reads even on projects with many teams. Each batch
      // publishes independently and retries only its own failed requests.
      const active = new Set();
      for (let start = 0; start < ids.length; start += 128) {
        if (active.size >= 2) await Promise.race(active);
        if (current !== state.generation) return;
        const resident_ids = ids.slice(start, start + 128);
        const batch = (name, label, field, args, cache) => {
          const clear = () => resident_ids.forEach(id => cache.delete(id));
          return supplement(current, name + start, label, async () => {
            const result = await execute(name, { resident_ids, ...args });
            if (!Array.isArray(result?.[field])) throw new Error(t("研究地图读取失败"));
            return result[field];
          }, rows => {
            // A successful empty response removes old values for this batch only.
            clear();
            for (const row of rows) {
              if (resident_ids.includes(row.resident_id)) cache.set(row.resident_id, field === "states" ? row.state : row);
            }
          }, clear);
        };
        const pair = Promise.all([
          batch("ListResidentStates", "工作状态", "states", { include_viewer_state: false }, state.states),
          batch("GetResidentSummaries", "工作摘要", "summaries", { fields: ["current_focus", "recent_results"] }, state.summaries),
        ]);
        active.add(pair);
        pair.then(() => active.delete(pair));
      }
    }

    async function load(projectId, { selected = "" } = {}) {
      if (destroyed || !presented) return null;
      if (state.projectId !== projectId) clearMap();
      else invalidateReads();
      const current = state.generation;
      state.projectId = projectId;
      const first = !state.map;
      if (first) {
        root.innerHTML = window.PortalUIPrimitives.asyncStateHtml({ state: "loading", title: t("正在读取研究地图…"), message: "" });
      }
      let map;
      try {
        map = await read(current, "directions", "研究地图", async () => {
          const result = await mapCall("GetResearchMap", { project_id: projectId, include_outputs: false });
          if (!Array.isArray(result?.directions) || (result.project_id && result.project_id !== projectId)) {
            throw new Error(t("研究地图读取失败"));
          }
          return result;
        });
      } catch (error) {
        if (current !== state.generation) return null;
        if (recoverable(error) && state.map && !root.hidden) return state.map;
        clearMap();
        if (recoverable(error)) pending.set("directions", { label: "研究地图", phase: "读取失败", resume: true });
        root.innerHTML = window.PortalUIPrimitives.asyncStateHtml({ state: "error", title: t("研究地图读取失败"), message: error.message });
        throw error;
      }
      if (!map || current !== state.generation) return null;
      if (map.directions.length && state.map?.revision === map.revision) {
        map.outputs = state.map.outputs;
        map.output_counts = state.map.output_counts;
      }
      state.map = map;
      void supplement(current, "team", "团队", async () => {
        const result = await execute("GetProject", { project_id: projectId, view: "team" });
        if (!result?.project || !result.team) throw new Error(t("研究地图读取失败"));
        return result;
      }, result => {
        state.project = result.project;
        state.team = result.team;
        void loadLive(current);
        onTeam?.(result.team);
      }, clearTeam);
      if (map.directions.length) {
        const clearOutputs = () => { map.outputs = {}; map.output_counts = {}; };
        void supplement(current, "outputs", "产出", async () => {
          const result = await mapCall("GetResearchMap", { project_id: projectId, view: "outputs" });
          if (!result?.outputs || !result.output_counts || (result.project_id && result.project_id !== projectId)) {
            throw new Error(t("研究地图读取失败"));
          }
          if (result.revision !== map.revision) {
            if (current === state.generation) { clearOutputs(); if (!state.replay) render({ keepDraft: true }); }
            throw new Error(t("研究地图读取失败"));
          }
          return result;
        }, result => {
          map.outputs = result.outputs;
          map.output_counts = result.output_counts;
        }, clearOutputs);
      }
      if (!state.replay) render({ keepDraft: true });
      if (first) fit();
      if (selected) select(selected);
      return map;
    }

    async function apply(changes, { select: key = "", expectedRevision = state.map.revision, onCommitted } = {}) {
      const current = state.generation;
      try {
        const result = await mapCall("ApplyResearchMapChanges", {
          project_id: state.projectId, expected_revision: expectedRevision, changes,
        }, "research-map");
        // A concurrent refresh can invalidate this view but cannot undo the write.
        onCommitted?.();
        if (current !== state.generation || !await load(state.projectId)) return null;
        if (key && result.created?.[key]) select(result.created[key]);
        return result;
      } catch (error) {
        if (current !== state.generation) return null;
        if (error?.code === "instruction.version_conflict") {
          await load(state.projectId);
          window.PortalUI.toast(t("地图刚被别人修改过，已刷新，请再操作一次。"), "info");
          throw error;
        }
        throw error;
      }
    }

    function brief(direction) {
      const lines = [
        window.PortalI18n.text`研究方向《${direction.title}》（${direction.direction_id}），项目 ${state.projectId} 的研究地图：/projects?direction=${direction.direction_id}`,
        direction.question ? window.PortalI18n.text`要回答的问题：${direction.question}` : "",
        direction.approach ? window.PortalI18n.text`打法：${direction.approach}` : "",
        direction.expectation ? window.PortalI18n.text`我的期望：${direction.expectation}` : "",
      ];
      return lines.filter(Boolean).join("\n");
    }

    // The user hands a direction to a team: the map names the team, and the
    // team's Leader gets the direction from the user, as if typed in its chat.
    async function assignTeam(direction, lineage) {
      const assigned = await apply([
        { op: "update_direction", direction_id: direction.direction_id, fields: { teams: [...direction.teams, lineage.lineage_id] } },
        { op: "add_note", direction_id: direction.direction_id, kind: "decision", text: window.PortalI18n.text`交给团队「${lineage.title}」` },
      ]);
      if (!assigned || !lineage.leader_resident_id) return;
      const text = [
        window.PortalI18n.text`请你的团队负责这个研究方向。`, brief(direction), "",
        t("推进时：产出的知识条目在 links.related 写上这个方向的 ID；阶段进展用 ApplyResearchMapChanges 的 add_note（kind 为 progress）记在这个方向上；问题有了答案时在对话里告诉我，由我确认结论。"),
      ].join("\n");
      await execute("DeliverMessage", { resident_id: lineage.leader_resident_id, business_ref: direction.direction_id,
        message: { role: "user", content_parts: [{ type: "text", text }] } }, "research-map-assign");
      window.PortalUI.toast(window.PortalI18n.text`已交给「${lineage.title}」，并把方向发给了它的 Leader`);
    }

    // A new team is formed by the Project Resident, which then names it on the map.
    async function formTeam(direction) {
      const residentId = state.team?.project_resident_id;
      if (!residentId) throw new Error(t("Project Resident 尚未就绪"));
      const text = [
        window.PortalI18n.text`请为这个研究方向组建一个新团队：用 CreateLineage 在项目 ${state.projectId} 中新建一个 Lineage 并设好它的 Leader，再把这个方向以“创建团队：”开头发给这位 Leader，由它在新 Lineage 中组建并启动团队。`,
        brief(direction), "",
        t("团队建好后，用 ApplyResearchMapChanges 把这个 Lineage 登记为该方向的负责团队（update_direction 的 teams），再告诉我团队的成员与分工。"),
      ].join("\n");
      await execute("DeliverMessage", { resident_id: residentId, business_ref: direction.direction_id,
        message: { role: "user", content_parts: [{ type: "text", text }] } }, "research-map-form-team");
      window.PortalUI.toast(t("已请 Project Resident 组建团队，进展会出现在右侧对话中"));
    }

    function select(directionId) {
      if (!drawer || state.replay) return;
      drawer.open(directionId);
      showReadStatus();
      markSelection();
      const direction = state.map.directions.find(item => item.direction_id === directionId);
      onSelectionChange?.(direction || null);
      renderFrontier();
      if (frontierOpen) fit();
    }

    function focus(directionId) {
      if (!state.map?.directions.some(d => d.direction_id === directionId)) return false;
      if (!layout().visible(state.map.directions, { showDropped: state.showDropped }).some(d => d.direction_id === directionId)) {
        state.showDropped = true; render();
      }
      select(directionId);
      const position = layout().radial(state.map.directions, state.map.layout || {})[directionId];
      const viewport = root.querySelector('[data-map-viewport]');
      if (position && viewport) {
        state.view.x = viewport.clientWidth / 2 - position.x * state.view.scale;
        state.view.y = viewport.clientHeight / 2 - position.y * state.view.scale;
        applyView();
      }
      return true;
    }

    async function setPresented(value) {
      if (destroyed || presented === Boolean(value)) return;
      presented = Boolean(value);
      root.hidden = true;
      if (!presented) {
        invalidateReads();
        window.clearInterval(state.replay?.timer);
        if (state.replay) state.replay.playing = false;
        void frontierSurface?.setPresented(false); return;
      }
      const currentProject = state.projectId;
      // Reauthorize before exposing retained DOM; load keeps drawer drafts and camera.
      try {
        if (currentProject && !await load(currentProject)) return;
        if (presented && !destroyed) root.hidden = false;
      } catch (error) { presented = false; throw error; }
    }

    async function addDirection() {
      const current = state.generation;
      const answer = await window.PortalUI.prompt({
        title: t("新方向"), message: t("一条要攻的路线。主攻、探索或观望之后都可以再改。"), label: t("名称"),
        choices: [{ value: "focus", label: t("主攻") }, { value: "explore", label: t("探索") }, { value: "watch", label: t("观望") }],
        choice: "explore", choiceLabel: t("姿态"), confirmLabel: t("添加"),
      });
      const title = String(answer?.value || "").trim();
      if (!title || current !== state.generation) return;
      await apply([{ op: "add_direction", key: "new", title, stance: answer.choice }], { select: "new" });
    }

    async function startReplay() {
      const entries = [], generation = state.generation, through_revision = state.map.revision;
      let cursor = "";
      do {
        const page = await mapCall("ListResearchMapChanges", { project_id: state.projectId, through_revision, limit: 500, ...(cursor ? { cursor } : {}) });
        if (generation !== state.generation) return;
        if (page.next_cursor && !(Number(page.next_cursor) > Number(cursor))) throw new Error(t("研究地图读取失败"));
        entries.push(...page.changes);
        cursor = page.next_cursor || "";
      } while (cursor);
      if (!entries.length) { window.PortalUI.toast(t("这张地图还没有修订可以回放"), "info"); return; }
      drawer?.close();
      state.replay = { entries, index: entries.length - 1, playing: false, timer: 0 };
      showReplayAt(entries.length - 1);
    }

    function showReplayAt(index) {
      const replay = state.replay;
      replay.index = Math.max(0, Math.min(replay.entries.length - 1, index));
      const entry = replay.entries[replay.index];
      replay.map = { revision: entry.revision, updated_at: entry.changed_at, updated_by: entry.changed_by, goal: entry.goal,
        directions: entry.directions.map(item => ({ ...item, question: "", approach: "", expectation: "", teams: item.teams || [] })),
        relations: entry.relations || [], layout: {}, notes: [], outputs: {}, output_counts: {} };
      render();
    }

    function stopReplay() {
      window.clearInterval(state.replay?.timer);
      state.replay = null;
      render();
    }

    function togglePlay() {
      const replay = state.replay;
      if (!replay) return;
      if (replay.playing) {
        window.clearInterval(replay.timer);
        replay.playing = false;
        render();
        return;
      }
      if (replay.index >= replay.entries.length - 1) replay.index = -1;
      replay.playing = true;
      replay.timer = window.setInterval(() => {
        if (!state.replay) return;
        if (replay.index >= replay.entries.length - 1) {
          window.clearInterval(replay.timer);
          replay.playing = false;
          render();
          return;
        }
        showReplayAt(replay.index + 1);
      }, 900);
      showReplayAt(replay.index + 1);
    }

    // -- interaction -----------------------------------------------------------------

    let drag = null;
    listen("pointerdown", event => {
      const viewport = event.target.closest("[data-map-viewport]");
      if (!viewport || event.button !== 0 || event.target.closest("button, a, input, select, textarea")) return;
      const node = event.target.closest("[data-node]");
      drag = { node, startX: event.clientX, startY: event.clientY, moved: false,
        origin: node ? { x: parseFloat(node.style.left), y: parseFloat(node.style.top) } : { x: state.view.x, y: state.view.y } };
      viewport.setPointerCapture?.(event.pointerId);
    });
    listen("pointermove", event => {
      if (!drag) return;
      const dx = event.clientX - drag.startX;
      const dy = event.clientY - drag.startY;
      if (!drag.moved && Math.hypot(dx, dy) < 4) return;
      drag.moved = true;
      if (drag.node && !state.replay) {
        drag.node.style.left = `${drag.origin.x + dx / state.view.scale}px`;
        drag.node.style.top = `${drag.origin.y + dy / state.view.scale}px`;
      } else if (!drag.node) {
        state.view.x = drag.origin.x + dx;
        state.view.y = drag.origin.y + dy;
        applyView();
      }
    });
    listen("pointerup", async () => {
      const finished = drag;
      drag = null;
      if (!finished) return;
      if (!finished.moved) {
        if (finished.node) select(finished.node.dataset.node);
        return;
      }
      if (finished.node && !state.replay) {
        const current = state.generation;
        const id = finished.node.dataset.node;
        const position = { x: parseFloat(finished.node.style.left), y: parseFloat(finished.node.style.top) };
        try {
          const result = await mapCall("UpdateResearchMapLayout", { project_id: state.projectId, positions: { [id]: position } });
          if (current !== state.generation) return;
          state.map.layout = result.layout;
          render();
        } catch (error) {
          if (current !== state.generation) return;
          window.PortalUI.toast(window.PortalI18n.text`保存位置失败：${error.message || error}`, "error");
          render();
        }
      }
    });
    listen("wheel", event => {
      const viewport = event.target.closest("[data-map-viewport]");
      if (!viewport || event.target.closest("[data-map-drawer]")) return;
      event.preventDefault();
      const rect = viewport.getBoundingClientRect();
      const cx = event.clientX - rect.left;
      const cy = event.clientY - rect.top;
      const next = Math.max(ZOOM.min, Math.min(ZOOM.max, state.view.scale * Math.exp(-event.deltaY * 0.0015)));
      state.view.x = cx - (cx - state.view.x) * (next / state.view.scale);
      state.view.y = cy - (cy - state.view.y) * (next / state.view.scale);
      state.view.scale = next;
      applyView();
    }, { passive: false });
    listen("keydown", event => {
      const node = event.target.closest?.("[data-node]");
      if (node && (event.key === "Enter" || event.key === " ")) { event.preventDefault(); select(node.dataset.node); }
      if (event.key === "Escape" && drawer?.selected()) drawer.close();
    });
    listen("click", async event => {
      const target = event.target;
      try {
        const back = target.closest("[data-map-back]");
        if (back && common().plainClick(event)) { event.preventDefault(); onBack?.(); return; }
        const link = target.closest('a');
        if (onOpen && link && common().plainClick(event)) {
          const url = new URL(link.href, location.href);
          if (url.origin === location.origin && url.pathname.startsWith('/r/')) {
            event.preventDefault(); onOpen({view:'preview',target:{address:decodeURIComponent(url.pathname.slice(3))}}); return;
          }
          if (url.origin === location.origin && url.pathname === '/lineage' && url.searchParams.get('lineage')) {
            event.preventDefault(); onOpen({view:'frontier',target:{kind:'lineage',id:url.searchParams.get('lineage')}}); return;
          }
        }
        const frontierDirection = target.closest('[data-frontier-direction]');
        if (frontierDirection) { frontierOpen = true; select(frontierDirection.dataset.frontierDirection); return; }
        if (target.closest('[data-map-frontier]')) {
          if (frontierOpen) closeFrontier();
          else { frontierOpen = true; renderFrontier(); fit(); }
          return;
        }
        if (target.closest("[data-map-add]")) return await addDirection();
        if (target.closest("[data-map-fit]")) return frontierOpen && !state.replay ? frontierSurface?.fit() : fit();
        if (target.closest("[data-map-replay]")) return state.replay ? stopReplay() : await startReplay();
        if (target.closest("[data-replay-play]")) return togglePlay();
        const tick = target.closest("[data-replay-index]");
        if (tick) { window.clearInterval(state.replay.timer); state.replay.playing = false; return showReplayAt(Number(tick.dataset.replayIndex)); }
        const accept = target.closest("[data-accept]");
        if (accept) {
          return await apply([{ op: "update_direction", direction_id: accept.dataset.accept, fields: { stance: "explore" } },
            { op: "add_note", direction_id: accept.dataset.accept, kind: "decision", text: t("接纳为探索") }]);
        }
        const discard = target.closest("[data-discard]");
        if (discard && discard.closest("[data-node]")) return await apply(window.PortalProjectMapDrawer.discardChanges(discard.dataset.discard));
      } catch (error) {
        window.PortalUI.toast(window.PortalI18n.text`保存失败：${error.message || error}`, "error");
      }
    });
    listen("change", event => {
      if (event.target.matches("[data-map-dropped]")) { state.showDropped = event.target.checked; render(); }
    });

    // Someone else changed the map: read it again, keeping what is open.
    const onChange = event => {
      const changes = event.detail?.projection_changes?.["research-map"] || {};
      if (!presented || !state.projectId || !(state.projectId in changes) || state.replay || drawer?.editing()) return;
      window.clearTimeout(reloadTimer);
      reloadTimer = window.setTimeout(() => void load(state.projectId).catch(() => {}), 400);
    };
    window.addEventListener("portal:change", onChange);

    function resumeReads() {
      if (presented && state.projectId && !state.replay && [...pending.values()].some(item => item.resume)) {
        void load(state.projectId).catch(() => {});
      }
    }
    window.addEventListener("online", resumeReads, { signal: events.signal });
    window.addEventListener("portal:events-ready", resumeReads, { signal: events.signal });

    function resetAccess() {
      clearMap();
      state.projectId = "";
      root.innerHTML = window.PortalUIPrimitives.asyncStateHtml({ state: "error", title: t("请重新加载"), message: "" });
    }
    window.addEventListener(window.PortalIdentity?.eventName || "portal:identity-changed", event => {
      const next = event.detail?.identity?.username ?? window.PortalIdentity?.username?.();
      if (!next || viewer !== next) resetAccess();
      viewer = next;
    }, { signal: events.signal });
    window.addEventListener("portal:permissions-changed", resetAccess, { signal: events.signal });

    return {
      root,
      load,
      select,
      focus,
      async showLayer(layer, value) {
        if (layer === 'frontier') {
          frontierOpen = true; renderFrontier(); await frontierReady;
          return value ? frontierSurface.focus(value) : true;
        }
        if (layer === 'map' && frontierOpen) closeFrontier();
        return value ? focus(value) : true;
      },
      setPresented,
      editing: () => !!drawer?.editing(),
      selected: () => {
        const id = drawer?.selected();
        return id ? state.map?.directions.find(item => item.direction_id === id) || null : null;
      },
      projectId: () => state.projectId,
      team: () => state.team,
      snapshot: () => JSON.parse(JSON.stringify({ map: state.map, view: state.view, replay: state.replay ? { index: state.replay.index, revision: state.replay.map.revision } : null })),
      destroy() {
        destroyed = true; events.abort();
        viewportObserver?.disconnect();
        frontierSequence++; frontierSurface?.destroy(); frontierPanel?.remove();
        invalidateReads();
        window.removeEventListener("portal:change", onChange);
        window.clearInterval(state.replay?.timer);
      },
    };
  }

  window.PortalProjectMap = Object.freeze({ create });
})();
