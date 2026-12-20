import "./portal_state.js";
import "./portal_overlay.js";
import "./portal_text.js";
import "./portal_i18n.js";
import "./portal_ui_primitives.js";
import "./portal_theme.js";
import {newSecret, secretDigest} from "./portal_user_enrollment.js";

const t = (text) => window.PortalI18n?.t(text) || text;
const $ = (selector, root = document) => root.querySelector(selector);
const form = $("[data-join-form]"), status = $("[data-status]"), summary = $("[data-invitation-summary]");
const params = new URLSearchParams(location.hash.slice(1));
form.elements.invitation.value = params.get("invite") || "";
if (params.get("for") === "agent") form.elements.audience.value = "agent";
history.replaceState(null, "", location.pathname);
$("[data-cli-command]").textContent =
  `curl -fsSO ${location.origin}/guide/portal_user.py\n` +
  `python3 portal_user.py --url ${location.origin} \\\n  --credentials ~/.config/portal/credentials.json join`;

let invitation = null, previewSeq = 0, agentSecret = "", submitting = false;
const retryPreview = $("[data-preview-retry]");
const invalidInvite = "invitation.invalid";
const fail = (node, message) => { node.textContent = message; node.classList.add("is-error"); };
const say = (node, message) => { node.textContent = message; node.classList.remove("is-error"); };
const invitationSecret = () => {
  const raw = form.elements.invitation.value.trim();
  // Accept a pasted link as well as the bare code.
  return raw.includes("#") ? new URLSearchParams(raw.split("#")[1]).get("invite") || "" : raw;
};

function showSteps() {
  const audience = invitation ? form.elements.audience.value : "";
  $("[data-audience]").hidden = !invitation;
  for (const step of form.querySelectorAll("[data-step]")) step.hidden = step.dataset.step !== audience;
  for (const name of ["password", "confirm"]) form.elements[name].required = audience === "human";
}

async function preview() {
  clearTimeout(previewTimer);
  const seq = ++previewSeq, secret = invitationSecret();
  retryPreview.hidden = true;
  invitation = null; say(status, ""); showSteps();
  if (!secret) { summary.hidden = true; return; }
  summary.hidden = false;
  summary.className = "joinInvitation";
  summary.textContent = t("正在检查邀请…");
  try {
    const response = await fetch("/api/auth/invitations/preview", {method: "POST", credentials: "omit",
      headers: {"Content-Type": "application/json"}, body: JSON.stringify({invitation_secret: secret})});
    const result = await response.json();
    if (seq !== previewSeq) return;
    summary.hidden = false;
    if (!response.ok && result.code === invalidInvite) {
      fail(summary, t("邀请码无效、已过期或已被使用。请向邀请你的人要一个新的邀请。"));
      return;
    }
    if (!response.ok || !result.username) throw new Error("preview unavailable");
    const name = result.display_name && result.display_name !== result.username ? `${result.display_name}（${result.username}）` : result.username;
    const until = new Date(result.expires_at * 1000).toLocaleString(document.documentElement.lang || undefined, {dateStyle: "medium", timeStyle: "short"});
    summary.className = "joinInvitation is-valid";
    summary.textContent = result.first_admin
      ? window.PortalI18n.text`你将以 ${name} 成为这个 Portal 的首个管理员，设置链接有效至 ${until}。`
      : window.PortalI18n.text`你受邀以 ${name} 加入 Portal，邀请有效至 ${until}。`;
    invitation = { secret };
    $("[data-invitation-field]").hidden = true;
    showSteps();
  } catch (error) {
    if (seq !== previewSeq) return;
    fail(summary, t("暂时无法检查邀请，请稍后重试。"));
    retryPreview.hidden = false;
  }
}

function checkRules() {
  const value = form.elements.password.value;
  const classes = [/\p{Lu}/u, /\p{Ll}/u, /\p{N}/u, /[^\p{L}\p{N}]/u].filter(pattern => pattern.test(value)).length;
  $('[data-rule="classes"]').classList.toggle("is-met", classes >= 3);
  return value.length > 0 && value.length <= 256 && classes >= 3;
}

