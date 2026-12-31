import PortalDetailSurface from "./portal_detail_surface.mjs";
export default (() => {
  function create() {
    const host = document.createElement("div");
    const menu = PortalDetailSurface.menu;
    const groups = [
      ["身份", [["identity", "基本信息", "Identity"], ["details", "权限", "Details"]]],
      ["配置", [["display", "运行", "Display"], ["reporting", "指令与汇报", "Reporting"],
        ["tools", "工具与 Skill", "Tools"], ["harness", "Prompt 与 Harness", "Harness"]]],
      ["工作", [["duties", "职责", "Duties"], ["memory", "记忆", "Memory"], ["mailbox", "Mailbox", "Mailbox"]]],
    ];
    const tabs = groups.map(([label, entries]) => window.PortalI18n.html`
      <div class="nodeSettingsTabGroup" role="group" aria-label="${window.PortalI18n.t(label)}">
        <span class="nodeSettingsTabGroupLabel" aria-hidden="true">${window.PortalI18n.t(label)}</span>
        ${menu.tabs(entries.map(([key, label, stem]) => ({
          key, label, id: `node${stem}Tab`, panel: `node${stem}Panel`,
        })), { attribute: "data-resident-tab", active: "identity" })}
      </div>`).join("");
    host.innerHTML = menu.frame({
      titleId: "nodeSettingsTitle", overlayId: "nodeSettingsModal", surfaceClass: "nodeSettingsSurface",
      headerActions: window.PortalI18n.html`<button id="nodeMenuPin" class="portalButton is-icon" type="button" data-portal-icon="pin" aria-label="置顶" aria-pressed="false" disabled></button>`,
      identity: menu.identity({
        portrait: '<div class="residentMenuPortrait" id="nodeMenuPortrait"></div>',
        name: window.PortalI18n.html`<strong id="nodeMenuName"></strong><button class="portalButton is-icon is-quiet" id="nodeMenuRename" type="button" aria-label="重命名" data-portal-icon="edit"></button>`,
        meta: window.PortalI18n.html`<div class="residentMenuMeta">
                <div class="residentMenuIdRow"><code id="nodeResidentIdentityReadout"></code><section id="nodeSettingsIntake"><span>接单状态</span><button class="portalButton is-compact residentMenuToggle" id="nodeSettingsIntakeToggle" type="button" aria-label="切换接单状态"><span id="nodeSettingsIntakeState">OPEN</span></button><span id="nodeSettingsIntakeHint" class="residentMenuIntakeHint"></span></section></div>
                <div class="residentMenuLineage"><span id="nodeLineageIdentityReadout"></span><button class="portalButton is-compact" id="transferNodeBtn" type="button" aria-expanded="false" aria-controls="nodeTransferFields">移动</button></div>
              </div>`,
      }),
      body: menu.layout({
        layoutClass: "nodeSettingsBody", panelsClass: "nodeSettingsPanels",
        rail: window.PortalI18n.html`<nav class="nodeSettingsTabs residentMenuNavigation" aria-label="菜单分栏">
          ${menu.rail({ label: "模块中的部件", tabs: "", className: "residentMenuGroupTabs", attributes: 'id="nodeMenuGroupTabs" hidden' })}
          ${menu.rail({ label: "节点设置分栏", tabs, className: "nodeSettingsResidentTabs" })}
        </nav>`,
        panels: window.PortalI18n.html`
        <div class="residentMenuGroupPanel" id="nodeMenuGroupPanel" role="tabpanel" hidden></div>
        <p id="nodeMenuStatus" role="status" hidden></p>
        <section id="nodeDutiesPanel" class="nodeDutiesPanel" role="tabpanel" aria-labelledby="nodeDutiesTab" hidden><div id="nodeDutiesRows" aria-live="polite"></div></section>
        <section id="nodeMemoryPanel" class="nodeDutiesPanel" role="tabpanel" aria-labelledby="nodeMemoryTab" hidden><h3>工作摘要</h3><div id="nodeJournalRows" aria-live="polite"></div><button class="portalButton" type="button" id="nodeJournalRetry" hidden>重试</button><h3>进入上下文的内容</h3><div id="nodeMemoryRows" aria-live="polite"></div></section>
        <section id="nodeHarnessPanel" class="nodeHarnessPanel" role="tabpanel" aria-labelledby="nodeHarnessTab" hidden><div id="nodeHarnessContent"></div></section>
        <section id="nodeToolsPanel" role="tabpanel" aria-labelledby="nodeToolsTab" hidden><div id="nodeToolsEditor"></div><section id="nodeMenuExtensions" aria-label="扩展" hidden></section></section>
        <section id="nodeDetailsPanel" role="tabpanel" aria-labelledby="nodeDetailsTab" hidden></section>
        <section id="nodeMailboxPanel" class="nodeMailboxPanel" role="tabpanel" aria-labelledby="nodeMailboxTab" hidden></section>
        <section id="nodeIdentityPanel" role="tabpanel" aria-labelledby="nodeIdentityTab">
          <div id="nodeMenuFamilySettings" hidden></div>
          <section id="nodeOverview" class="residentOverview" hidden>
            <div class="residentOverviewHeading">
              <h3>概览</h3><span class="residentOverviewState"></span>
              <span class="residentOverviewActivity" hidden>最近活动 <time></time></span>
            </div>
            <div class="residentOverviewBody">
              <dl class="residentOverviewFacts"></dl>
              <dl class="residentOverviewCounts"></dl>
            </div>
          </section>
          <section class="residentIdentityDetails"><h3>名称与说明</h3>
          <section id="nodeMenuAvatar" aria-label="Resident avatar"></section>
          <div class="menuRow residentMenuDescription" id="nodeDescriptionReadout">
            <div class="menuRowCopy"><strong>说明</strong><p id="nodeDescriptionText"></p><small id="nodeDescriptionSource" hidden></small></div>
            <button class="portalButton is-compact" id="nodeDescriptionEdit" type="button" disabled>编辑</button>
          </div>
          <form id="nodeSettingsForm" class="nodeSettingsForm" hidden>
            <div id="nodeMenuRenameFields">
              <label><span id="nodeSettingsNameLabel">Resident 名称</span><input id="nodeSettingsName" maxlength="120" required autocomplete="off" /></label>
              <label><span>说明</span><textarea id="nodeSettingsDescription" rows="4" maxlength="8000" readonly></textarea></label>
              <button id="nodeIdentitySave" class="portalButton is-primary" type="submit">保存</button>
              <button class="portalButton" type="button" id="nodeMenuRenameCancel">取消</button>
            </div>
          </form>
          </section><p class="residentMenuSaveStatus" id="nodeIdentitySaveStatus" role="status" hidden></p>
          <div id="nodeTransferFields" hidden><p>转移保留 Resident 身份与会话，并迁移自有 Workspace。未保存的名称不会提交。</p><p id="nodeTransferFamily" hidden></p><label class="portalField"><span>目标 Lineage</span><select id="nodeTransferTarget" disabled><option value="">加载中…</option></select></label><p id="nodeTransferStatus" role="status"></p><button class="portalButton is-primary" id="nodeTransferConfirmBtn" type="button" disabled>确认转移</button></div>
          <section class="menuRow residentMenuDanger"><button class="portalButton is-compact is-danger" id="removeNodeBtn" type="button">删除节点</button></section>
        </section>
        <section id="nodeDisplayPanel" role="tabpanel" aria-labelledby="nodeDisplayTab" hidden>
          <section id="nodeMenuRuntime" aria-label="运行设置"><p>正在读取运行设置…</p></section>
          <div class="residentMenuSession" id="nodeMenuSession"><span>Session ID</span><code id="nodeMenuSessionId" role="status">读取中…</code><button class="portalButton is-icon is-quiet" id="nodeMenuCopySession" type="button" aria-label="复制 Session ID" title="复制当前后端会话的完整 Session ID" data-portal-icon="copy" disabled></button></div>
        </section>
        <section id="nodeReportingPanel" role="tabpanel" aria-labelledby="nodeReportingTab" hidden>
          <section id="nodeMenuPrompt" aria-label="业务指令"></section>
          <section id="nodeMenuReporting" aria-label="汇报设置"></section>
        </section>
        `,
      }),
    });
    const modal = host.firstElementChild;
    document.body.append(modal);
    const hooks = {};
    const dialog = window.PortalUI.createDialogController({
      modal, openClass: "portalDialogOpen", backdropClose: true, escapeClose: true,
      beforeClose: () => hooks.beforeClose?.(),
      onClose: () => hooks.onClose?.(),
    });
    modal.querySelector("[data-portal-detail-close]").addEventListener("click", () => dialog.close());
    window.PortalUIPrimitives.mountIcons(modal);
    return {modal, dialog, hooks};
  }

  function fillOverview(modal, id, node, lineage, projection, summary = "") {
    const t = window.PortalI18n.t;
    const blocks = lineage?.function_blocks?.filter(block => block.duty?.holder_id === id);
    const titles = blocks?.map(block => block.title).filter(Boolean).join("、");
    const manual = node?.description?.trim();
    const text = modal.querySelector("#nodeDescriptionText");
    text.textContent = manual || summary || titles || t("尚未填写说明");
    const source = modal.querySelector("#nodeDescriptionSource");
    source.textContent = manual ? "" : summary ? t("来自 resident.md") : titles ? t("来自职责") : "";
    source.hidden = !source.textContent;
    text.classList.toggle("residentAutoDescription", !!source.textContent);
    const area = modal.querySelector("#nodeOverview");
    const family = isFamilyFacade(id, lineage, projection);
    modal.querySelector(".residentMenuDanger").hidden = family || !node;
    const badge = area.querySelector(".residentOverviewState");
    const activity = area.querySelector(".residentOverviewActivity");
    const body = area.querySelector(".residentOverviewBody");
    const facts = area.querySelector(".residentOverviewFacts");
    const counts = area.querySelector(".residentOverviewCounts");
    facts.replaceChildren();
    counts.replaceChildren();
    badge.replaceChildren();
    activity.hidden = family || !node?.last_activity_at;
    area.hidden = family;
    if (family) return;

    const state = node?.work_state || node?.status;
    const labels = {running: "工作中", idle: "空闲", queued: "排队中", blocked: "受阻", completed: "已完成", stopping: "正在停止", finalization_failed: "收尾失败"};
    if (state && state !== "unknown") {
      badge.innerHTML = window.PortalUIPrimitives.statusHtml(state, {
        label: t(labels[state] || state), title: t("工作状态"),
        tone: state === "finalization_failed" ? "danger" : undefined,
      });
    }
    if (!activity.hidden) {
      const time = activity.querySelector("time");
      time.title = node.last_activity_at;
      time.textContent = window.PortalUI.formatDateTime(node.last_activity_at, {style: "calendar-minute"});
    }

    function field(list, label, value, className = "") {
      if (value == null || value === "") return;
      const group = document.createElement("div");
      const term = document.createElement("dt"), detail = document.createElement("dd");
      if (className) group.className = className;
      term.textContent = t(label);
      detail.textContent = value;
      group.append(term, detail);
      list.append(group);
    }
    if (state === "finalization_failed") field(facts, "错误", node.error, "residentOverviewError");
    field(facts, "Backend", node?.backend || projection?.backend_capabilities?.backend);
    field(facts, "账号", projection?.execution_account?.backend_route_id || projection?.execution_account?.account_id);
    field(facts, "所属 Lineage", lineage?.title || projection?.lineage?.title);
    field(facts, "自有 Workspace", node?.workspace_path || node?.owned_workspace?.path, "residentOverviewPath");

    if (blocks) field(counts, "职责", titles ? blocks.length + " · " + titles : blocks.length, titles ? "residentOverviewDuties" : "");
    const edges = lineage?.edge_counts || (Array.isArray(lineage?.edges) && {
      incoming: lineage.edges.filter(edge => edge.target === id).length,
      outgoing: lineage.edges.filter(edge => edge.source === id).length,
    });
    if (edges) {
      field(counts, "上游连线", edges.incoming);
      field(counts, "下游连线", edges.outgoing);
    }
    body.hidden = !facts.childElementCount && !counts.childElementCount;
    area.hidden = body.hidden && !badge.childElementCount && activity.hidden;
  }

  function fillIdentity(modal, residentId, resident, lineage) {
    const byId = id => modal.querySelector("#" + id);
    byId("nodeMenuName").textContent = resident?.title || residentId;
    byId("nodeMenuPortrait").textContent = (resident?.title || "R").slice(0, 1);
    byId("nodeResidentIdentityReadout").textContent = residentId;
    byId("nodeLineageIdentityReadout").textContent = [lineage?.title, lineage?.lineage_id || resident?.lineage_id].filter(Boolean).join(" · ");
    byId("nodeSettingsIntakeState").textContent = resident?.intake_state?.toUpperCase() || "—";
    fillOverview(modal, residentId, resident, lineage, window.PortalResidentProjection?.peek?.(residentId));
    const avatar = byId("nodeMenuAvatar");
    if (!avatar.childElementCount) {
      avatar.classList.add("menuRow", "avatarEditorRow");
      avatar.innerHTML = window.PortalI18n.html`<div class="menuRowCopy"><strong>头像</strong></div>
        <button class="portalButton is-compact" type="button" disabled>编辑头像</button>`;
    }
  }
  function fillFamily(root) {
      root.innerHTML = window.PortalI18n.html`<p class="paneNote">在这里查看和调整 Family 内部成员的工作状态、Backend、账号与接单设置。</p>
        <fieldset class="residentMenuExpansion" data-family-expansion>
          <legend>成员自动扩展</legend>
          <p class="paneNote" data-inherited>未选择模式，沿用原有规则。</p>
          <label><input type="radio" name="family-expansion" value="off"><strong>关闭</strong><span>仅允许手动创建。</span></label>
          <label><input type="radio" name="family-expansion" value="suggest"><strong>建议模式</strong><span>Steward 主动提出创建建议，用户确认后执行。</span></label>
          <label><input type="radio" name="family-expansion" value="auto"><strong>自动模式</strong><span>Steward 判断有长期需求后自动创建并通知用户。</span></label>
          <div data-proposal hidden>
            <strong></strong><p></p><small></small>
            <div class="residentMenuMemberActions">
              <button class="portalButton is-compact" type="button" data-decision="decline">拒绝建议</button>
              <button class="portalButton is-primary is-compact" type="button" data-decision="accept">确认创建</button>
            </div>
          </div>
          <p class="residentMenuMemberError" role="alert" hidden></p>
        </fieldset>
        <div class="residentMenuMembersHeader"><strong>成员</strong><button class="portalButton is-compact" type="button" data-family-add aria-expanded="false" aria-controls="familyMemberPicker">＋ 添加成员</button></div>
        <div id="familyMemberPicker" class="residentMenuMemberPicker" hidden></div>
        <div data-family-members></div>
        <div class="residentMenuFamilyActions">
          <section><div><strong>Unfamilize · 保留成员</strong><p>解除组合，保留成员、子 Family 和业务工作流；移除门面、Router、Steward 与自动生成的协作结构。</p></div><button class="portalButton" type="button" data-family-action="unfamilize">Unfamilize</button></section>
          <section><div><strong>删除整个 Family</strong><p>停止并删除门面及内部所有成员、子 Family 和工作流，移除 Session；所属目录及其嵌套对象按资源归属永久删除，共享目录中的其他文件保留；绑定同步解除。对话和运行轨迹保留。</p></div><button class="portalButton is-danger" type="button" data-family-action="delete">删除整个 Family</button></section>
        </div>`;
  }
  function isFamilyFacade(residentId, lineage, projection) {
    if (Array.isArray(lineage?.function_blocks)) {
      return lineage.function_blocks.some(block => block.family?.facade === residentId);
    }
    // The session projection supplies a roster even for an empty Family,
    // and an empty object for an ordinary Resident.
    return (!projection?.resident_id || projection.resident_id === residentId)
      && Array.isArray(projection?.family_facade?.nodes);
  }
  return {create, fillIdentity, fillOverview, fillFamily, isFamilyFacade};
})();
