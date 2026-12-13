// Shared by the standalone panel and the Lineage page's early read.
export const RESIDENT_OPENING_MESSAGES = 16;

export function prepareResidentConversation(residentId) {
  const reader = window.PortalResidentProtocol.acquire(residentId, () => {}, { load: false });
  // The selected panel owns presentation and error handling. Keep only the
  // protocol subscription alive until it takes over.
  const ready = Promise.all([
    reader.load({ historyLimit: RESIDENT_OPENING_MESSAGES }),
    window.PortalResidentProjection.load(residentId),
  ]).then(([snapshot, projection]) => {
    const target = projection?.chat_workspace?.target;
    return !snapshot?.cache_restored && snapshot?.resident?.resident_id === residentId
      && target?.kind === "resident" && target.id === residentId;
  }, () => false);
  return { ...reader, ready };
}
