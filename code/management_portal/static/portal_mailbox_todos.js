// Generated from the matching .mjs by build_portal_classic_scripts.py.
window.PortalMailboxTodos ??= (function () {
  "use strict";

  let readerSequence = 0;

  function create(container, { onChange = () => {} } = {}) {
    const readerId = `mailbox-todos-${++readerSequence}`;
    const controller = new AbortController();
    const { signal } = controller;
    let readBlocked = false;
    const t = source => window.PortalI18n.t(source);
    const state = { items: [], loaded: false, visible: false, active: false, busy: false, editing: null, saving: null, drag: null, revision: 0, request: null, completedOpen: new Set(), pendingCompletion: new Map() };
    const today = () => new Intl.DateTimeFormat("en-CA", { timeZone: "Asia/Hong_Kong", year: "numeric", month: "2-digit", day: "2-digit" }).format(new Date());
    container.innerHTML = window.PortalI18n.markup('<form class="portalMailboxTodoComposer" data-mailbox-todo-form>' +
      '<textarea rows="2" data-mailbox-todo-text aria-label="待办内容" placeholder="新增待办（最多 100 字）" required></textarea>' +
      '<div class="portalMailboxTodoFormActions"><input type="date" data-mailbox-todo-date aria-label="待办日期" required>' +
      '<span data-mailbox-todo-length aria-live="polite">0/100</span><button type="submit" data-mailbox-todo-save>添加</button></div>' +
      '</form><div class="portalMailboxTodoError" data-mailbox-todo-error role="alert" hidden></div>' +
      '<div class="portalMailboxTodoGroups" data-mailbox-todo-groups></div>');
    const form = container.querySelector("form");
    const text = container.querySelector("[data-mailbox-todo-text]");
    const date = container.querySelector("[data-mailbox-todo-date]");
    const save = container.querySelector("[data-mailbox-todo-save]");
    const groups = container.querySelector("[data-mailbox-todo-groups]");
    const errorBox = container.querySelector("[data-mailbox-todo-error]");
    date.value = today();

    function error(value = "") { errorBox.textContent = value; errorBox.hidden = !value; }
    function validate() {
      const length = Array.from(text.value.trim()).length;
      container.querySelector("[data-mailbox-todo-length]").textContent = length + "/100";
      text.setCustomValidity(length > 100 ? t("待办最多 100 字") : "");
      save.disabled = state.busy || length === 0 || length > 100;
    }
    function resetForm() { text.value = ""; date.value = today(); validate(); }
    function snapshot() {
      return { count: state.items.length, pendingCount: state.items.filter(item => !item.completed).length, loaded: state.loaded };
    }
    const sorted = day => state.items.filter(item => item.date === day).sort((a, b) => a.position - b.position || a.todo_id.localeCompare(b.todo_id));
    function render() {
      // Keep the editor and pointer-capture node intact during background reads.
      if (state.editing || state.drag) { onChange(snapshot()); return; }
      const oldGroups = new Map([...groups.querySelectorAll("[data-mailbox-todo-day]")].map(node => [node.dataset.mailboxTodoDay, node]));
      const oldRows = new Map([...groups.querySelectorAll("[data-mailbox-todo-id]")].map(node => [node.dataset.mailboxTodoId, node]));
      const dates = [...new Set(state.items.map(item => item.date))].sort().reverse();
      groups.querySelector(".portalAgentInboxEmpty")?.remove();
      dates.forEach((day, dayIndex) => {
        let group = oldGroups.get(day);
        if (!group) {
          group = document.createElement("details");
          group.className = "portalMailboxTodoGroup";
          group.dataset.mailboxTodoDay = day;
          group.innerHTML = '<summary><time></time><small></small></summary><div data-mailbox-todo-pending></div>' +
            '<details class="portalMailboxTodoCompleted" data-mailbox-todo-completed><summary><span></span><small></small></summary><div data-mailbox-todo-completed-items></div></details>';
          const completed = group.querySelector("[data-mailbox-todo-completed]");
          completed.dataset.mailboxTodoCompleted = day;
          completed.open = state.completedOpen.has(day);
          completed.querySelector("summary > span").textContent = t("已完成");
        }
        if (groups.children[dayIndex] !== group) groups.insertBefore(group, groups.children[dayIndex] || null);
        group.querySelector("time").textContent = day.slice(2);
        group.querySelector("time").dateTime = day;
        const items = sorted(day);
        const completedCount = items.filter(item => item.completed).length;
        const allCompleted = completedCount === items.length;
        // Keep manual toggles across renders until the day's completion status changes.
        if (group.dataset.allCompleted !== String(allCompleted)) {
          group.dataset.allCompleted = String(allCompleted);
          group.open = !allCompleted;
        }
        group.querySelector("summary > small").textContent = completedCount + "/" + items.length;
        const pendingRows = group.querySelector("[data-mailbox-todo-pending]");
        const completedGroup = group.querySelector("[data-mailbox-todo-completed]");
        const completedRows = completedGroup.querySelector("[data-mailbox-todo-completed-items]");
        completedGroup.hidden = completedCount === 0;
        completedGroup.querySelector("small").textContent = String(completedCount);
        let pendingIndex = 0, completedIndex = 0;
        items.forEach(item => {
          let row = oldRows.get(item.todo_id);
          if (!row) {
            row = document.createElement("div");
            row.className = "portalMailboxTodoRow";
            row.dataset.mailboxTodoId = item.todo_id;
            row.innerHTML = '<span class="portalMailboxTodoGrip" data-mailbox-todo-grip tabindex="0" role="button">⠿</span>' +
              '<input type="checkbox" data-mailbox-todo-check><div class="portalMailboxTodoBody" data-mailbox-todo-body></div>' +
              '<div class="portalMailboxTodoActions"><button type="button" data-mailbox-todo-action="delete"><span data-portal-icon="trash" aria-hidden="true"></span></button></div>';
            const grip = row.querySelector("[data-mailbox-todo-grip]");
            grip.setAttribute("aria-label", t("拖拽排序；Alt+↑/↓ 调序"));
            grip.title = t("拖拽排序；Alt+↑/↓ 调序");
            row.querySelector("[data-mailbox-todo-action]").setAttribute("aria-label", t("删除待办"));
            row.querySelector("[data-mailbox-todo-action]").title = t("删除待办");
          }
          row.classList.toggle("is-completed", item.completed);
          row.style.setProperty("--todo-indent", Number(item.indent) || 0);
          row.querySelector("input").checked = state.pendingCompletion.get(item.todo_id) ?? item.completed;
          row.querySelector("input").disabled = state.busy || state.pendingCompletion.has(item.todo_id);
          row.querySelector("input").setAttribute("aria-label", t("完成待办") + ": " + item.text);
          row.querySelector("[data-mailbox-todo-action]").disabled = state.busy;
          const body = row.querySelector("[data-mailbox-todo-body]");
          if (!body.querySelector("[data-mailbox-todo-content]")) body.innerHTML = '<button type="button" class="portalMailboxTodoContent" data-mailbox-todo-content></button>';
          const content = body.querySelector("button");
          content.textContent = item.text;
          content.title = t("点击编辑；Tab 缩进，Shift+Tab 取消缩进；点击别处保存");
          content.disabled = state.busy;
          const target = item.completed ? completedRows : pendingRows;
          const index = item.completed ? completedIndex++ : pendingIndex++;
          if (target.children[index] !== row) target.insertBefore(row, target.children[index] || null);
        });
      });
      oldRows.forEach((row, id) => { if (!state.items.some(item => item.todo_id === id)) row.remove(); });
      oldGroups.forEach((group, day) => { if (!dates.includes(day)) group.remove(); });
      if (!dates.length && errorBox.hidden) {
        const empty = document.createElement("div");
        empty.className = "portalAgentInboxEmpty";
        empty.textContent = t(state.loaded ? "暂无待办，在上方添加" : "正在读取待办…");
        groups.appendChild(empty);
      }
      window.PortalUIPrimitives.mountIcons(groups);
      onChange(snapshot());
    }
    async function refresh(force = false, reason = "explicit_read") {
      const automatic = !["explicit_read", "mutation", "panel_visible"].includes(reason);
      if (automatic && readBlocked) return;
      if (!automatic) readBlocked = false;
      if (signal.aborted || state.busy || (!force && (state.editing || state.drag))) return;
      if (state.request) return state.request;
      const revision = state.revision;
      const request = window.PortalIdentity.userId().then(userId => {
        if (signal.aborted || revision !== state.revision || (automatic && (!state.visible || document.hidden))) return null;
        return readTodos(userId, {consumer: "mailbox_todos", reader_id: readerId, reasons: [reason]});
      }).then(payload => {
        if (!payload || signal.aborted || revision !== state.revision) return;
        state.items = payload.items || [];
        state.loaded = true;
        error(); render();
      }).catch(reason => {
        if (!signal.aborted && revision === state.revision) {
          readBlocked = [401, 403, 404].includes(Number(reason.status));
          error(reason.message || t("读取待办失败")); render();
        }
      }).finally(() => { if (state.request === request) state.request = null; });
      state.request = request;
      return request;
    }
    const todoItem = resource => ({...resource.attributes, todo_id: resource.resource_id});
    async function readTodos(userId, observation) {
      const items = [];
      let cursor = "";
      const pages = new Set();
      do {
        if (pages.has(cursor)) throw new Error(t("待办分页未继续。"));
        pages.add(cursor);
        const result = await window.PortalInstructionClient.execute("SearchResources", {
          resource_type: "mailbox_todo", user_id: userId, limit: 500, ...(cursor ? {cursor} : {}),
        }, { signal, readObservation: observation });
        items.push(...result.items.map(todoItem));
        cursor = result.next_cursor;
      } while (cursor && !signal.aborted);
      return {items};
    }
    async function mutate(operation, args, expectedVersion) {
      if (state.busy) return false;
      state.busy = true;
      const revision = ++state.revision;
      error(); validate(); render();
      try {
        const {todo_id: resourceId, ...fields} = args;
        const options = {idempotencyKey: "mailbox-todo:" + window.PortalUIPrimitives.randomUUID()};
        const execute = window.PortalInstructionClient.execute;
        let result;
        if (operation === "create") {
          const userId = await window.PortalIdentity.userId();
          if (signal.aborted) return false;
          result = await execute("RegisterResource", {resource_type: "mailbox_todo", fields: {...fields, user_id: userId}}, options);
        } else if (operation === "delete") {
          result = await execute("UnregisterResource", {resource_id: resourceId}, options);
        } else {
          const version = expectedVersion ?? state.items.find(item => item.todo_id === resourceId)?.version;
          if (!Number.isInteger(version) || version < 1) throw new Error(t("请先重新读取待办。"));
          result = await execute("UpdateResource", {resource_id: resourceId, changes: fields.changes}, {...options, expectedVersion: version});
        }
        if (signal.aborted || revision !== state.revision) return false;
        if (operation === "delete") state.items = state.items.filter(item => item.todo_id !== resourceId);
        else if (result.resource) {
          const item = todoItem(result.resource);
          state.items = state.items.filter(value => value.todo_id !== item.todo_id).concat(item);
        }
        state.request = null;
        state.busy = false;
        await refresh(true, "mutation");
        return !signal.aborted && revision === state.revision;
      } catch (reason) {
        if (!signal.aborted && revision === state.revision) error(reason.message || t("保存待办失败"));
        return false;
      } finally {
        if (!signal.aborted && revision === state.revision) { state.busy = false; validate(); render(); }
      }
    }
    function resizeEditor(editor) { editor.style.height = "auto"; editor.style.height = editor.scrollHeight + "px"; }
    async function beginEdit(id) {
      if (state.editing?.id === id || !(await finishEdit()) || state.busy) return;
      const item = state.items.find(value => value.todo_id === id);
      const row = [...groups.querySelectorAll("[data-mailbox-todo-id]")].find(node => node.dataset.mailboxTodoId === id);
      if (!item || !row) return;
      state.revision += 1;
      state.request = null;
      const original = { text: item.text, date: item.date, indent: item.indent || 0 };
      state.editing = { id, row, original, version: item.version, ...original };
      const body = row.querySelector("[data-mailbox-todo-body]");
      body.innerHTML = window.PortalI18n.markup('<textarea class="portalMailboxTodoEditor" data-mailbox-todo-editor aria-label="编辑待办" rows="1"></textarea>' +
        '<input type="date" data-mailbox-todo-edit-date aria-label="待办日期" required><small class="portalMailboxTodoEditHint">Tab / Shift+Tab 缩进 · 点击别处保存</small>');
      const editor = body.querySelector("textarea");
      editor.value = item.text;
      body.querySelector("input").value = item.date;
      editor.focus(); editor.setSelectionRange(editor.value.length, editor.value.length); resizeEditor(editor);
    }
    function finishEdit() {
      if (state.saving) return state.saving;
      const draft = state.editing;
      if (!draft) return Promise.resolve(true);
      const length = Array.from(draft.text.trim()).length;
      if (!length || length > 100 || !draft.row.querySelector("[data-mailbox-todo-edit-date]").checkValidity()) {
        error(t(!length ? "待办不能为空" : length > 100 ? "待办最多 100 字" : "请选择有效日期"));
        return Promise.resolve(false);
      }
      const changes = Object.fromEntries(Object.entries({ text: draft.text.trim(), date: draft.date, indent: draft.indent }).filter(([key, value]) => value !== draft.original[key]));
      if (!Object.keys(changes).length) { state.editing = null; render(); return Promise.resolve(true); }
      draft.row.querySelector("textarea").readOnly = true;
      draft.row.querySelector("[data-mailbox-todo-edit-date]").readOnly = true;
      const pending = mutate("update", { todo_id: draft.id, changes }, draft.version).then(saved => {
        if (state.editing !== draft) return false;
        if (saved) state.editing = null;
        else { draft.row.querySelector("textarea").readOnly = false; draft.row.querySelector("[data-mailbox-todo-edit-date]").readOnly = false; }
        render(); return saved;
      }).finally(() => { if (state.saving === pending) state.saving = null; });
      state.saving = pending;
      return pending;
    }
    text.addEventListener("input", validate, { signal });
    form.addEventListener("submit", async event => {
      event.preventDefault(); validate();
      if (save.disabled || !form.reportValidity() || !(await finishEdit())) return;
      // A User adds to their own list, named explicitly (user_id is required).
      const { username = "" } = await window.PortalIdentity.load().catch(() => ({}));
      const draft = { user_id: username, text: text.value.trim(), date: date.value };
      if (await mutate("create", draft) && text.value.trim() === draft.text && date.value === draft.date) resetForm();
    }, { signal });
    groups.addEventListener("toggle", event => {
      const group = event.target;
      if (!group.isConnected) return;
      if (group.matches("[data-mailbox-todo-completed]")) {
        if (group.open) state.completedOpen.add(group.dataset.mailboxTodoCompleted);
        else state.completedOpen.delete(group.dataset.mailboxTodoCompleted);
      }
    }, { signal, capture: true });
    groups.addEventListener("input", event => {
      if (!state.editing || state.saving) return;
      if (event.target.matches("[data-mailbox-todo-editor]")) { state.editing.text = event.target.value; resizeEditor(event.target); }
      if (event.target.matches("[data-mailbox-todo-edit-date]")) state.editing.date = event.target.value;
    }, { signal });
    groups.addEventListener("keydown", event => {
      const draft = state.editing;
      if (event.target.matches("[data-mailbox-todo-editor]") && draft && !state.saving && !event.isComposing) {
        if (event.key === "Tab") {
          event.preventDefault();
          draft.indent = Math.max(0, Math.min(4, draft.indent + (event.shiftKey ? -1 : 1)));
          draft.row.style.setProperty("--todo-indent", draft.indent);
        } else if (event.key === "Escape") {
          event.preventDefault(); event.stopPropagation(); state.editing = null; error(); render();
        } else if (event.key === "Enter" && (event.ctrlKey || event.metaKey)) { event.preventDefault(); void finishEdit(); }
      } else if (event.target.matches("[data-mailbox-todo-grip]") && event.altKey && ["ArrowUp", "ArrowDown"].includes(event.key)) {
        event.preventDefault();
        const id = event.target.closest("[data-mailbox-todo-id]").dataset.mailboxTodoId;
        void finishEdit().then(saved => saved && mutate("update", { todo_id: id, changes: {order: {direction: event.key === "ArrowUp" ? "up" : "down"}} }));
      }
    }, { signal });
    let pointerFocus = false;
    document.addEventListener("pointerdown", () => { pointerFocus = true; }, { signal, capture: true });
    document.addEventListener("pointerup", () => { pointerFocus = false; }, { signal, capture: true });
    document.addEventListener("pointercancel", () => {
      pointerFocus = false;
      if (state.editing && !state.editing.row.contains(document.activeElement)) void finishEdit();
    }, { signal, capture: true });
    groups.addEventListener("focusout", event => {
      // For pointer focus changes, save on click, after its target has been activated.
      // Otherwise collapsing an editor can move another checkbox before pointerup.
      if (pointerFocus) return;
      // activeElement can still be <body> between blur and the next focus event.
      if (state.editing?.row.contains(event.relatedTarget)) return;
      queueMicrotask(() => { if (state.editing && !state.editing.row.contains(document.activeElement)) void finishEdit(); });
    }, { signal });
    document.addEventListener("click", event => {
      // The clicked text button has just been replaced by its inline editor.
      if (state.editing && !event.composedPath().includes(state.editing.row)) void finishEdit();
    }, { signal });
    groups.addEventListener("change", async event => {
      if (!event.target.matches("[data-mailbox-todo-check]")) return;
      const todo_id = event.target.closest("[data-mailbox-todo-id]").dataset.mailboxTodoId;
      const completed = event.target.checked;
      const pending = state.pendingCompletion;
      pending.set(todo_id, completed);
      event.target.disabled = true;
      try {
        if (await finishEdit() && state.pendingCompletion === pending) await mutate("update", { todo_id, changes: { completed } });
      } finally {
        pending.delete(todo_id);
        if (state.pendingCompletion === pending && !signal.aborted) {
          // render() preserves an unsaved editor, so also restore its checkbox here.
          event.target.checked = Boolean(state.items.find(item => item.todo_id === todo_id)?.completed);
          event.target.disabled = state.busy;
          render();
        }
      }
    }, { signal });
    groups.addEventListener("click", async event => {
      const row = event.target.closest("[data-mailbox-todo-id]");
      if (!row) return;
      const id = row.dataset.mailboxTodoId;
      if (event.target.closest("[data-mailbox-todo-content]")) return void beginEdit(id);
      if (event.target.closest("[data-mailbox-todo-action=delete]") && await finishEdit()) await mutate("delete", { todo_id: id });
    }, { signal });
    function clearDrop() { groups.querySelectorAll(".is-drop-before,.is-drop-after").forEach(row => row.classList.remove("is-drop-before", "is-drop-after")); }
    groups.addEventListener("pointerdown", event => {
      const grip = event.target.closest("[data-mailbox-todo-grip]");
      if (!grip || event.button !== 0 || state.busy) return;
      event.preventDefault();
      state.drag = { id: grip.closest("[data-mailbox-todo-id]").dataset.mailboxTodoId, pointer: event.pointerId, x: event.clientX, y: event.clientY, grip, active: false, placement: null };
      grip.setPointerCapture(event.pointerId);
    }, { signal });
    groups.addEventListener("pointermove", event => {
      const drag = state.drag;
      if (!drag || drag.pointer !== event.pointerId) return;
      if (!drag.active && Math.hypot(event.clientX - drag.x, event.clientY - drag.y) < 5) return;
      drag.active = true;
      drag.grip.closest("[data-mailbox-todo-id]").classList.add("is-dragging");
      event.preventDefault(); clearDrop(); drag.placement = null;
      const hit = document.elementFromPoint(event.clientX, event.clientY);
      if (!groups.contains(hit)) return;
      let target = hit.closest("[data-mailbox-todo-id]");
      let after;
      if (target) { const rect = target.getBoundingClientRect(); after = event.clientY > rect.top + rect.height / 2; }
      else {
        // A collapsed completed section must not become an invisible drop target.
        const day = hit.closest("[data-mailbox-todo-day]");
        target = [...(day?.querySelectorAll("[data-mailbox-todo-id]") || [])]
          .filter(row => !row.closest("details:not([open])")).at(-1);
        after = true;
      }
      if (!target || target.dataset.mailboxTodoId === drag.id) return;
      drag.placement = { [after ? "after_id" : "before_id"]: target.dataset.mailboxTodoId };
      target.classList.add(after ? "is-drop-after" : "is-drop-before");
      const rect = groups.getBoundingClientRect();
      if (event.clientY < rect.top + 28) groups.scrollTop -= 14;
      if (event.clientY > rect.bottom - 28) groups.scrollTop += 14;
    }, { signal });
    async function endDrag(event) {
      const drag = state.drag;
      if (!drag || drag.pointer !== event.pointerId) return;
      state.drag = null; clearDrop();
      drag.grip.closest("[data-mailbox-todo-id]").classList.remove("is-dragging");
      if (drag.grip.hasPointerCapture(event.pointerId)) drag.grip.releasePointerCapture(event.pointerId);
      if (event.type === "pointerup" && drag.active && drag.placement && await finishEdit()) await mutate("update", { todo_id: drag.id, changes: {order: drag.placement} });
      render();
    }
    groups.addEventListener("pointerup", endDrag, { signal });
    groups.addEventListener("pointercancel", endDrag, { signal });
    groups.addEventListener("lostpointercapture", endDrag, { signal });
    // Both Mailbox and To Do expose the shared pending count while open.
    const refreshVisible = reason => { if (state.visible && !document.hidden) return refresh(false, reason); };
    window.addEventListener("focus", () => refreshVisible("focus"), { signal });
    document.addEventListener("visibilitychange", () => refreshVisible("visibilitychange"), { signal });
    window.addEventListener("portal:identity-changed", () => {
      readBlocked = false;
      state.revision += 1;
      Object.assign(state, { request: null, busy: false, items: [], loaded: false, editing: null, saving: null, drag: null, pendingCompletion: new Map() });
      state.completedOpen.clear(); resetForm(); error(); render(); refreshVisible("identity_changed");
    }, { signal });
    const stopUpdates = window.PortalRefreshCoordinator.watchContent("user_todos", null, () => refreshVisible("projection"));
    validate(); render();
    return Object.freeze({
      refresh, snapshot,
      setView({ visible, active }) {
        const refreshNeeded = (visible && !state.visible) || (active && !state.active);
        const finish = state.active && !active;
        state.visible = visible;
        state.active = active;
        if (refreshNeeded) refreshVisible("panel_visible");
        if (finish) void finishEdit();
      },
      destroy() { controller.abort(); stopUpdates(); container.replaceChildren(); },
    });
  }
  return Object.freeze({ create });
}());
