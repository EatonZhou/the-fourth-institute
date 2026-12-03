import { gateGeometry } from "/static/hatg_gate_geometry.js";
import program from "/static/lineage_program.mjs";
import fields from "/static/lineage_element_fields.mjs";

const t = value => window.PortalI18n.t(value);
const esc = value => window.PortalUIPrimitives.escapeHtml(String(value));

function gateSvg(node) {
  const {width, height, left, right, inputs, outputs} = gateGeometry(node);
  const stubs = (pins, start, end) => pins.map(y =>
    `<path d="M ${start} ${y} H ${end}"/><circle cx="${end}" cy="${y}" r="2.5"/>`).join("");
  return `<svg aria-hidden="true" class="hatgGateBody" viewBox="0 0 ${width} ${height}">
    <polygon points="16,${left} ${width-16},${right} ${width-16},${height-right} 16,${height-left}"/>
    ${stubs(inputs,16,4)}${stubs(outputs,width-16,width-4)}
    ${node.control_kind === "loop" ? `<text x="${width}" y="${outputs.at(-1)-4}" text-anchor="end">done</text>` : ""}</svg>`;
}

export function controlContent(node) {
  return gateSvg(node) + `<strong>${esc(node.title || program.controlPresets[node.control_kind].title)}</strong>`;
}

function stepper(name, label, value, max) {
  return `<div class="gateStepper" role="group" aria-label="${esc(label)}"><span>${esc(label)}</span>
    <button class="portalButton" type="button" data-step="-1" aria-label="${esc(t("减少")+label)}">−</button>
    <input type="number" name="${name}" min="1" max="${max}" required value="${value}" aria-label="${esc(label)}">
    <button class="portalButton" type="button" data-step="1" aria-label="${esc(t("增加")+label)}">+</button></div>`;
}

