// This entry runs while the page shell's editor and panel modules load.
// It never selects a Resident, renders messages or advances read state.
import "./portal_state.js";
import "./portal_text.js";
import "./portal_i18n.js";
import "./portal_api.js";
import "./portal_instruction_client.js";
import "./portal_identity.js";
import "./resident_protocol.js";
import "./resident_projection.js";
import discovery from "./portal_resident_discovery_service.mjs";
import { prepareResidentConversation } from "./resident_chat_opening.mjs";

let opening;
let claimed = false;
const params = new URLSearchParams(location.search);
const id = params.get("resident")?.trim();

function discard() {
  claimed = true;
  opening?.reader.destroy();
  opening = null;
  window.removeEventListener("pagehide", discard);
  window.removeEventListener(window.PortalIdentity.eventName, discard);
}

if (/^resident_[0-9a-f]{12}$/.test(id)) {
  // The workbench handles identity failures and retries. Never read before
  // the authoritative identity has replaced any session-storage hint.
  window.addEventListener("pagehide", discard);
  window.PortalIdentity.load().then(() => {
    if (claimed) return;
    const navigation = params.get("lineage")?.trim() ? null
      : discovery.createClient().resolveNavigationTarget(id).then(target => ({ target }), error => ({ error }));
    opening = { navigation, reader: prepareResidentConversation(id) };
    window.addEventListener(window.PortalIdentity.eventName, discard);
  }, discard);
}

export function takeOpening(residentId) {
  const result = residentId === id ? opening : null;
  if (result) opening = null;
  discard();
  return result;
}
