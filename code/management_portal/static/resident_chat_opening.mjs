// Shared by the standalone panel and the Lineage page's early read.
export const RESIDENT_OPENING_MESSAGES = 16;

export function prepareResidentConversation(residentId) {
  const reader = window.PortalResidentProtocol.acquire(residentId, () => {}, { load: false });
  // The selected panel owns presentation and error handling. Keep only the
  // protocol subscription alive until it takes over.
  void reader.load({ historyLimit: RESIDENT_OPENING_MESSAGES }).catch(() => {});
  void window.PortalResidentProjection.load(residentId).catch(() => {});
  return reader;
}