export function mountControlInspector(host, node, {apply, close, review, live=false}) {
  const kind = node.control_kind, loop = kind === "loop";
  const original = node.kind === "effect" ? "effect" : "resident";
  let mode = original;
  const settings = program.controlSettings(node);
  const pending = node.config?.script_draft;
  if (pending) settings.program_script = pending.script;
  const modeButton = (key, icon, label) => `<button type="button" class="portalButton" data-mode="${key}">
    <span data-portal-icon="${icon}"></span>${esc(label)}</button>`;
  host.innerHTML = `<section class="hatgControlSettings" data-control-id="${esc(node.id)}">
    <header><strong>${esc(node.title || program.controlPresets[kind].title)}</strong><button type="button" class="portalButton is-icon is-quiet" data-dismiss data-portal-icon="close" aria-label="${esc(t("关闭"))}"></button></header>
    <div class="gateModes" role="group" aria-label="${esc(t("执行方式"))}">${modeButton("effect","terminal","Effect · "+t("程序"))}${modeButton("resident","user","Resident · "+t("语义"))}</div>
    ${loop ? stepper("maximum",t("最大轮数"),settings.maximum,1000) :
      `<div class="gateRatio">${stepper("input_count",t("输入"),settings.input_count,16)}<span class="gateMini"></span>${stepper("output_count",t("输出"),settings.output_count,16)}</div>
      <div class="gateBranches"></div>`}
    ${loop || kind === "reducer" ? `<label class="templateField">${esc(t(loop?"次数分组":"汇合组"))}<input name="group" maxlength="80" value="${esc(settings.group || node.id)}"></label>` : ""}
    <label class="templateField">${esc(t("用途说明"))}<textarea name="description" maxlength="20000" rows="2">${esc(settings.description)}</textarea></label>
    <div data-effect-tools><select data-effect-instruction aria-label="${esc(t("插入指令"))}"></select>
      <button type="button" class="portalButton is-compact" data-effect-insert>${esc(t("插入调用行"))}</button>
      <div data-effect-instruction-schema></div></div>
    <label class="templateField"><span data-editor-label></span><textarea rows="4" name="content" data-effect-script spellcheck="false"></textarea></label>
    <div data-review ${pending ? "" : "hidden"}>${esc(t("待确认候选脚本"))}
      <button type="button" class="portalButton" data-decision="confirm">${esc(t("确认此版本"))}</button>
      <button type="button" class="portalButton" data-decision="cancel">${esc(t("取消草稿"))}</button></div>
    <details><summary>${esc(t("节点设置"))}</summary><code>${esc(node.id)}</code>
      <label class="templateField">${esc(t("节点名称"))}<input name="title" required maxlength="120" value="${esc(node.title || program.controlPresets[kind].title)}"></label>
      <label class="templateField" data-confirmer>${esc(t("确认人"))}<input name="confirm_by" maxlength="120" value="${esc(settings.confirm_by)}" placeholder="${esc(t("发起者"))}"></label></details>
    <small data-impact></small><span role="alert"></span>
    ${apply ? `<div class="gateActions"><button type="button" class="portalButton is-primary" data-save>${esc(t("保存设置"))}</button></div>` : ""}</section>`;
  const card = host.firstElementChild, q = sel => card.querySelector(sel);
  const input = name => q(`[name="${name}"]`);
  const chips = () => Array.from(card.querySelectorAll("[data-branch]"), el=>el.value.trim());
  const draftKey = () => mode === "effect" ? "program_script" : "semantic_prompt";
  const notify = message => {q('[role="alert"]').textContent = message;};
  function renderMode() {
    for (const button of card.querySelectorAll("[data-mode]")) button.setAttribute("aria-pressed", String(mode === button.dataset.mode));
    const effect = mode === "effect";
    input("content").value = settings[draftKey()];
    q("[data-editor-label]").textContent = t(effect ? "Effect 脚本" : "Resident 提示词");
    q("[data-effect-tools]").hidden = q("[data-confirmer]").hidden = !effect;
    q("[data-review]").hidden = !effect || !pending;
    q("[data-impact]").textContent = live && mode !== original ? t(effect ?
      "保存将迁移触发线到新 Effect；原 Resident 保留会话与工作区。" : "保存将创建 Resident，替换原 Effect 并迁移触发线。") : "";
  }
  function renderPins(names) {
    q(".gateBranches").innerHTML = names.map((key,i)=>`<input data-branch aria-label="${esc(t("输出"))} ${i+1}" required maxlength="64" value="${esc(key)}">`).join("");
    q(".gateMini").innerHTML = gateSvg({control_kind:kind,control_settings:{input_count:input("input_count").valueAsNumber,branches:names}});
  }
  if (!loop) renderPins(settings.branches);
  renderMode();
  fields.bindEffectFields(card,{notify});
  window.PortalUIPrimitives.mountIcons(card);
  if (!apply) card.querySelectorAll("button:not([data-dismiss]),textarea,input,select").forEach(el=>el.disabled=true);
  card.oninput = event => {
    card.dataset.dirty = "true";
    if (!["input_count","output_count"].includes(event.target.name) || !event.target.validity.valid) return;
    const names = chips().slice(0,input("output_count").valueAsNumber);
    for (let i=1; names.length < input("output_count").valueAsNumber; i++) if (!names.includes("out_"+i)) names.push("out_"+i);
    renderPins(names);
  };
  card.onclick = async event => {
    const b = event.target.closest("button");
    if (!b) return;
    if (b.hasAttribute("data-dismiss")) { close(); return; }
    if (!apply || card.dataset.saving) return;
    if (b.dataset.mode) {
      settings[draftKey()] = input("content").value;
      mode=b.dataset.mode; card.dataset.dirty="true"; renderMode(); return;
    }
    if (b.dataset.step) {
      const n = b.parentElement.querySelector("input");
      if (b.dataset.step==="1") n.stepUp(); else n.stepDown();
      n.dispatchEvent(new Event("input",{bubbles:true})); return;
    }
    if (!b.hasAttribute("data-save") && !b.dataset.decision) return;
    try {
      card.dataset.saving="true";
      if (b.dataset.decision) {
        if (card.dataset.dirty) throw new Error(t("请先保存设置"));
        await review(b.dataset.decision,pending.hash);return;
      }
      for (const el of card.querySelectorAll("input,textarea")) if (!el.reportValidity()) return;
      settings[draftKey()] = input("content").value;
      settings.description = input("description").value.trim();
      settings.confirm_by = input("confirm_by").value.trim();
      if (input("group")) settings.group=input("group").value.trim();
      if (loop) settings.maximum=input("maximum").valueAsNumber;
      else {
        settings.branches=chips();
        settings.input_count=input("input_count").valueAsNumber;
        settings.output_count=input("output_count").valueAsNumber;
        if (settings.branches.length!==settings.output_count || new Set(settings.branches).size!==settings.output_count ||
            settings.branches.some(k=>!/^[a-z][a-z0-9_-]{0,63}$/.test(k))) throw new Error(t("请输入不同的小写出口名"));
      }
      await apply(mode,settings,input("title").value.trim());
    } catch (error) { notify(error.message); }
    finally { delete card.dataset.saving; }
  };
}
