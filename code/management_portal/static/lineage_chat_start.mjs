// Start the authorized reads without waiting for the Chat renderer. The
// workbench consumes them even when the independent first paint is skipped.
import "./portal_state.js";
import "./portal_text.js";
import "./portal_i18n.js";
import "./portal_api.js";
import "./portal_instruction_client.js";
import "./portal_identity.js";
import "./portal_events.js";
import "./resident_protocol.js";
import "./resident_projection.js";
import discovery from "./portal_resident_discovery_service.mjs";
import { prepareResidentConversation } from "./resident_chat_opening.mjs";

let opening;
let claimed = false;
const params = new URLSearchParams(location.search);
const id = params.get("resident")?.trim();
const lineageId = params.get("lineage")?.trim();
const chatOnly = [...params.keys()].every(key => ["resident", "lineage", "open_chat"].includes(key))
  && (!lineageId || /^lineage_[0-9a-f]{12}$/.test(lineageId));
const initialSearch = location.search;
let pending;
let panel;
let hostStarted = false;

function releasePanel() {
  if (!panel) return;
  const root = panel.root;
  panel.destroy();
  root.remove();
  panel = null;
}

export function discardOpening() {
  claimed = true;
  pending = null;
  releasePanel();
  opening?.reader.destroy();
  opening = null;
  window.removeEventListener("pagehide", discardOpening);
  window.removeEventListener("popstate", discardOpening);
  window.removeEventListener(window.PortalIdentity.eventName, discardOpening);
}

if (/^resident_[0-9a-f]{12}$/.test(id)) {
  // The workbench handles identity failures and retries. Never read before
  // the authoritative identity has replaced any session-storage hint.
  window.addEventListener("pagehide", discardOpening);
  window.addEventListener("popstate", discardOpening);
  pending = window.PortalIdentity.load().then(identity => {
    if (claimed) return;
    const navigation = lineageId ? null
      : discovery.createClient().resolveNavigationTarget(id).then(target => ({ target }), error => ({ error }));
    opening = { navigation, reader: prepareResidentConversation(id) };
    window.addEventListener(window.PortalIdentity.eventName, discardOpening);
    return { ...opening, username: identity.username };
  }, discardOpening);
}

async function showConversation(chat) {
  const prepared = await pending;
  if (!prepared?.username || claimed || hostStarted) return;
  const [navigation, ready] = await Promise.all([prepared.navigation, prepared.reader.ready]);
  const lineage = lineageId || navigation?.target?.lineage_id;
  if (!ready || !lineage || claimed || hostStarted || location.search !== initialSearch
      || window.PortalIdentity.username() !== prepared.username) return;
  const root = document.createElement("section");
  root.className = "portalWorkbenchComponentMount lineageOpeningChat";
  root.id = "lineage-chat-panel";
  root.inert = true;
  const target = { resident_id: id, lineage_id: lineage };
  try {
    panel = chat.panelPackage.create({
      root, panelId: "chat", target, autoLoad: false,
      draftOwner: () => window.PortalIdentity.username() || "anonymous",
      residentFeatures: { watchboard: true },
    });
    // Don't expose controls or advance read state while there is no host.
    document.getElementById("consoleShell").append(root);
    await panel.setResident(target);
    if (panel && !document.hidden) await new Promise(resolve =>
      requestAnimationFrame(() => requestAnimationFrame(resolve)));
  } catch (error) {
    if (!hostStarted && !claimed) {
      releasePanel();
      console.warn("Chat opening deferred to the workbench", error);
    }
  }
}

export async function paintOpeningChat(chat) {
  if (!pending || !chatOnly || document.hidden) return;
  // Give the chat a bounded head start. The read can still finish while
  // the shell loads, but can no longer mount after the host takes ownership.
  let timer;
  try {
    await Promise.race([showConversation(chat), new Promise(resolve => { timer = setTimeout(resolve, 55); })]);
  } finally {
    clearTimeout(timer);
  }
}

export function startOpeningHost() { hostStarted = true; }

export function takeOpeningPanel({ target, workbenchId, panelId }) {
  if (!panel || workbenchId !== "lineage" || panelId !== "chat"
      || (target?.resident_id && target.resident_id !== id) || location.search !== initialSearch) return null;
  const result = panel;
  panel = null;
  result.root.classList.remove("lineageOpeningChat");
  result.root.inert = false;
  return result;
}

export function takeOpening(residentId) {
  const result = residentId === id ? opening : null;
  if (result) opening = null;
  discardOpening();
  return result;
}
