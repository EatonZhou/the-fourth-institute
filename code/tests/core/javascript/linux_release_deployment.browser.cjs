/* Real browser acceptance for fixtures/linux_release_deployment.py.
 * No saved browser profile, production session, model call or mocked HTTP.
 * Bootstrap secrets stay in a mode-0600 file under the disposable fixture.
 */
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const crypto = require('node:crypto');

// The authenticated catalogue can start empty while the new instance indexes
// its seed. Keep checking the same authoritative route; HTTP failures still
// surface immediately and an empty index past the deadline still fails.
async function waitForSeedDesigns(getJson, { timeoutMs = 60000, pause = ms => new Promise(resolve => setTimeout(resolve, ms)) } = {}) {
  const start = Date.now();
  let attempts = 0;
  do {
    const catalog = await getJson('/api/resource-index/query?limit=20&resource_type=decision');
    attempts += 1;
    const items = catalog.resources;
    assert(Array.isArray(items), 'Design catalogue must return the resources array');
    if (items.length > 0) return { items, attempts, elapsedMs: Date.now() - start };
    const remaining = timeoutMs - (Date.now() - start);
    if (remaining <= 0) break;
    await pause(Math.min(1000, remaining));
  } while (Date.now() - start <= timeoutMs);
  assert.fail(`Example seed must contain readable Design resources after ${attempts} catalogue reads`);
}

async function exerciseDeviceCatalog(context, origin, getJson, username) {
  const titleFragment = crypto.randomBytes(8).toString('hex');
  const name = `TAU device ${titleFragment}`;
  async function call(instruction, args) {
    const response = await context.request.post(origin + '/api/instructions/execute', {data: {
      schema: 'tfi.hatg-instruction.v2', instruction, arguments: args,
      idempotency_key: crypto.createHash("sha256").update(JSON.stringify([name, instruction, args])).digest("hex"),
    }});
    return response.json();
  }
  async function instruction(instruction, args) {
    const reply = await call(instruction, args);
    assert.equal(reply.status, 'committed', `${instruction}: ${reply.error?.code || "missing receipt"} ${reply.error?.message || ""}`);
    return reply.result;
  }
  // Only the runner's newly installed loopback instance reaches this mode.
  // Give its disposable administrator the actual Device scope before testing
  // normal authorization. Changing the Portal account category alone doesn't grant it.
  await instruction('SetPermissionSystemEnabled', {enabled: false});
  try {
    const grant = {p: username, a: '@admin', r: '@shared'};
    const deadline = Date.now() + 20000;
    let ready = false;
    do {
      const decision = await call('CheckInstructionPermission', {
        principal_id: username, instruction: 'CreatePermissionEntry', arguments: grant,
      });
      ready = decision.status === 'committed' && decision.result?.allowed === true;
      if (!ready) await new Promise(resolve => setTimeout(resolve, 300));
    } while (!ready && Date.now() < deadline);
    assert.ok(ready, 'disposable permission management owner must recognize fixture initialization mode');
    await instruction('CreatePermissionEntry', grant);
  } finally {
    const enabled = await instruction('SetPermissionSystemEnabled', {enabled: true});
    assert.equal(enabled.settings.permission_system_enabled, true);
  }
  const catalog = '/api/resource-index/query?' + new URLSearchParams({q: titleFragment, facet: 'device', limit: '20'});
  const registered = await instruction('RegisterResource', {resource_type: 'device', fields: {name}});
  const address = registered.resource_id;
  assert.match(address, /^device_[0-9a-f]+$/);
  const route = '/api/resources/resolve?address=' + encodeURIComponent(address);
  try {
    const resolved = await getJson(route);
    assert.equal(resolved.id || resolved.resource_id, address);
    const index = await getJson(catalog);
    assert(index.resources.some(item => (item.id || item.resource_id) === address), 'new Device must be visible immediately');
  } finally {
    await instruction('UnregisterResource', {resource_id: address});
  }
  const resolved = await context.request.get(origin + route);
  const remaining = resolved.ok() ? await resolved.json() : null;
  assert(resolved.status() === 404 || remaining?.exists === false, 'unregistered Device must not resolve');
  return {device: address, titleFragment, registered: true, searchable: true, resolved: true, unregistered: true};
}

