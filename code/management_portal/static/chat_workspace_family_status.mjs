export default (() => {
  // The Family status view, opened from the Chat and from a node's menu: each
  // member's work state, execution account and weekly quota, a session move
  // in progress, and the controls for a member's runtime.
  const DEPENDENCIES = Object.freeze([
    "escapeHtml", "footerTime", "sessionRestartActive",
  ]);

  // A menu opened before Chat loads still shares subsequent policy updates.
  const mixStates = new Map();

  function createFamilyStatus(dependencies) {
    const missing = DEPENDENCIES.filter(name => dependencies?.[name] === undefined);
    if (missing.length) throw new Error(`PortalChatWorkspaceFamilyStatus is missing: ${missing.join(", ")}`);
    const {
      escapeHtml, footerTime, sessionRestartActive,
    } = dependencies;

    function memberMixHtml(id, title, policy, busy = false, soloId = id, soloTitle = title) {
      const solo = policy?.solo_member_id || '';
      const muted = (policy?.muted_member_ids || []).includes(id);
      return `<span class="familyMemberMix" aria-busy="${busy}">${[
        ['mute', 'M', muted, 'Mute：在此门面隐藏此成员的请求、进度与回复，并排除后续自动路由；Mailbox 通知不变'],
        ['solo', 'S', solo === soloId, 'Solo：通过门面单独与此成员对话，显示该成员，即使已 Mute；退出后恢复 Mute 设置'],
      ].map(([mode, label, active, hint]) => `<button type="button" class="familyMemberMixButton" data-family-mix="${mode}" data-member="${escapeHtml(mode === 'solo' ? soloId : id)}" aria-label="${escapeHtml(`${(mode === 'solo' ? soloTitle : title) || id} · ${hint}`)}" title="${escapeHtml(hint)}" aria-pressed="${active}" ${!policy || busy || (mode === 'solo' && !soloId) ? 'disabled' : ''}>${label}</button>`).join('')}</span>`;
    }

    // One in-flight write and one confirmed policy per Family across all mounts.
    // Snapshot notifications trigger a fresh read; their possibly older policy
    // never replaces the result of a just-completed write.
    function acquireMixState(residentId, render) {
      let state = mixStates.get(residentId);
      if (!state) {
        const listeners = new Set();
        let revision = 0, reading = null, unsubscribe = null, refreshPending = false, disposed = false;
        let readingHistory = false, historyRefreshPending = false;
        const notify = () => listeners.forEach(listener => listener());
        async function refreshHistory() {
          historyRefreshPending = true;
          if (readingHistory) return;
          readingHistory = true;
          try {
            while (historyRefreshPending && !disposed && state.available) {
              historyRefreshPending = false;
              try {
                await window.PortalResidentProtocol.loadSnapshot(residentId, {force: true});
              } catch (error) {
                if (!disposed && state.available && !historyRefreshPending && error?.name !== "AbortError") {
                  window.PortalUI?.toast?.(error.message, "warning");
                }
              }
            }
          } finally {
            readingHistory = false;
          }
        }
        state = {
          policy: null, busy: false, available: true,
          refresh() {
            if (disposed || !state.available) return Promise.resolve();
            if (state.busy) { refreshPending = true; return Promise.resolve(); }
            if (reading) return reading;
            const started = ++revision;
            const request = window.PortalInstructionClient.execute('GetFamilyChatPreferences', {resident_id: residentId})
              .then(value => {
                if (started !== revision) return;
                state.policy = value; notify();
              }).catch(error => {
                if (started !== revision) return;
                state.policy = null; notify();
                window.PortalUI?.toast?.(error.message, 'error');
              }).finally(() => { if (reading === request) reading = null; });
            reading = request;
            return request;
          },
          async change(button) {
            if (disposed || state.busy || !state.policy) return;
            const args = {resident_id: residentId, member_id: button.dataset.member,
              control: button.dataset.familyMix, enabled: button.getAttribute('aria-pressed') !== 'true'};
            ++revision; reading = null;
            state.busy = true; notify();
            try {
              const saved = await window.PortalInstructionClient.execute('UpdateFamilyChatPreferences', args);
              if (!state.available) return;
              state.policy = saved;
              notify();
              window.PortalResidentProjection?.invalidate?.(residentId);
              // The receipt unlocks the controls. Rebuilding a deep history
              // window can take several reads, and a newer save needs its own refresh.
              if (!disposed) void refreshHistory();
            } finally {
              state.busy = false; notify();
              if (refreshPending) { refreshPending = false; void state.refresh(); }
            }
          },
          subscribe(listener) {
            listeners.add(listener);
            let released = false;
            return () => {
              if (released) return;
              released = true;
              listeners.delete(listener);
              if (listeners.size) return;
              disposed = true; refreshPending = false; reading = null;
              ++revision; unsubscribe?.(); mixStates.delete(residentId);
            };
          },
        };
        mixStates.set(residentId, state);
        // Delay the initial read until the first mount has assigned its handle.
        queueMicrotask(() => {
          if (!listeners.size) return;
          unsubscribe = window.PortalResidentProjection?.subscribe(residentId, update => {
            if (disposed) return;
            // The owning Resident projection reports deletion/access/recovery.
            // Do not turn an unavailable target into repeated preference reads
            // and global error toasts; the Chat already presents its state.
            state.available = !update?.error;
            if (!state.available) {
              ++revision; reading = null; refreshPending = false;
              state.policy = null; notify();
              return;
            }
            void state.refresh();
          });
          void state.refresh();
        });
      }
      return {state, release: state.subscribe(render)};
    }

    function renderMemberMix(root, id, title, state, speaker, speakerTitle) {
      const template = document.createElement('template');
      template.innerHTML = memberMixHtml(id, title, state.policy, state.busy, speaker, speakerTitle);
      const next = template.content.firstElementChild;
      const current = root.querySelector('.familyMemberMix');
      if (!current || current.querySelector('button')?.dataset.member !== id) {
        root.replaceChildren(next);
        return;
      }
      // Keep the actual buttons (and focus/hover) throughout save and refresh.
      for (const [index, button] of [...current.querySelectorAll('button')].entries()) {
        const updated = next.children[index];
        for (const attribute of [...button.attributes]) if (!updated.hasAttribute(attribute.name)) button.removeAttribute(attribute.name);
        for (const attribute of [...updated.attributes]) {
          if (button.getAttribute(attribute.name) !== attribute.value) button.setAttribute(attribute.name, attribute.value);
        }
      }
      current.setAttribute('aria-busy', String(state.busy));
    }

    // Message attribution and the member table use the same preference owner.
    function createFamilyReplyControls(residentId, root) {
      let family = null, disposed = false, policySignature = '';
      const mix = acquireMixState(residentId, render);
      function render() {
        if (disposed) return;
        const members = new Map((family?.members || []).map(member => [member.resident_id, member]));
        const policy = mix.state.policy;
        const solo = policy?.solo_member_id;
        const name = members.get(solo)?.title || policy?.solo_member_title || solo;
        for (const slot of root.querySelectorAll('[data-family-solo]')) {
          slot.hidden = !solo;
          if (!solo) { slot.replaceChildren(); continue; }
          // Keep the exit button stable across projection and preference reads.
          if (!slot.firstElementChild) slot.innerHTML = '<span></span><button type="button" class="portalButton is-compact" data-family-mix="solo" aria-pressed="true">退出 Solo</button>';
          slot.firstElementChild.textContent = `→ ${name} · Solo${members.has(solo) || policy?.solo_member_title ? '' : '（成员已离开，请退出）'}`;
          slot.title = `${family?.title || 'Family 门面'} → ${name} · Solo 单独对话`;
          const exit = slot.querySelector('button');
          exit.dataset.member = solo;
          exit.disabled = mix.state.busy;
          exit.setAttribute('aria-label', `退出与 ${name} 的 Solo，恢复团队视图，保留 Mute 设置`);
        }
        for (const slot of root.querySelectorAll('[data-family-reply-controls]')) {
          const member = JSON.parse(slot.dataset.familyReplyChain).map(id => members.get(id)).find(Boolean);
          if (member) renderMemberMix(slot, member.resident_id, member.title, mix.state,
            slot.closest("[data-family-reply-member]").dataset.familyReplyMember, slot.dataset.speakerTitle);
          slot.hidden = !member || !mix.state.policy;
        }
      }
      async function onClick(event) {
        const button = event.target.closest('[data-family-reply-controls] [data-family-mix], [data-family-solo] [data-family-mix]');
        if (!button || button.disabled || mix.state.busy) return;
        event.preventDefault();
        const slot = button.closest('[data-family-reply-controls]');
        try {
          await mix.state.change(button);
        } catch (error) { window.PortalUI?.toast?.(error.message, 'error'); }
        finally {
          if (!disposed && slot?.isConnected) slot.querySelector(`[data-family-mix="${button.dataset.familyMix}"]`)?.focus({preventScroll: true});
          else if (!disposed && !mix.state.policy?.solo_member_id) root.querySelector('[role="textbox"]')?.focus({preventScroll: true});
        }
      }
      root.addEventListener('click', onClick);
      return {
        update(value) {
          family = value;
          const next = JSON.stringify(value?.chat_preferences);
          if (next !== policySignature) { policySignature = next; void mix.state.refresh(); }
          render();
        },
        render,
        destroy() {
          disposed = true; mix.release(); root.removeEventListener('click', onClick);
          for (const slot of root.querySelectorAll('[data-family-solo]')) { slot.hidden = true; slot.replaceChildren(); }
        },
      };
    }

    // Navigation to the direct parent Family, independent of chat preferences.
    function createFamilyMemberNavigation(member, titleLine = null, openFamily = null) {
      let disposed = false;
      const breadcrumb = document.createElement('span');
      breadcrumb.className = 'familyChatBreadcrumb';
      breadcrumb.hidden = true;
      titleLine?.prepend(breadcrumb);
      async function resolveFamily() {
        const {lineage} = await window.PortalInstructionClient.execute('GetLineage', {lineage_id: member.lineage_id});
        if (disposed) return;
        const block = (lineage.function_blocks || []).find(block =>
          block.family?.facade !== member.resident_id &&
          (block.id === member.family.family_id || (block.family?.members || []).includes(member.resident_id)));
        const family = block?.family;
        if (!family?.facade) return;
        const facade = (lineage.nodes || []).find(node => node.resident_id === family.facade);
        const name = facade?.title || block.title || 'Family';
        const link = document.createElement('a');
        link.className = 'familyChatReturn';
        link.href = `/lineage?${new URLSearchParams({resident: family.facade, lineage: member.lineage_id, open_chat: '1'})}`;
        link.title = name;
        link.addEventListener('click', event => {
          if (!openFamily || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
          event.preventDefault();
          Promise.resolve(openFamily({resident_id: family.facade, lineage_id: member.lineage_id, title: name}))
            .catch(error => window.PortalUI?.toast?.(error.message, 'error'));
        });
        const arrow = document.createElement('span');
        arrow.textContent = '←';
        arrow.setAttribute('aria-hidden', 'true');
        const label = document.createElement('span');
        label.className = 'familyChatReturnName';
        label.textContent = name;
        link.append(arrow, label);
        const separator = document.createElement('span');
        separator.className = 'familyChatSeparator';
        separator.textContent = '/';
        separator.setAttribute('aria-hidden', 'true');
        breadcrumb.replaceChildren(link, separator);
        breadcrumb.hidden = false;
        titleLine?.classList.add('has-family-return');
      }
      void resolveFamily().catch(error => { if (!disposed) window.PortalUI?.toast?.(error.message, 'error'); });
      return {
        update(value) { member = value; },
        destroy() { disposed = true;
          breadcrumb.remove(); titleLine?.classList.remove('has-family-return'); },
      };
    }

    // The same Family view is opened from Chat and from a node's menu.
    function createFamilyStatusView(residentId, anchor, onSummary = null, getFamily = null, container = null) {
      const root = document.createElement("section");
      root.className = `familyStatusPanel portalHatgOverlayComponent${container ? " is-inline" : ""}`;
      root.hidden = true;
      root.setAttribute("role", container ? "region" : "dialog");
      root.setAttribute("aria-label", window.PortalI18n.t("Family 状态"));
      (container || document.body).append(root);
      const rows = new Map();
      let mix;
      let familyError = "";
      let family = {}, quotaError = "", disposed = false, loading = false, reloadRequested = false;
      let stateGroup, subscribedIds, memberObserver;
      let pendingMemberLoads = 0;
      const byAccount = new Map(), byRoute = new Map();
      const indexAccounts = accounts => {
        byAccount.clear();
        byRoute.clear();
        for (const account of accounts) {
          if (account.account_id && !byAccount.has(account.account_id)) byAccount.set(account.account_id, account);
          const key = JSON.stringify([account.provider, account.backend_route_id]);
          if (!byRoute.has(key)) byRoute.set(key, account);
        }
      };
      const releaseRows = () => {
        memberObserver?.disconnect();
        memberObserver = null;
        stateGroup?.destroy();
        stateGroup = null;
        rows.forEach(row => row.stops?.forEach(stop => stop?.()));
        rows.clear();
      };

      const popoverOptions = { trigger: anchor, panel: root, portal: true,
        placement: "bottom-start", ariaHaspopup: "dialog", closeOnOutside: true, closeOnEscape: true,
        onClose: () => {
          releaseRows();
          if (!onSummary) cleanup();
        } };
      const popover = container ? null : window.PortalOverlay.bindPopover(popoverOptions);
      const isOpen = () => container ? root.isConnected && !root.closest("[hidden]") : popover.isOpen();
      const weekly = account => {
        const q = account?.quota_reserve || {};
        if (q.fresh !== true || (Number.isFinite(q.valid_until) && q.valid_until * 1000 <= Date.now())) return null;
        const ws = (q.windows || []).filter(w => w.window === "seven_day" || w.window_duration_mins === 10080);
        return ws.length && ws.every(w => typeof w.remaining_percent === "number" && Number.isFinite(w.remaining_percent) && w.remaining_percent >= 0 && w.remaining_percent <= 100)
          ? Math.min(...ws.map(w => w.remaining_percent)) : null;
      };
      const isFacade = row => row.detail?.resident?.family?.role === 'facade'
        || (typeof row.detail?.family_facade?.family_id === 'string' && !!row.detail.family_facade.family_id.trim());
      const accountOf = row => {
        if (isFacade(row)) return {};
        const d = row.detail || {}, bound = d.execution_account || {};
        if (bound.account_id) return byAccount.get(bound.account_id) || {};
        const provider = d.provider_session?.provider || bound.provider || d.resident?.backend;
        const route = bound.backend_route_id || d.provider_session?.account_id;
        // An absent route is not an identity. In particular, a new Resident
        // has no provider session yet; never borrow the first account's quota.
        return provider && route ? byRoute.get(JSON.stringify([provider, route])) || {} : {};
      };
      const failed = row => row.snapshot?.state?.work_state === "finalization_failed" || row.lastInputFailed;
      const migration = row => sessionRestartActive(row.restart) ? row.restart : null;
      const label = (row, view) => row.snapshot?.state?.work_state === "finalization_failed" ? window.PortalI18n.t("收尾失败")
        : migration(row)?.phase === "waiting_current_execution" ? window.PortalI18n.t("等待本轮后迁移")
        : migration(row) ? window.PortalI18n.t("迁移中") : failed(row) && !view.working ? window.PortalI18n.t("失败")
        : ((row.snapshot?.state && { running: window.PortalI18n.t("工作中"), queued: window.PortalI18n.t("等待执行"), stopping: window.PortalI18n.t("停止中"), idle: window.PortalI18n.t("空闲") }[view.display_work_state]) || (row.error ? window.PortalI18n.t("状态读取失败") : window.PortalI18n.t("加载中")));
      const runtimeKey = row => JSON.stringify([row.detail?.resident?.backend, row.detail?.execution_account?.account_id,
        row.detail?.provider_session?.provider, row.detail?.provider_session?.account_id]);
      const canEditRuntime = row => row.runtime?.state().canEdit === true;
      const runtimeLabel = row => {
        if (row.settingsLoading && !row.detail?.runtime_settings) return window.PortalI18n.t("读取设置…");
        const settings = row.snapshot?.runtime_settings || row.detail?.runtime_settings || {};
        const catalog = row.catalogKey === runtimeKey(row) ? row.catalog : null;
        const fields = catalog?.runtime_capabilities?.settings
          || row.detail?.backend_capabilities?.runtime_capabilities?.settings || [];
        return [settings.model || catalog?.default_model || window.PortalI18n.t("Provider default"),
          settings.reasoning_effort || window.PortalI18n.t("默认强度"),
          fields.includes("service_tier") ? catalog && !(catalog.service_tiers_by_model?.[settings.model || catalog.default_model] || []).length
            ? window.PortalI18n.t("Fast 不支持") : settings.service_tier === "ultrafast" ? "Ultra-fast" : settings.service_tier === "priority" ? window.PortalI18n.t("Fast 开") : window.PortalI18n.t("Fast 关") : ""].filter(Boolean).join(" · ");
      };
      // A status notification may arrive between pointerdown and click. Keep
      // the table, member rows and controls connected so native link activation
      // and keyboard focus survive updates, including updates to other members.
      const contentKey = node => node.nodeType !== Node.ELEMENT_NODE ? node.nodeType
        : node.dataset.familyStatusRow ? `member:${node.dataset.familyStatusRow}`
          : node.dataset.familyStatusDetailRow ? `details:${node.dataset.familyStatusDetailRow}` : node.tagName;
      const patchContent = (current, next) => {
        let cursor = current.firstChild;
        for (const child of [...next.childNodes]) {
          let match = cursor;
          while (match && contentKey(match) !== contentKey(child)) match = match.nextSibling;
          if (!match) {
            current.insertBefore(child, cursor);
            continue;
          }
          if (match !== cursor) current.insertBefore(match, cursor);
          if (match.nodeType === Node.ELEMENT_NODE) {
            for (const attribute of [...match.attributes]) {
              if (!child.hasAttribute(attribute.name)) match.removeAttribute(attribute.name);
            }
            for (const attribute of [...child.attributes]) {
              if (match.getAttribute(attribute.name) !== attribute.value) match.setAttribute(attribute.name, attribute.value);
            }
            patchContent(match, child);
          } else if (match.nodeValue !== child.nodeValue) match.nodeValue = child.nodeValue;
          cursor = match.nextSibling;
        }
        while (cursor) {
          const nextSibling = cursor.nextSibling;
          cursor.remove();
          cursor = nextSibling;
        }
      };
      let lastMarkup;
      const render = () => {
        if (disposed) return;
        const chatPolicy = mix.state.policy, mixBusy = mix.state.busy;
        let running = 0, queued = 0, attention = 0, busy = loading || pendingMemberLoads > 0;
        const rowHtml = row => {
          const id = row.resident_id, d = row.detail || {}, snap = row.snapshot || {}, account = accountOf(row);
          const view = window.PortalResidentProtocol.stateView(snap.state);
          const workLabel = label(row, view);
          if (view.working) running++;
          if (failed(row) || migration(row)) attention++;
          if (row.settingsLoading) busy = true;
          const facade = isFacade(row);
          const remain = weekly(account), q = account.quota_reserve || {}, backend = d.provider_session?.provider || d.resident?.backend || "—";
          const accountLabel = account.label || d.execution_account?.label || d.execution_account?.account_id || window.PortalI18n.t("自动");
          const queue = Number(snap.state?.queued_count || 0), closed = snap.state?.intake_state === "closed";
          queued += queue;
          const knownIntake = ["open", "closed"].includes(snap.state?.intake_state);
          const gate = row.expanded && window.PortalResidentProtocol.executionGateView(snap.state);
          const settings = d.runtime_settings || {}, error = (snap.state?.work_state === "finalization_failed" && snap.state.error) || row.error || snap.input_states?.find(input => input.state === "failed")?.error?.message || row.restart?.error || "";
          const task = row.expanded && ((snap.messages || []).find(m => m.message_id === snap.state?.active_message_id)
            || (snap.messages || []).find(m => m.role === "user"));
          const taskText = row.expanded && (task?.content_parts || []).filter(p => p.type === "text").map(p => p.text).join("\n");
          const week = (q.windows || []).find(w => w.window === "seven_day" || w.window_duration_mins === 10080);
          const reset = week?.resets_at ? footerTime(typeof week.resets_at === "number" ? new Date(week.resets_at * 1000).toISOString() : week.resets_at) : "未知";
          const mix = row.role === 'member' ? memberMixHtml(id, row.title, chatPolicy, mixBusy, facade && chatPolicy?.solo_member_id !== id ? '' : id) : '';
          const href = `/lineage?${new URLSearchParams({ resident: id, lineage: family.lineage_id || "", open_chat: "1" })}`;
          const work = window.PortalI18n.html`<div class="familyStatusWork" data-working="${view.working}">${escapeHtml(workLabel)}</div>${queue ? window.PortalI18n.html`<div class="familyStatusQueue">排队 ${queue}</div>` : ""}`;
          return window.PortalI18n.html`<tr data-family-status-row="${escapeHtml(id)}"><td data-label="节点"><div class="familyMemberIdentity"><a class="messageMetaLink familyStatusName" href="${escapeHtml(href)}" title="${escapeHtml(row.title || id)}">${escapeHtml(row.title || id)}</a><button type="button" class="portalButton is-quiet familyStatusDetailsToggle" data-family-status-detail="${escapeHtml(id)}" title="${escapeHtml(workLabel)} · 展开工作详情" aria-label="${escapeHtml(row.title || id)} · 工作详情" aria-expanded="${row.expanded ? "true" : "false"}">···</button></div></td><td data-label="backend">${facade ? window.PortalI18n.html`<span class="familyStatusFacade">Family 门面</span>` : window.PortalI18n.html`<button type="button" class="portalButton is-quiet familyStatusAccount" data-family-status-settings="${escapeHtml(id)}" aria-haspopup="dialog" title="${escapeHtml(window.PortalI18n.text`${row.title || id} · 成员运行设置`)}" ${!canEditRuntime(row) && row.runtime?.state().canRestart !== true || row.settingsLoading || migration(row) ? "disabled" : ""}><span><span>${escapeHtml(`${backend} · ${accountLabel}`)}</span>${canEditRuntime(row) || d.runtime_settings ? window.PortalI18n.html`<span class="familyStatusRuntime"><span>${escapeHtml(runtimeLabel(row))}</span></span>` : ""}</span><span aria-hidden="true">▾</span></button>`}</td><td data-label="周剩余" title="${escapeHtml(facade ? window.PortalI18n.t("门面无独立模型 Session") : (remain === null ? q.fresh === false ? window.PortalI18n.t("观测过期，待刷新") : window.PortalI18n.t("无有效周额度观测") : window.PortalI18n.text`周额度重置：${reset}`))}"><span class="familyStatusQuotaValue">${facade ? "—" : remain === null ? q.currency && q.fresh === true ? escapeHtml(`${q.remaining_balance} ${q.currency}`) : window.PortalI18n.t("未知") : `${remain.toFixed(0)}%`}</span>${remain !== null ? window.PortalI18n.html`<span class="familyStatusQuotaTrack" aria-hidden="true"><span style="width:${remain}%"></span></span>` : ""}</td><td data-label="工作状态">${work}<button class="portalButton is-compact familyStatusIntake" role="switch" aria-checked="${closed ? "false" : "true"}" aria-label="${escapeHtml(window.PortalI18n.text`${row.title || id}接单`)}" aria-description="${escapeHtml(window.PortalI18n.t("关闭接单只暂停后续任务，当前工作继续"))}" data-portal-tooltip-opt-out="1" data-family-status-intake="${escapeHtml(id)}" ${!knownIntake || d.allows?.SetIntakeOpen !== true || migration(row) || row.intakeBusy ? "disabled" : ""}><span aria-hidden="true" class="familyIntakeTrack"></span><span>${knownIntake ? snap.state.intake_state : window.PortalI18n.t("未知")}</span></button></td><td data-label="门面展示">${mix || "—"}</td></tr>${row.expanded ? window.PortalI18n.html`<tr data-family-status-detail-row="${escapeHtml(id)}"><td colspan="5" class="familyStatusDetails"><dl>${!facade && gate.text ? `<dt>${escapeHtml(window.PortalI18n.t("执行保护"))}</dt><dd>${escapeHtml(gate.text)}</dd>` : ""}<dt>工作状态</dt><dd>${escapeHtml(workLabel)}${queue ? ` · 排队 ${queue}` : ""}</dd><dt>职责</dt><dd>${escapeHtml(d.resident?.description || window.PortalI18n.t("未填写"))}</dd><dt>模型</dt><dd>${escapeHtml(facade ? window.PortalI18n.t("门面无独立模型 Session") : [settings.model, settings.reasoning_effort].filter(Boolean).join(" · ") || window.PortalI18n.t("默认"))}</dd><dt>当前任务</dt><dd>${escapeHtml(taskText.slice(0, 800) || window.PortalI18n.t("无当前任务"))}</dd><dt>开始处理</dt><dd>${escapeHtml(footerTime(task?.activated_at || task?.created_at) || "—")}</dd><dt>最近活动</dt><dd>${escapeHtml(footerTime(snap.messages?.at(-1)?.created_at) || "—")}</dd><dt>周额度重置</dt><dd>${escapeHtml(reset)}</dd>${error ? window.PortalI18n.html`<dt>错误</dt><dd>${escapeHtml(typeof error === "string" ? error : JSON.stringify(error))}</dd>` : ""}</dl><a class="messageMetaLink" href="/lineage?${escapeHtml(new URLSearchParams({ lineage: family.lineage_id || "", resident: id }).toString())}">在画布定位</a></td></tr>` : ""}`;
        };
        const missingSolo = chatPolicy?.solo_member_id && !rows.has(chatPolicy.solo_member_id) && !chatPolicy.solo_member_title;
        const soloNotice = missingSolo ? `<p class="paneNote">Solo 成员已离开 <button type="button" class="portalButton is-compact" data-family-mix="solo" data-member="${escapeHtml(chatPolicy.solo_member_id)}" aria-pressed="true" ${mixBusy ? 'disabled' : ''}>取消 Solo</button></p>` : '';
        const table = window.PortalI18n.html`<table><thead><tr><th scope="col">节点</th><th scope="col">backend</th><th scope="col">周剩余</th><th scope="col">工作状态</th><th scope="col">静音 / 对话</th></tr></thead><tbody>${Array.from(rows.values(), rowHtml).join("")}</tbody></table>`;
        root.setAttribute("aria-busy", String(busy));
        onSummary?.(`运行 ${running} · 排队 ${queued} · 需关注 ${attention}`);
        // Preserve keyboard focus and detail expansion during live refresh.
        const active = document.activeElement;
        const focusKey = active?.closest("[data-family-status-row]")?.dataset.familyStatusRow;
        const mixAction = active?.dataset.familyMix;
        const action = active?.dataset.familyStatusDetail ? "detail" : active?.dataset.familyStatusSettings ? "settings" : active?.dataset.familyStatusIntake ? "intake" : "";
        root.setAttribute("aria-label", window.PortalI18n.text`${family.title || "Family"} · 成员状态`);
        const markup = window.PortalI18n.html`<div class="familyStatusBody">${familyError ? `<p role="alert">${escapeHtml(familyError)}</p>` : ""}${soloNotice}${quotaError ? window.PortalI18n.html`<p class="paneNote">额度暂不可用：${escapeHtml(quotaError)}</p>` : ""}${table}${!loading && !familyError && !rows.size ? window.PortalI18n.html`<p>暂无成员状态</p>` : ""}</div>${rows.size ? window.PortalI18n.html`<p class="familyStatusIntakeNote">关闭接单只暂停后续任务，当前工作继续</p>` : ""}`;
        if (markup === lastMarkup) return;
        const template = document.createElement('template');
        template.innerHTML = markup;
        // The patch retains the scrolling element and its native scroll position.
        patchContent(root, template.content);
        lastMarkup = markup;
        if (focusKey && mixAction) root.querySelector(`[data-family-status-row="${CSS.escape(focusKey)}"] [data-family-mix="${CSS.escape(mixAction)}"]`)?.focus({ preventScroll: true });
        if (focusKey && action) root.querySelector(`[data-family-status-${action}="${CSS.escape(focusKey)}"]`)?.focus({ preventScroll: true });
      };
      mix = acquireMixState(residentId, () => scheduleRender());
      let quotaRequest = null, quotaBlocked = false;
      const loadQuota = () => {
        if (disposed || !isOpen() || document.hidden) return;
        if (quotaBlocked) return;
        if (quotaRequest) return quotaRequest;
        // Home owns quota sampling and freshness. Reads here reuse its cached summary.
        quotaRequest = window.PortalInstructionClient.execute("GetAgentStatusSummary").then(summary => {
          if (disposed) return;
          indexAccounts(summary.accounts || []); quotaError = ""; scheduleRender();
        }).catch(error => {
          if (disposed) return;
          quotaBlocked = [401, 403, 404].includes(Number(error.status));
          indexAccounts([]); quotaError = error.message; scheduleRender();
        }).finally(() => { quotaRequest = null; });
        return quotaRequest;
      };
      let paintPending = false;
      const scheduleRender = () => {
        if (!loading && !pendingMemberLoads) { render(); return; }
        if (paintPending || disposed) return;
        paintPending = true;
        requestAnimationFrame(() => { paintPending = false; render(); });
      };
      // One batch can fan out to several synchronous member updates.
      let statePaintPending = false;
      const scheduleStateRender = () => {
        if (loading) { scheduleRender(); return; }
        if (statePaintPending) return;
        statePaintPending = true;
        queueMicrotask(() => {
          statePaintPending = false;
          if (!disposed && isOpen()) scheduleRender();
        });
      };
      const load = async (refresh = false) => {
        familyError = ""; loading = true;
        void loadQuota();
        try {
          void mix.state.refresh();
          const cache = window.PortalResidentProjection;
          const knownFamily = getFamily?.() || (!refresh && cache?.peek?.(residentId)?.family_facade);
          if (!knownFamily) render();
          family = knownFamily || (await (cache?.load
            ? cache.load(residentId, {force: refresh})
            : window.PortalResidentService.projection({residentId}))).family_facade || {};
          if (disposed || !isOpen()) return;
          const nodes = family.nodes || (family.members || []).map(m => ({ ...m, role: "member" }));
          const liveIds = new Set(nodes.map(node => node.resident_id));
          for (const [id, row] of rows) if (!liveIds.has(id)) {
            row.stops?.forEach(stop => stop?.()); rows.delete(id);
          }
          for (const node of nodes) {
            let row = rows.get(node.resident_id);
            if (!row) {
              row = { ...node, detail: cache?.peek?.(node.resident_id), stops: [] }; rows.set(node.resident_id, row);
              row.stops.push(() => row.subscription?.destroy());
            } else Object.assign(row, node);
          }
          render();
          if (knownFamily && container) {
            // Give the cached roster a rendering opportunity before subscribing to every member.
            await new Promise(resolve => setTimeout(resolve, 0));
            if (disposed || !isOpen()) return;
          }
          // One shared state subscription covers the roster. Only expanded
          // rows need message content or conversation event history.
          if (!stateGroup || liveIds.size !== subscribedIds.size || [...liveIds].some(id => !subscribedIds.has(id))) {
            stateGroup?.destroy();
            subscribedIds = liveIds;
            stateGroup = window.PortalResidentProtocol.acquireStates([...liveIds], update => {
              if (disposed || !isOpen()) return;
              if (update.type === "error") { familyError = update.error.message; scheduleRender(); return; }
              familyError = "";
              for (const id of update.replace === false ? update.changedResidentIds : liveIds) {
                const row = rows.get(id);
                if (!row) continue;
                const state = update.states[id];
                row.snapshot = state ? {...row.snapshot, state} : {};
                row.lastInputFailed = state && window.PortalResidentProtocol.stateSnapshot(id, {viewerOnly: true}).latest_input_status === "failed";
              }
              scheduleStateRender();
            }, {load: false, consumer: "family_member", delivery: "delta", includeViewerState: false});
          }
          const statuses = stateGroup.load({force: refresh}).catch(() => {});
          const loadMember = async node => {
            const row = rows.get(node.resident_id);
            if (!row) return;
            try {
              if (!row.runtime) {
                row.runtime = window.PortalResidentRuntimeController.bind(node.resident_id, {
                  familySummary: true,
                  readProjection: cache?.load ? id => cache.load(id) : undefined,
                  onState: view => {
                    if (disposed || rows.get(node.resident_id) !== row) return;
                    if (view.detail) {
                      row.detail = { ...view.detail, runtime_settings: view.settings };
                      row.snapshot = { ...row.snapshot, runtime_settings: view.settings };
                      row.catalog = view.catalog; row.catalogKey = runtimeKey(row);
                    }
                    row.settingsLoading = view.loading || view.busy;
                    row.restart = view.restart; scheduleRender();
                  },
                });
                row.stops.push(() => row.runtime.destroy());
              }
              row.error = "";
              const view = await row.runtime.load();
              if (disposed || rows.get(node.resident_id) !== row) return;
              row.detail = { ...view.detail, runtime_settings: view.settings };
            } catch (error) {
              if (disposed || rows.get(node.resident_id) !== row) return;
              row.error = error.message;
            }
            scheduleRender();
          };
          // Keep every member's live state, but only fetch individual
          // projections, settings and catalogs for rows the reader can see.
          memberObserver?.disconnect();
          const waiting = new Map();
          let running = 0;
          const drain = () => {
            while (waiting.size && running < 4 && !disposed && isOpen() && memberObserver === observer) {
              const [row, target] = waiting.entries().next().value;
              waiting.delete(row);
              observer?.unobserve(target);
              if (rows.get(row.resident_id) !== row) continue;
              running++;
              pendingMemberLoads++;
              root.setAttribute("aria-busy", "true");
              void loadMember(row).finally(() => {
                running--;
                pendingMemberLoads--;
                drain();
                if (!pendingMemberLoads && !disposed && isOpen()) render();
              });
            }
          };
          const observer = memberObserver = typeof IntersectionObserver === "function"
            ? new IntersectionObserver(entries => {
                if (disposed || memberObserver !== observer) return;
                for (const entry of entries) {
                  const row = rows.get(entry.target.dataset.familyStatusRow);
                  if (!row) continue;
                  if (entry.isIntersecting) waiting.set(row, entry.target);
                  else waiting.delete(row);
                }
                drain();
              }, container ? {} : {
                // A narrow popover can fit less than a row below its anchor.
                // Have the adjacent row's controls ready for keyboard focus.
                root: root.querySelector(".familyStatusBody"), rootMargin: "80px 0px",
              }) : null;
          if (observer) {
            for (const tr of root.querySelectorAll("tr[data-family-status-row]")) observer.observe(tr);
          } else {
            for (const row of rows.values()) waiting.set(row, null);
            drain();
          }
          await statuses;
          loading = false; render();
        } catch (error) {
          familyError = error.message;
          render();
        }
        finally {
          loading = false;
          if (!disposed) root.setAttribute("aria-busy", String(pendingMemberLoads > 0 || [...rows.values()].some(row => row.settingsLoading)));
          if (reloadRequested) {
            reloadRequested = false;
            if (!disposed && isOpen()) void load(true);
          }
        }
      };
      async function loadDetails(row) {
        const id = row.resident_id;
        const current = () => !disposed && rows.get(id) === row && row.expanded && row.subscription === subscription;
        let subscription;
        const display = snapshot => {
          if (!current()) return;
          row.snapshot = {...row.snapshot, ...snapshot, state: row.snapshot?.state || snapshot.state};
          scheduleRender();
        };
        subscription = window.PortalResidentProtocol.acquire(id, update => {
          if (update.snapshot) display(update.snapshot);
        }, {load: false, consumer: "family_member", observationRoot: root});
        row.subscription = subscription;
        try {
          display(await subscription.load({historyLimit: 1}));
          if (!current()) return;
          const activeId = row.snapshot?.state?.active_message_id;
          if (!activeId || row.snapshot.messages?.some(m => m.message_id === activeId)) return;
          const result = await window.PortalInstructionClient.execute("GetMessage", {resident_id: id, message_id: activeId});
          if (current() && result.message && row.snapshot?.state?.active_message_id === activeId
              && !row.snapshot.messages?.some(m => m.message_id === activeId)) {
            display({messages: [...(row.snapshot.messages || []), result.message]});
          }
        } catch (error) {
          if (current()) { row.error = error.message; scheduleRender(); }
        }
      }
      root.addEventListener("click", async event => {
        try {
          const mixButton = event.target.closest('[data-family-mix]');
          if (mixButton && !mixButton.disabled) {
            await mix.state.change(mixButton);
            return;
          }
          const detail = event.target.closest("[data-family-status-detail]");
          if (detail) {
            const row = rows.get(detail.dataset.familyStatusDetail);
            if (!row) return;
            row.expanded = !row.expanded;
            if (!row.expanded) {
              row.subscription?.destroy();
              row.subscription = null;
              row.snapshot = {state: row.snapshot?.state};
              render();
              return;
            }
            render();
            await loadDetails(row);
            return;
          }
          const intake = event.target.closest("[data-family-status-intake]");
          if (intake) {
            const row = rows.get(intake.dataset.familyStatusIntake);
            if (intake.disabled || row.intakeBusy) return;
            row.intakeBusy = true; render();
            try {
              await window.PortalResidentService.setIntake({ resident_id: row.resident_id, open: row.snapshot.state.intake_state === "closed" });
              await stateGroup?.load({force: true, residentIds: [row.resident_id]});
            } finally { row.intakeBusy = false; render(); }
            return;
          }
          const settingsButton = event.target.closest("[data-family-status-settings]");
          if (settingsButton) {
            const row = rows.get(settingsButton.dataset.familyStatusSettings);
            if (!row || settingsButton.disabled) return;
            if (popover) {
              popover.close();
              anchor.focus();
            }
            await window.PortalNav.openResidentMenu({residentId: row.resident_id, tab: "display"});
            return;
          }
        } catch (error) { window.PortalUI?.toast?.(error.message, "error"); }
      });
      const refreshVisibleQuota = () => { if (!document.hidden && isOpen()) { render(); return loadQuota(); } };
      const stopUpdates = window.PortalRefreshCoordinator.watchContent("account_quota", null, refreshVisibleQuota);
      document.addEventListener('visibilitychange', refreshVisibleQuota);
      function cleanup() {
        if (disposed) return;
        stopUpdates();
        document.removeEventListener('visibilitychange', refreshVisibleQuota);
        disposed = true;
        mix.release();
        releaseRows();
        popover?.destroy(); root.remove();
      }
      return { open() { quotaBlocked = false; if (container) root.hidden = false; else popover.open(); if (!loading) void load(); },
        refresh() {
          if (disposed || !isOpen()) return;
          quotaBlocked = false;
          if (loading) reloadRequested = true;
          else void load(true);
        },
        close() { if (container) root.hidden = true; else popover.close(); }, isOpen, destroy: cleanup };
    }

    function mountFamilyStatus(residentId, container) {
      const view = createFamilyStatusView(residentId, null, null, null, container);
      view.open();
      return view;
    }

    async function openFamilyStatus(residentId, options = {}) {
      const anchor = options.anchor || document.querySelector(".portalWorkspaceHead .paneHeadActions") || document.body;
      const view = createFamilyStatusView(residentId, anchor);
      view.open();
      return view;
    }

    return Object.freeze({
      createFamilyStatusView, createFamilyMemberNavigation, createFamilyReplyControls, mountFamilyStatus, openFamilyStatus,
    });
  }

  return Object.freeze({
    createFamilyStatus, dependencies: DEPENDENCIES,
  });
})();
