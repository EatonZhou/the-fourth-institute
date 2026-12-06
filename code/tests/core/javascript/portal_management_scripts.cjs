// The management panel's native entry imports its part modules. Cases run it
// as one classic bundle that exposes window.PortalManagementPanel.
const {staticPath} = require('../../support/frontend_fixture_paths.cjs');
const {nativeScript} = require('../../support/native_fixture_modules.cjs');

const PORTAL_MANAGEMENT_ENTRY = 'portal_management.mjs';

function portalManagementScript() {
  return nativeScript(staticPath(PORTAL_MANAGEMENT_ENTRY), 'PortalManagementPanel');
}

module.exports = { PORTAL_MANAGEMENT_ENTRY, portalManagementScript };