let previewTimer = 0;
form.elements.invitation.addEventListener("input", () => {
  // Invalidate the prior response immediately, including during the debounce.
  ++previewSeq;
  invitation = null;
  agentSecret = "";
  summary.hidden = retryPreview.hidden = true;
  say(status, "");
  showSteps();
  clearTimeout(previewTimer);
  previewTimer = setTimeout(preview, 250);
});
retryPreview.addEventListener("click", preview);
form.addEventListener("change", event => { if (event.target.name === "audience") { say(status, ""); showSteps(); } });
form.elements.password.addEventListener("input", checkRules);

async function accept(payload) {
  const response = await fetch("/api/auth/invitations/accept", {method: "POST", credentials: "omit",
    headers: {"Content-Type": "application/json"}, body: JSON.stringify({invitation_secret: invitation.secret, ...payload})});
  const result = await response.json();
  if (!response.ok && result.code === invalidInvite) {
    invitation = null;
    summary.hidden = true;
    $("[data-invitation-field]").hidden = false;
    form.elements.password.value = form.elements.confirm.value = agentSecret = "";
    checkRules();
    showSteps();
    form.elements.invitation.select();
    throw new Error(t("邀请码无效、已过期或已被使用。请向邀请你的人要一个新的邀请。"));
  }
  if (!response.ok) throw new Error(result.error || t("无法创建账号。"));
  return result;
}

function finish(kind, result) {
  form.hidden = true; $("[data-invitation-summary]").hidden = true; $(".joinLead").hidden = true;
  const done = $(`[data-done="${kind}"]`); done.hidden = false;
  $("[data-done-message]", done).textContent = window.PortalI18n.text`账号 ${result.username} 已创建。`;
  // Present only for the Portal's first account, which is its first administrator.
  const admin = result.administrator, note = $("[data-done-admin]", done);
  if (admin) {
    note.hidden = false;
    note.className = "joinNote";
    note.textContent = t("你是这个 Portal 的首个管理员。登录后按管理员指引完成搭建。");
    for (const link of done.querySelectorAll("[data-admin-guide]")) link.hidden = false;
  }
  return done;
}

form.addEventListener("submit", async event => {
  event.preventDefault();
  if (submitting || form.hidden) return;
  if (!invitation || invitation.secret !== invitationSecret()) return preview();
  submitting = true;
  $("[data-audience]").disabled = true;
  say(status, t("正在创建账号…"));
  const agent = form.elements.audience.value === "agent";
  const button = $(agent ? "[data-agent-submit]" : "[data-human-submit]"); button.disabled = true;
  try {
    if (agent) {
      // Keep the same secret across retries so a lost response cannot create a second, unknown token.
      agentSecret ||= newSecret("dbu_");
      const result = await accept({secret_sha256: await secretDigest(agentSecret), token_name: form.elements.token_name.value.trim() || "Agent"});
      finish("agent", result);
      $("[data-token]").value = agentSecret;
      $("[data-agent-handoff]").textContent =
        `Portal: ${location.origin}\nUser: ${result.username}\n` +
        `Token: ${t("（上面的个人访问令牌）")}\n` +
        `API: POST ${location.origin}/api/instructions/execute\n     Authorization: Bearer <token>\n` +
        `Guide: ${location.origin}/guide/agent.md`;
    } else {
      if (!checkRules()) throw new Error(t("密码不符合要求。"));
      if (form.elements.password.value !== form.elements.confirm.value) throw new Error(t("两次输入的密码不一致。"));
      const result = await accept({password: form.elements.password.value, wait_for_personal_ama: false});
      const done = finish("human", result);
      $("[data-login-link]", done).href = `/login?username=${encodeURIComponent(result.username)}`;
      form.reset();
    }
    say(status, "");
  } catch (error) { fail(status, error.message); }
  finally {
    submitting = false;
    $("[data-audience]").disabled = false;
    button.disabled = false;
  }
});

async function copy(text) {
  const node = form.hidden ? $("[data-copy-status]") : status;
  try { await navigator.clipboard.writeText(text); say(node, t("已复制。")); }
  catch { say(node, t("请选中文字后手动复制。")); }
}
$("[data-copy-command]").addEventListener("click", () => copy($("[data-cli-command]").textContent));
$("[data-copy-token]").addEventListener("click", () => copy(agentSecret));
$("[data-copy-handoff]").addEventListener("click", () => copy($("[data-agent-handoff]").textContent.replace(t("（上面的个人访问令牌）"), agentSecret)));
if (form.elements.invitation.value) preview(); else showSteps();
