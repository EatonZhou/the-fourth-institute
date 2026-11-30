// Generated from the matching .mjs by build_portal_classic_scripts.py.
window.PortalResidentMenuMemory ??= (() => {
  "use strict";



  // The Memory tab (decision_13725a7900f6): what enters this Resident's
  // context, by the four memory levels, each item with its source. Duty
  // prompts come from the duty records in the Lineage and open in the Duties
  // tab; trigger-time items include the task of every wire that triggers the
  // Resident; the platform's parts come from GetPromptInjectionPreview and their
  // timing is changed in the Harness tab.

  const DEPENDENCIES = Object.freeze(["$id", "esc", "focusNodeDuty", "menuState", "switchNodeSettingsTab"]);

  const LEVELS = Object.freeze([
    ["trigger", "触发时", "只在相应连线触发这个 Resident 的那一轮"],
    ["turn", "每轮", "每一轮都在，越少越好"],
    ["session", "会话开始和压缩后", "会话启动、重置和压缩之后"],
    ["on_demand", "按需读取", "平台写入 Workspace 的 duty-manuals.md，Resident 需要时自己读；职责清单里留一行指针"],
  ]);
  // Generated from the duty records; the duties themselves are listed instead.
  const DUTY_PARTS = new Set(["duty_memory", "duty_memory_turn"]);
  const PART_SOURCES = Object.freeze({
    core_rules: "平台规则", resident_md: "resident.md", runtime_identity: "平台", authorization_context: "平台",
    turn_skills: "消息要求的 Skill", business_instructions: "业务说明", family_work_guide: "Family",
    personal_assistant: "个人助手", reporting_policy: "汇报策略",
  });

  // Both live and template menus render the same levels. Loading this pure
  // renderer never constructs the live controller or requests runtime state.
  function levelsHtml(items, itemHtml, {template = false,escapeHtml} = {}) {
    const esc=escapeHtml || (value=>window.PortalUIPrimitives.escapeHtml(String(value ?? '')));
    const t=value=>window.PortalI18n.t(value);
    return LEVELS.map(([level,label,note])=>`<section class="residentMenuMemoryLevel" data-memory-level="${esc(level)}">
      <h3>${esc(t(label))} <span class="residentMenuDutyCategory">${items[level]?.length || 0}</span></h3>
      <p class="paneNote">${esc(t(template && level==='on_demand' ? '施加后由所属职责提供按需读取内容' : note))}</p>
      ${items[level]?.length ? `<ol class="residentMenuDuties">${items[level].map(itemHtml).join('')}</ol>` : `<p class="residentMenuJournalMeta">${esc(t('没有内容。'))}</p>`}</section>`).join('');
  }

  function createMemory(dependencies) {
    const missing = DEPENDENCIES.filter(name => dependencies?.[name] === undefined);
    if (missing.length) throw new Error(`PortalResidentMenuMemory is missing: ${missing.join(", ")}`);
    const { $id, esc, focusNodeDuty, menuState, switchNodeSettingsTab } = dependencies;
    const t = text => window.PortalI18n.t(text);

    function resolveMemoryFilePath(value, context = "") {
      const raw = String(value || "").trim();
      if (raw.startsWith("/")) return raw;
      const match = raw.match(/^([a-z][a-z0-9-]*):(.*)$/i);
      const codeRoot = String(context).match(/代码目录（\$\{code_root\}）:\s*(\/[^；\n]+)/)?.[1]?.trim() || "";
      const root = match
        ? String(window.__PORTAL_SITE__?.paths?.[match[1]] || "").replace(/\/+$/, "")
        : raw.startsWith("core_skills/") ? codeRoot : "";
      const relative = match ? match[2].replace(/^\/+/, "")
        : raw.startsWith("core_skills/") ? raw : "";
      return root && relative && !relative.split("/").some(part => part === "." || part === "..")
        ? `${root}/${relative}` : "";
    }

    // A wire's task: literal text, joined pieces, or a value read from the event.
    function promptText(spec) {
      if (spec == null) return "";
      if (typeof spec === "string") return spec;
      if (typeof spec.value === "string") return spec.value;
      if (Array.isArray(spec.concat)) return spec.concat.map(promptText).filter(Boolean).join(spec.separator ?? "\n\n");
      if (spec.from) return t("（触发事件带来的内容）");
      return "";
    }

    function memoryItems(lineage, preview, residentId) {
      const items = Object.fromEntries(LEVELS.map(([level]) => [level, []]));
      const titles = new Map([
        ...(lineage.nodes || []).map(node => [node.id, node.title || node.id]),
        ...(lineage.program?.components || []).map(item => [item.id, item.title || item.id]),
      ]);
      const held = (lineage.function_blocks || [])
        .filter(block => block.duty?.holder_id === residentId)
        .sort((a, b) => a.duty.position - b.duty.position);
      const residentTitle = titles.get(residentId) || residentId;
      const projectTitle = lineage.project?.title || lineage.project_name || "";
      const memoryTitle = [residentTitle, "Memory", projectTitle].filter(Boolean).join(" · ");
      const dutyOfWire = new Map();
      for (const block of held) {
        for (const element of block.elements || []) if (element.kind === "wire") dutyOfWire.set(element.id, block);
        const memory = block.duty.memory;
        if (!memory) continue;
        items[memory.level]?.push({
          title: block.duty.description || block.title, source: t("职责"), content: memory.prompt,
          previewRequest: {
            key: `memory-duty:${lineage.lineage_id}:${block.id}`,
            path: `${lineage.lineage_id}/duties/${block.id}/memory.md`,
            title: `${memoryTitle} · ${block.title || block.id}`, sourceType: "lineage-duty-memory",
            load: async () => ({source:"lineage-duty-memory",path:`${lineage.lineage_id}/duties/${block.id}/memory.md`,
              title:`${memoryTitle} · ${block.title || block.id}`,kind:"markdown",content:String(memory.prompt || ""),
              lineage_id:lineage.lineage_id,function_block_id:block.id,revision:lineage.revision,editable:true}),
          },
        });
      }
      for (const wire of lineage.program?.wires || []) {
        if (wire.target !== residentId || wire.kind === "watch") continue;
        const duty = dutyOfWire.get(wire.id);
        const promptSpec = wire.config?.invoke_profiles?.agent?.arguments?.prompt ?? wire.config?.prompt;
        const task = promptText(promptSpec);
        const editablePrompt = typeof promptSpec === "string" || (promptSpec && typeof promptSpec.value === "string");
        items.trigger.push({
          title: window.PortalI18n.text`${titles.get(wire.source) || wire.source} 触发`,
          source: duty ? window.PortalI18n.text`连线 · 职责“${duty.duty.description || duty.title}”` : t("连线"),
          content: task || t("（这条连线没有写任务说明，送达时使用默认提示）"),
          dutyId: duty?.id || "",
          previewRequest: {
            key:`memory-wire:${lineage.lineage_id}:${wire.id}`,path:`${lineage.lineage_id}/wires/${wire.id}/task.md`,
            title:`${memoryTitle} · ${titles.get(wire.source) || wire.source} · 触发任务`,sourceType:editablePrompt ? "lineage-wire-task" : "memory-source",
            load: async () => {
              const {lineage: latest} = await window.PortalInstructionClient.execute("GetLineage", {
                lineage_id: lineage.lineage_id, wire_ids: [wire.id],
              });
              const current = latest.program.wires.find(item => item.id === wire.id && item.target === residentId);
              if (!current || current.kind === "watch") throw new Error(t("连线已变更或删除，请重新读取记忆"));
              const prompt = current.config?.invoke_profiles?.agent?.arguments?.prompt ?? current.config?.prompt;
              const editable = typeof prompt === "string" || (prompt && typeof prompt.value === "string");
              return {
                source: editable ? "lineage-wire-task" : "memory-source",
                path: `${lineage.lineage_id}/wires/${wire.id}/task.md`,
                title: `${memoryTitle} · ${titles.get(current.source) || current.source} · 触发任务`,
                kind: "markdown", content: promptText(prompt), lineage_id: latest.lineage_id,
                wire_id: current.id, revision: latest.revision, base_config: current.config || {},
                prompt_location: typeof prompt === "string" && current.config?.invoke_profiles?.agent?.arguments?.prompt == null
                  ? "config.prompt" : "config.invoke_profiles.agent.arguments.prompt",
                editable: Boolean(editable),
              };
            },
          },
        });
      }
      for (const part of preview?.parts || []) {
        if (part.id === "duty_memory_turn") continue;
        const level = part.timing === "every_turn" ? "turn"
          : String(part.timing || "").startsWith("session_start") ? "session" : "";
        if (!level) continue;
        const declaredPath = String(part.file_path || part.source_path || part.path ||
          (part.id === "core_rules" || part.id === "turn_skills"
            ? part.content?.match(/<portal-materialized-skill path="([^"]+)"/)?.[1] || "" : ""));
        const materializedPath = resolveMemoryFilePath(declaredPath, part.content);
        const sourceTab = part.id === "duty_memory" || part.id === "duty_memory_turn" ? "duties"
          : part.id === "family_work_guide" ? "family"
          : ["runtime_identity", "authorization_context"].includes(part.id) ? "harness" : "";
        const fileSource = Boolean(materializedPath && materializedPath.startsWith("/"));
        const residentFileSource = part.id === "resident_md";
        items[level].push({
          title: part.id === "duty_memory" ? t("职责清单（平台生成，含“会话开始”职责的提示词）") : part.label,
          source: DUTY_PARTS.has(part.id) ? t("职责记录") : t(PART_SOURCES[part.id] || "平台"),
          content: part.content, harness: !DUTY_PARTS.has(part.id), sourceTab,
          previewRequest: sourceTab ? null : residentFileSource ? {
            key:`memory-file:${residentId}:resident.md`,path:`${residentId}/resident.md`,
            title:`${part.label || "resident.md"} · resident.md`,sourceType:"resident",residentId,
            directoryId:residentId,relPath:"resident.md",
            load:async()=>window.PortalResidentService.file({residentId,directoryId:residentId,path:"resident.md"}),
          } : fileSource ? {
            key:`memory-file:${residentId}:${materializedPath}`,path:materializedPath,
            title:`${part.label || part.id} · ${materializedPath.split("/").at(-1)}`,sourceType:"workspace_link",
            load:async()=>({
              ...await window.PortalFileLinks.load(materializedPath),
              ...(part.id === "core_rules" ? {sourceNotice:t("保存写入 Dev 工作区，随下一次发布生效")} : {}),
            }),
          } : {
            key:`memory-source:${residentId}:${part.id}`,path:`memory/${residentId}/${part.id}.md`,
            title:`${part.label || part.id} · 来源`,sourceType:"memory-source",
            load:async()=>({source:"memory-source",path:`memory/${residentId}/${part.id}.md`,
              title:`${part.label || part.id} · 来源`,kind:"markdown",content:String(part.content || ""),readOnly:true}),
          },
          editableSource:fileSource || residentFileSource,
        });
      }
      return items;
    }

    function itemHtml(item) {
      const action = item.previewRequest
        ? window.PortalI18n.html`<button class="portalButton is-compact" type="button" data-memory-preview="${esc(item.previewRequest.key)}">${item.editableSource || item.previewRequest.sourceType === "lineage-duty-memory" || item.previewRequest.sourceType === "lineage-wire-task" ? "编辑" : "查看来源"}</button>`
        : item.sourceTab
          ? window.PortalI18n.html`<button class="portalButton is-compact" type="button" data-memory-source-tab="${esc(item.sourceTab)}">查看来源</button>`
        : item.dutyId
          ? window.PortalI18n.html`<button class="portalButton is-compact" type="button" data-memory-duty="${esc(item.dutyId)}">在职责页查看</button>`
          : "";
      return window.PortalI18n.html`<li class="residentMenuMemoryItem">
        <details>
          <summary><span class="residentMenuDutyText">${esc(item.title)}</span><span class="residentMenuDutyCategory">${esc(item.source)}</span></summary>
          <div class="residentMenuDutyBody"><pre class="residentMenuDutyPrompt">${esc(item.content)}</pre>${action ? window.PortalI18n.html`<div class="residentMenuDutyActions">${action}</div>` : ""}</div>
        </details>
      </li>`;
    }

    function render(items) {
      $id("nodeMemoryRows").innerHTML = window.PortalI18n.html`<p class="paneNote">按四级列出进入这个 Resident 上下文的内容和来源，越靠上的层级占用上下文越多。展开一项可看到正文。</p>`
        + levelsHtml(items,itemHtml,{escapeHtml:esc});
    }

    async function loadNodeMemory() {
      const context = menuState.nodeMenuContext;
      const lineageId = menuState.lineage?.lineage_id;
      if (!context || !lineageId) return;
      const root = $id("nodeMemoryRows");
      root.textContent = t("正在读取记忆…");
      try {
        const [lineage, preview] = await Promise.all([
          window.PortalInstructionClient.execute("GetLineage", {lineage_id: lineageId}).then(result => result.lineage),
          window.PortalInstructionClient.execute("GetPromptInjectionPreview", {resident_id: context.residentId, turn: "first"}),
        ]);
        if (menuState.nodeMenuContext !== context) return;
        const items = memoryItems(lineage, preview, context.residentId);
        menuState.memoryPreviewRequests = new Map(Object.values(items).flat()
          .filter(item => item.previewRequest).map(item => [item.previewRequest.key,item.previewRequest]));
        render(items);
      } catch (error) {
        if (menuState.nodeMenuContext === context) root.textContent = window.PortalI18n.text`记忆读取失败：${error.message || error}`;
      }
    }

    $id("nodeMemoryRows").addEventListener("click", event => {
      const preview = event.target.closest("[data-memory-preview]");
      if (preview) {
        const request = menuState.memoryPreviewRequests?.get(preview.dataset.memoryPreview);
        if (request) window.dispatchEvent(new CustomEvent("portal:open-agent-preview-document", {detail:request}));
        return;
      }
      const sourceTab = event.target.closest("[data-memory-source-tab]");
      if (sourceTab) { void switchNodeSettingsTab(sourceTab.dataset.memorySourceTab); return; }
      const duty = event.target.closest("[data-memory-duty]");
      if (duty) { void focusNodeDuty(duty.dataset.memoryDuty); return; }
      if (event.target.closest("[data-memory-harness]")) void switchNodeSettingsTab("harness");
    });

    return { loadNodeMemory };
  }

  return Object.freeze({ createMemory, levelsHtml, dependencies: DEPENDENCIES });
})();
