const fs = require('node:fs');
const path = require('node:path');

const STATIC = path.resolve(__dirname, '../../../management_portal/static');
const ROOT_SCRIPT = 'portal_workspace_surface.mjs';

function portalWorkspaceSurfaceScripts() {
  return [ROOT_SCRIPT];
}

module.exports = { STATIC, ROOT_SCRIPT, portalWorkspaceSurfaceScripts };
