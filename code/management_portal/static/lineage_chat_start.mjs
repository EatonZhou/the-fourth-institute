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

// Snapshot each address before a restored panel can publish its own binding.
function readNavigation(search = window.location.search) {
  const params = new URLSearchParams(search);
  const get = key => params.get(key)?.trim() || "";
  const chatroom = get("chatroom");
  const lineageId = get("lineage");
  return Object.freeze({
    residentId: get("resident"), lineageId,
    chatroomId: /^chatroom_[0-9a-f]{12}$/.test(chatroom) ? chatroom : "",
    workspaceId: get("workspace"), programItemId: get("program_item"), dutyId: get("duty"),
    functionBlockTab: get("function_block_tab"), view: get("view"),
    openChat: params.get("open_chat") === "1", messageId: get("message"),
    chatOnly: [...params.keys()].every(key => ["resident", "lineage", "open_chat"].includes(key))
      && (!lineageId || /^lineage_[0-9a-f]{12}$/.test(lineageId)),
  });
}

const search = location.search;
const initial = readNavigation(search);
export function currentNavigation() {
  return location.search === search ? initial : readNavigation();
}

// One owner until the editor takes the panel and loadAll takes the reader.
// Async continuations keep the original reference, never a later selection.
let opening = null;
if (/^resident_[0-9a-f]{12}$/.test(initial.residentId)) {
  const session = {};
  opening = session;
  window.addEventListener("pagehide", discardOpening);
  window.addEventListener("popstate", discardOpening);
  session.identity = window.PortalIdentity.load().then(({ username }) => {
    if (session !== opening || !username || location.search !== search) return;
    window.addEventListener(window.PortalIdentity.eventName, discardOpening);
    session.username = username;
    session.navigation = initial.lineageId ? null
      : discovery.createClient().resolveNavigationTarget(initial.residentId)
          .then(target => ({ target }), error => ({ error }));
    session.reader = prepareResidentConversation(initial.residentId);
  }, discardOpening);
}

function releasePanel(session) {
  const panel = session.panel;
  if (!panel) return;
  session.panel = null;
  const root = panel.root;
  try { panel.destroy(); } finally { root.remove(); }
}

export function discardOpening() {
  const session = opening;
  if (!session) return;
  opening = null;
  window.removeEventListener("pagehide", discardOpening);
  window.removeEventListener("popstate", discardOpening);
  window.removeEventListener(window.PortalIdentity.eventName, discardOpening);
  try { releasePanel(session); } finally { session.reader?.destroy(); }
}

export async function paintOpeningChat(chat) {
  const session = opening;
  if (!session || !initial.chatOnly || document.hidden) return;
  // The deadline releases the shell import. Authorized Chat may still
  // paint while the shell downloads, until loadAll takes this session.
  let timer;
  try {
    await Promise.race([mountConversation(chat, session), new Promise(resolve => {
      timer = setTimeout(resolve, 55);
    })]);
  } finally {
    clearTimeout(timer);
  }
}

async function mountConversation(chat, session) {
  try {
    await session.identity;
    if (!session.reader || opening !== session) return;
    const [navigation, ready] = await Promise.all([session.navigation, session.reader.ready]);
    const lineage = initial.lineageId || navigation?.target?.lineage_id;
    if (!ready || !lineage || session !== opening || location.search !== search
        || window.PortalIdentity.username() !== session.username) return;
    const root = document.createElement("section");
    root.className = "portalWorkbenchComponentMount lineageOpeningChat";
    root.id = "lineage-chat-panel";
    root.inert = true;
    const target = { resident_id: initial.residentId, lineage_id: lineage };
    const panel = chat.panelPackage.create({
      root, panelId: "chat", target, autoLoad: false, deferReadUntilAttached: true,
      // Teardown may run after the identity event. A final draft write
      // still belongs to the actor who opened the conversation.
      draftOwner: session.username,
      onAcknowledgement: (_, context) => {
        if (opening === session) session.sentTarget = context.target;
      },
      residentFeatures: { watchboard: true },
    });
    // The inbox and its read observer resume with the host. Composition,
    // submission and live updates belong to this same panel throughout.
    session.panel = panel;
    document.getElementById("consoleShell").append(root);
    await panel.setResident(target);
    if (session.panel !== panel) return;
    root.inert = false;
    if (!document.hidden) {
      await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
    }
  } catch (error) {
    if (opening !== session) return;
    releasePanel(session);
    console.warn("Chat opening deferred to the workbench", error);
  }
}

export function takeOpeningPanel({ target, workbenchId, panelId }) {
  if (!opening?.panel || workbenchId !== "lineage" || panelId !== "chat"
      || (target?.resident_id && target.resident_id !== initial.residentId)
      || location.search !== search || window.PortalIdentity.username() !== opening.username) return null;
  const panel = opening.panel;
  opening.panel = null;
  panel.root.classList.remove("lineageOpeningChat");
  panel.root.inert = false;
  return panel;
}

export function takeOpening(residentId) {
  const session = opening;
  const reader = residentId === initial.residentId && session?.username === window.PortalIdentity.username()
    ? session?.reader : null;
  if (reader) session.reader = null;
  discardOpening();
  return reader ? { reader, navigation: session.navigation, sentTarget: session.sentTarget } : null;
}
