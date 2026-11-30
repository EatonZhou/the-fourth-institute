import "./portal_public_login.mjs";
import "./portal_passkeys.js";

(() => {
  // A new account arrives from /join with its username; the password is all that is left to type.
  const username = new URLSearchParams(location.search).get("username");
  if (username && !document.getElementById("usr").value) {
    document.getElementById("usr").value = username;
    document.getElementById("pwd").focus();
  }
})();
(() => {
  const button = document.querySelector("[data-passkey-login]");
  const divider = document.querySelector("[data-passkey-divider]");
  const status = document.querySelector("[data-passkey-status]");
  if (!button || !window.PortalPasskeys?.supported()) return;
  button.hidden = false;
  divider.hidden = false;
  let conditionalController = null;
  let conditionalAttempt = null;

  async function stopConditionalAttempt() {
    if (!conditionalAttempt) return;
    conditionalController?.abort();
    await conditionalAttempt.catch(() => {});
    conditionalAttempt = null;
    conditionalController = null;
  }

  button.addEventListener("click", async () => {
    button.disabled = true;
    status.hidden = false;
    status.className = "loginPasskeyStatus";
    status.textContent = window.PortalI18n.t("Waiting for your Passkey…");
    try {
      await stopConditionalAttempt();
      await window.PortalPasskeys.authenticate();
      status.textContent = window.PortalI18n.t("Signed in. Opening Portal…");
      window.location.replace("/");
    } catch (error) {
      status.className = "loginPasskeyStatus error";
      status.textContent = window.PortalPasskeys.userFacingError(error);
      button.disabled = false;
    }
  });

  (async () => {
    if (!await window.PortalPasskeys.conditionalSupported()) return;
    conditionalController = new AbortController();
    const controller = conditionalController;
    conditionalAttempt = window.PortalPasskeys.authenticate({
      mediation: "conditional",
      signal: controller.signal,
    });
    const timeout = window.setTimeout(() => controller.abort(), 4 * 60 * 1000);
    try {
      await conditionalAttempt;
      window.location.replace("/");
    } catch (_error) {
      // Conditional Passkey discovery is optional; password login remains available.
    } finally {
      window.clearTimeout(timeout);
      if (conditionalController === controller) {
        conditionalAttempt = null;
        conditionalController = null;
      }
    }
  })();
})();
