// Diagnostics must not serialize Playwright call logs: they can contain cookies.
const fs = require('fs');
const path = require('path');
const { createHash } = require('crypto');

const names = new Set(['Error', 'TypeError', 'ReferenceError', 'SyntaxError', 'RangeError', 'URIError', 'EvalError', 'AggregateError', 'TimeoutError', 'AbortError']);
const networkCodes = ['ECONNREFUSED', 'ECONNRESET', 'ETIMEDOUT', 'ENOTFOUND', 'EAI_AGAIN', 'EPIPE'];
const diagnosticCodes = new Set(['tau.action_nested', 'tau.action_invalid_arguments',
  'tau.action_preflight_unconfirmed', 'tau.action_ready_unconfirmed', 'tau.observation_ended',
  'tau.resident_role_account_mismatch']);
const portalRoot = path.resolve(__dirname, '../..');
const sources = new Set();
function indexSources(dir, prefix = '/static/') {
  for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
    if (entry.isDirectory()) indexSources(path.join(dir, entry.name), `${prefix}${entry.name}/`);
    else if (entry.isFile() && entry.name.endsWith('.js')) sources.add(prefix + entry.name);
  }
}
indexSources(path.join(portalRoot, 'static'));
const featuresRoot = path.join(portalRoot, 'features');
for (const entry of fs.readdirSync(featuresRoot, { withFileTypes: true })) {
  if (!entry.isDirectory()) continue;
  const owner = path.join(featuresRoot, entry.name);
  const assets = path.join(owner, 'static');
  if (fs.existsSync(path.join(owner, 'feature.py')) && fs.existsSync(assets)) indexSources(assets);
}

function safeError(error) {
  const message = typeof error?.message === 'string' ? error.message : '';
  const stack = typeof error?.stack === 'string' ? error.stack : '';
  const frames = [];
  // Only V8 location frames, never the message, function names or call log.
  for (const line of stack.split('\n').slice(1, 33)) {
    if (!/^\s*at\s/.test(line)) continue;
    const anonymous = line.match(/<anonymous>:(\d+):(\d+)\)?$/);
    if (anonymous) {
      frames.push({ source: '[anonymous]', source_hash: null, line: Number(anonymous[1]), column: Number(anonymous[2]) });
      continue;
    }
    // Node helpers have local V8 frames. Preserve their locations without
    // exposing workspace paths, account names, or arbitrary helper filenames.
    const local = line.match(/(?:\(|^\s*at\s+)((?:file:\/\/\/|\/|[A-Za-z]:[\\/])[^\r\n]*):(\d+):(\d+)\)?$/);
    if (local) {
      try {
        const filename = local[1].startsWith('file:///')
          ? decodeURIComponent(new URL(local[1]).pathname) : local[1];
        frames.push({ source: '[source]', source_hash: createHash('sha256').update(filename).digest('hex'),
          line: Number(local[2]), column: Number(local[3]) });
      } catch { /* Malformed file location, not a verified source. */ }
      continue;
    }
    const match = line.match(/(https?:\/\/[^\s)]+):(\d+):(\d+)\)?$/);
    if (!match) continue;
    try {
      const pathname = new URL(match[1]).pathname;
      frames.push({ source: sources.has(pathname) ? pathname : '[source]',
        source_hash: createHash('sha256').update(pathname).digest('hex'),
        line: Number(match[2]), column: Number(match[3]) });
    } catch { /* No verifiable URL location. */ }
  }
  return { name: names.has(error?.name) ? error.name : 'Error',
    ...(diagnosticCodes.has(error?.code) ? { code: error.code } : {}),
    network_code: networkCodes.find(code => new RegExp(`\\b${code}\\b`).test(message)) || null,
    stack_frames: frames, details_omitted: true };
}

async function safeTransport(operation, invoke) {
  try { return await invoke(); }
  catch (error) {
    const diagnostic = safeError(error);
    // A new Error deliberately has no original cause or library-owned fields.
    throw Object.assign(new Error(`TAU ${operation} transport failed: ${diagnostic.network_code || diagnostic.name}`),
      { code: 'tau.transport_failed', diagnostic });
  }
}

// For errors returned by the instruction helper, not arbitrary page errors.
function safeInstructionError(error) {
  return { ...safeError(error),
    ...(error?.code === 'tau.transport_failed' && error.diagnostic
      ? { transport_error_name: safeError(error.diagnostic).name } : {}),
    code: /^[a-z][a-z0-9_]*(?:\.[a-z][a-z0-9_]*)+$/.test(error?.code || '') ? error.code : null,
    http_status: Number.isInteger(error?.status) && error.status >= 100 && error.status <= 599 ? error.status : null };
}

module.exports = { safeError, safeInstructionError, safeTransport, errorSourcePaths: [...sources] };
