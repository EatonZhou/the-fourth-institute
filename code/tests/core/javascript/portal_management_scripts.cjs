// Derive the isolated classic fixture from the management module's imports.
const fs = require('node:fs');
const path = require('node:path');
const root = path.resolve(__dirname, '../../../management_portal/static');
const entry = fs.readFileSync(path.join(root, 'portal_management.mjs'), 'utf8');
const parts = [...entry.matchAll(/^import [A-Za-z_$][\w$]* from "\.\/(portal_management_[a-z_]+)\.mjs";$/gm)]
  .map(match => match[1] + '.js');

const PORTAL_MANAGEMENT_SCRIPTS = Object.freeze(['portal_detail_surface.mjs', ...parts, 'portal_management.mjs']);
module.exports = { PORTAL_MANAGEMENT_SCRIPTS };
