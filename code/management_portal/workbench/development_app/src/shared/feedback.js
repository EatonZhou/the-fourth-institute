// Confirmation can close without a delivery. Keep all other SDK failures
// distinguishable from that outcome, including failures with unknown delivery.
export async function confirmFeedback(sdk, payload) {
  try {
    const receipt = await sdk.feedback(payload);
    return receipt?.cancelled !== true;
  } catch (error) {
    if (error?.code === 'projection.cancelled') return false;
    throw error;
  }
}
