import program from "/static/lineage_program.mjs";
import PortalDetailSurface from "/static/portal_detail_surface.mjs";

const t = value => window.PortalI18n.t(value);
const esc = value => window.PortalUIPrimitives.escapeHtml(String(value));

export function controlContent(node) {
  const preset = program.controlPresets[node.control_kind];
  return `<span class="hatgDecisionIcon" data-portal-icon="${esc(preset.icon)}"></span>
    <strong>${esc(node.title || preset.title)}</strong><small>${esc(t(node.kind === "effect" ? "程序" : "语义"))}</small>`;
}

export function openControlSettings(node, {apply, live = false, signal} = {}) {
  const kind = node.control_kind;
  const originalMode = node.kind === "effect" ? "effect" : "resident";
  let mode = originalMode;
  const settings = program.controlSettings(node);
  const overlay = document.createElement("div");
  overlay.className = "portalDetailOverlay";
  overlay.hidden = true;
  overlay.dataset.portalOverlayLayer = "dialog";
  overlay.innerHTML = `<form class="portalDetailSurface hatgControlSettings" role="dialog" aria-modal="true">
    <header class="portalDetailHeader"><h2>${esc(program.controlPresets[kind].title)} · ${esc(t("流控设置"))}</h2>
    <button type="button" class="portalDetailClose" data-dismiss data-portal-icon="close" aria-label="${esc(t("关闭"))}"></button></header>
    <main class="portalDetailBody"><p>${esc(t(live ? "节点 ID" : "模板 key"))} <code>${esc(node.id)}</code></p>
    <label class="templateField">${esc(t("节点名称"))}<input name="title" maxlength="120" required value="${esc(node.title || program.controlPresets[kind].title)}"></label>
    <label class="templateField">${esc(t("执行方式"))}<select name="mode"><option value="resident">Resident · ${esc(t("语义"))}</option><option value="effect">Effect · ${esc(t("程序"))}</option></select></label>
    <label class="templateField"><span data-editor-label></span><textarea name="content" rows="6"></textarea></label>
    ${kind === "selector" ? `<label class="templateField">${esc(t("分支出口（逗号分隔）"))}<input name="branches" required></label>` : ""}
    ${["loop","reducer"].includes(kind) ? `<label class="templateField">${esc(t(kind === "loop" ? "次数分组" : "汇合组"))}<input name="group" maxlength="80"></label>` : ""}
    ${kind === "loop" ? `<label class="templateField">${esc(t("最大轮数"))}<input type="number" name="maximum" min="1" max="1000" required></label>` : ""}
    <p data-review></p><p data-impact></p><p role="alert"></p></main>
    <footer class="portalDetailFooter"><button type="button" class="portalButton" data-dismiss>${esc(t("关闭"))}</button>
    ${apply ? `<button type="submit" class="portalButton is-primary">${esc(t("保存设置"))}</button>` : ""}</footer></form>`;
  document.body.appendChild(overlay);
  const form = overlay.firstElementChild, fields = form.elements;
  const surface = PortalDetailSurface.mount(form);
  const dialog = window.PortalUI.createDialogController({modal:overlay, escapeClose:true, beforeClose:()=>!form.dataset.saving, onClose(){
    dialog.destroy(); surface?.destroy?.(); overlay.remove();
  }});
  const draftKey = () => mode === "effect" ? "program_script" : "semantic_prompt";
  function renderMode() {
    fields.mode.value = mode;
    fields.content.value = settings[draftKey()];
    form.querySelector("[data-editor-label]").textContent = t(mode === "effect" ? "Effect 脚本" : "Resident 提示词");
    const review = form.querySelector("[data-review]");
    review.hidden = mode !== "effect";
    review.textContent = t(node.config?.script_draft ? "待确认候选脚本" :
      node.config?.script_review_required ? "当前运行脚本已确认" : "脚本未进入确认流程");
    form.querySelector("[data-impact]").textContent = mode === originalMode ? "" :
      t(live ? (mode === "effect" ? "保存将把判断逻辑与触发线迁往新 Effect，原 Resident 保留会话与工作区。" : "保存将创建 Resident，继承判断节点坐标并迁移触发线，原 Effect 会被替换。") : "保存将转换此节点的执行方式，保留模板 key、坐标和连线。");
  }
  fields.mode.onchange = () => {settings[draftKey()] = fields.content.value; mode = fields.mode.value; renderMode();};
  if (fields.group) fields.group.value = settings.group || node.id;
  if (fields.maximum) fields.maximum.value = settings.maximum;
  if (fields.branches) fields.branches.value = settings.branches.join(", ");
  if (!apply) for (const input of form.querySelectorAll("input, select, textarea")) input.disabled = true;
  form.onsubmit = async event => {
    event.preventDefault();
    if (!apply || form.dataset.saving) return;
    form.dataset.saving = "true";
    try {
      settings[draftKey()] = fields.content.value;
      if (fields.group) settings.group = fields.group.value.trim();
      if (fields.maximum) settings.maximum = fields.maximum.valueAsNumber;
      if (fields.branches) {
        settings.branches = fields.branches.value.split(/[,，]/).map(key => key.trim());
        if (settings.branches.length < 2 || settings.branches.length > 16 || new Set(settings.branches).size !== settings.branches.length ||
            settings.branches.some(key => !/^[a-z][a-z0-9_-]{0,63}$/.test(key))) throw new Error(t("请输入 2 到 16 个不同的小写出口名"));
      }
      const title = fields.namedItem("title").value.trim();
      if (!title) throw new Error(t("请填写节点名称"));
      await apply(mode, settings, title);
      dialog.close({force:true});
    } catch (error) {form.querySelector('[role="alert"]').textContent = error.message;}
    finally {delete form.dataset.saving;}
  };
  overlay.querySelectorAll("[data-dismiss]").forEach(button => button.onclick = () => dialog.close());
  signal?.addEventListener("abort", () => dialog.close({force:true}), {once:true});
  renderMode(); dialog.open();
}