async function main() {
  const {chromium} = require(process.argv[5] || process.env.PLAYWRIGHT_MODULE || '../../../management_portal/features/test_framework/tau_runtime/node_modules/playwright');
  const base = path.resolve(process.argv[2] || '');
  const phase = process.argv[3];
  assert(['bootstrap', 'exercise', 'restart'].includes(phase), 'Expected bootstrap, exercise or restart');
  const state = JSON.parse(fs.readFileSync(path.join(base, 'fixture.json')));
  assert.equal(state.base, base);
  assert.equal(state.root, path.join(base, 'instance'));
  assert.match(state.name, /^tau-linux-[0-9a-f]{10}$/);
  const instance = JSON.parse(fs.readFileSync(path.join(state.root, 'instance.json')));
  assert.equal(instance.name, state.name);
  const origin = `http://127.0.0.1:${instance.network.entry_port}`;
  const label = process.argv[4] || `browser-${phase}`;
  assert.match(label, /^[a-z0-9-]+$/);
  const evidence = path.join(base, 'evidence', label);
  fs.mkdirSync(evidence, {recursive: false});
  const credentials = path.join(base, 'browser-credentials.json');
  let account;
  if (phase === 'bootstrap') {
    account = {username: 'linux_tau_admin', password: `Tau!A9-${crypto.randomBytes(24).toString('hex')}`};
    fs.writeFileSync(credentials, JSON.stringify(account), {mode: 0o600, flag: 'wx'});
  } else {
    account = JSON.parse(fs.readFileSync(credentials));
  }
  const result = {phase, origin, release_commit: state.release_commit, checks: [], page_errors: []};
  const redact = value => String(value).split(account.password).join('[redacted-password]')
    .replace(/#invite=\S+/g, '#invite=[redacted]');
  const browser = await chromium.launch({headless: true});
  const context = await browser.newContext({viewport: {width: 1440, height: 1000}});
  const page = await context.newPage();
  page.on('pageerror', error => result.page_errors.push(redact(error.message)));
  async function getJson(route) {
    const response = await context.request.get(origin + route);
    assert.equal(response.status(), 200, route);
    result.checks.push({route, status: response.status()});
    return response.json();
  }
  try {
    if (phase === 'bootstrap') {
      const invitation = fs.readFileSync(path.join(state.root, 'secrets', 'first-admin-link.txt'), 'utf8');
      const link = invitation.match(/https?:\/\/\S+\/join#invite=\S+/)?.[0];
      assert(link && new URL(link).origin === origin, 'Invitation must belong to this fixture');
      await page.goto(link);
      await page.locator('input[name="password"]').waitFor({state: 'visible'});
      await page.locator('input[name="password"]').fill(account.password);
      await page.locator('input[name="confirm"]').fill(account.password);
      const accepted = page.waitForResponse(r => r.url().endsWith('/api/auth/invitations/accept'));
      await page.locator('[data-human-submit]').click();
      const response = await accepted;
      assert.equal(response.status(), 201);
      const joined = await response.json();
      assert.equal(joined.username, account.username);
      assert(joined.administrator, 'First account must be the administrator');
      await page.locator('[data-done="human"]').waitFor({state: 'visible'});
      result.checks.push({first_administrator: true, username: account.username});
      await page.screenshot({path: path.join(evidence, 'registered.png')});
    }
    async function login(target) {
      await target.goto(origin + '/login');
      await target.locator('#usr').fill(account.username);
      await target.locator('#pwd').fill(account.password);
      await Promise.all([
        target.waitForURL(url => url.pathname !== '/login'),
        target.locator('button[type="submit"]').click(),
      ]);
    }
    await login(page);
    const me = await getJson('/api/me');
    assert.equal(me.username, account.username);
    assert.equal(me.principal.kind, 'user');
    const scenario = process.argv[6];
    if (['session-revocation', 'message-before', 'message-baseline', 'message-after',
      'native-before', 'native-after', 'provider-inventory', 'bootstrap-only'].includes(scenario)) {
      const {exercise} = require('./linux_release_session_recovery.cjs');
      const options = {scenario, browser, context, page, origin, login, state, username: account.username,
        target: process.argv[7], messageIds: process.argv.slice(8)};
      if (phase === 'bootstrap') {
        result.checks.push(await exercise({...options, scenario: 'initialize-permissions'}));
      }
      if (scenario !== 'bootstrap-only') result.checks.push(await exercise(options));
      result.passed = true;
      return;
    }
    await page.screenshot({path: path.join(evidence, 'home.png')});
    if (process.argv.includes('--device-catalog')) {
      assert.equal(phase, 'bootstrap');
      result.checks.push(await exerciseDeviceCatalog(context, origin, getJson, account.username));
      assert.deepEqual(result.page_errors, [], 'Browser must have no uncaught errors');
      result.passed = true;
      return;
    }
    const { items, attempts, elapsedMs } = await waitForSeedDesigns(getJson);
    result.checks.push({ design_catalog_ready: true, attempts, elapsed_ms: elapsedMs });
    const address = items[0].id || items[0].resource_id;
    assert(address, 'Resource has a canonical ID');
    const resolved = await getJson('/api/resources/resolve?address=' + encodeURIComponent(address));
    assert.equal(resolved.id || resolved.resource_id, address);
    const content = await context.request.get(origin + '/api/resources/content?address=' + encodeURIComponent(address));
    assert.equal(content.status(), 200);
    const body = await content.body();
    assert(body.length > 100, 'Seed content must actually be readable');
    result.checks.push({resource: address, bytes: body.length, sha256: crypto.createHash('sha256').update(body).digest('hex')});
    const url = resolved.portal_url || `/resource/knowledge?item=${encodeURIComponent(address)}`;
    assert.equal(new URL(url, origin).origin, origin);
    assert.equal((await page.goto(new URL(url, origin).href)).status(), 200);
    await page.waitForFunction(() => document.body.innerText.trim().length > 1500
      && document.querySelectorAll('h1,h2').length >= 2);
    await page.screenshot({path: path.join(evidence, 'resource.png')});
    if (phase !== 'restart') {
      const response = await context.request.post(origin + '/api/resources/favorites', {data: {address, favorite: true}});
      assert.equal(response.status(), 200);
      fs.writeFileSync(path.join(base, 'resource-exercise.json'), JSON.stringify({address}));
    } else {
      const original = JSON.parse(fs.readFileSync(path.join(base, 'resource-exercise.json')));
      const favorites = await getJson('/api/resources/favorites');
      assert(JSON.stringify(favorites).includes(original.address), 'Favorite must survive a stop/start');
      result.checks.push({resource_state_persisted: true, address: original.address});
    }
    assert.deepEqual(result.page_errors, [], 'Browser must have no uncaught errors');
    result.passed = true;
  } catch (error) {
    // Do not include URLs, request bodies, passwords or invitation fragments.
    result.passed = false;
    result.error = {name: error.name, message: redact(error.message)};
    throw new Error(result.error.message);
  } finally {
    fs.writeFileSync(path.join(evidence, 'result.json'), JSON.stringify(result, null, 2));
    await context.close();
    await browser.close();
  }
  console.log(JSON.stringify({phase, passed: result.passed, checks: result.checks.length}));
}
module.exports = { waitForSeedDesigns };
if (require.main === module) main().catch(error => { console.error(error.name + ': ' + error.message.replace(/#invite=\S+/g, '#invite=[redacted]')); process.exitCode = 1; });
