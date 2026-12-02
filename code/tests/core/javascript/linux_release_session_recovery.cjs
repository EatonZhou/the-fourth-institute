// Opt-in assertions for the disposable Linux Release installation.
const assert = require('node:assert/strict');
const crypto = require('node:crypto');
const fs = require('node:fs');
const path = require('node:path');

const digest = value => crypto.createHash('sha256').update(value).digest('hex');

// Inspect the original native inputs already submitted by the campaign.
// The queue-only fixture below never manufactures a provider reply.
async function nativeObservation(isa, state, phase, residentId, messageIds) {
  assert.match(residentId, /^resident_[0-9a-f]{12}$/);
  assert.ok(messageIds.length >= 3 && new Set(messageIds).size === messageIds.length);
  for (const id of messageIds) assert.match(id, /^msg_[0-9a-f]{32}$/);
  const beforePath = path.join(state.base, 'native-before.json');
  const cyclePath = path.join(state.base, 'evidence/society-cycle.json');
  const after = phase === 'native-after';
  if (after) {
    const cycle = JSON.parse(fs.readFileSync(cyclePath));
    assert.equal(cycle.instance, state.name);
    assert.equal(cycle.stopped.ActiveState, 'inactive');
    assert.equal(cycle.after.ActiveState, 'active');
    assert.ok(cycle.after.InvocationID && cycle.after.InvocationID !== cycle.before.InvocationID);
  } else {
    assert.ok(!fs.existsSync(cyclePath), 'take the native baseline before stopping Society');
  }
  const snapshot = (await isa('GetConversation', {resident_id: residentId, history_limit: 1000})).result;
  assert.equal(snapshot.resident.resident_id, residentId);
  assert.ok(!snapshot.next_cursor, 'use a dedicated short conversation with complete history');
  const originals = [];
  const observations = [];
  for (const id of messageIds) {
    const args = {resident_id: residentId, message_id: id};
    const original = (await isa('GetMessage', args)).result.message;
    assert.equal(original.message_id, id);
    assert.equal(original.role, 'user');
    const text = original.content_parts.filter(p => p.type === 'text').map(p => p.text).join('');
    assert.ok(text.length);
    originals.push({message_id: id, text_sha256: digest(text),
      content_sha256: digest(JSON.stringify(original.content_parts))});
    const copies = snapshot.messages.filter(m => m.message_id === id);
    assert.ok(copies.length <= 1, 'duplicate original ' + id);
    if (copies.length) {
      assert.equal(copies[0].role, 'user');
      assert.deepEqual(copies[0].content_parts, original.content_parts);
    }
    const input = (await isa('GetInputState', args)).result.input_state;
    const replyIds = input.reply_message_ids || [];
    if (after) {
      assert.equal(input.state, 'completed', 'original has not completed: ' + id);
      assert.equal(copies.length, 1, 'missing original ' + id);
      assert.ok(replyIds.length > 0);
      for (const reply of replyIds) {
        const answers = snapshot.messages.filter(m => m.message_id === reply && m.role === 'assistant');
        assert.equal(answers.length, 1, 'missing or duplicate reply ' + reply);
        assert.ok(answers[0].content_parts.length, 'reply without content ' + reply);
      }
    }
    observations.push({message_id: id, state: input.state, count: copies.length, reply_ids: replyIds});
  }
  const hashes = new Set(originals.map(row => row.text_sha256));
  assert.ok(hashes.size > 1 && hashes.size < originals.length, 'need different texts and distinct equal-text inputs');
  if (after) {
    for (const hash of hashes) {
      const users = snapshot.messages.filter(m => m.role === 'user' &&
        digest(m.content_parts.filter(p => p.type === 'text').map(p => p.text).join('')) === hash);
      assert.equal(users.length, originals.filter(m => m.text_sha256 === hash).length);
    }
  } else {
    assert.ok(observations.some(row => ['running', 'queued'].includes(row.state)),
      'capture an original in flight before stopping Society');
  }
  const identity = {instance: state.name, resident_id: residentId, originals};
  if (after) assert.deepEqual(identity, JSON.parse(fs.readFileSync(beforePath)));
  else fs.writeFileSync(beforePath, JSON.stringify(identity), {mode: 0o600, flag: 'wx'});
  return {...identity, observations, cursor: snapshot.cursor};
}

async function sessionRevocation({browser, context, origin, login, username, address}) {
  const route = origin + '/api/resources/content?address=' + encodeURIComponent(address);
  async function content(ctx) {
    const response = await ctx.request.get(route, {maxRedirects: 0});
    assert.equal(response.status(), 200, 'authenticated content status');
    const body = await response.body();
    assert.ok(body.length > 0);
    return {bytes: body.length, sha256: digest(body)};
  }
  const second = await browser.newContext();
  try {
    const otherPage = await second.newPage();
    await login(otherPage);
    const me = await second.request.get(origin + '/api/me');
    assert.equal((await me.json()).username, username);
    const original = await content(context);
    assert.deepEqual(await content(second), original);
    const logout = await second.request.post(origin + '/logout', {headers: {Origin: origin}, maxRedirects: 0});
    assert.equal(logout.status(), 302);
    assert.equal(logout.headers().location, '/login');
    // The original browser still holds its own pre-logout session.
    const stale = await context.request.get(route, {maxRedirects: 0});
    assert.ok([401, 403].includes(stale.status()) ||
      (stale.status() === 302 && new URL(stale.headers().location, origin).pathname === '/login'),
      'the original session retained access: ' + stale.status());
    await login(otherPage);
    assert.equal((await (await second.request.get(origin + '/api/me')).json()).username, username);
    const recovered = await content(second);
    assert.deepEqual(recovered, original);
    return {address, original, logout_status: logout.status(), stale_status: stale.status(), recovered};
  } finally {
    await second.close();
  }
}

async function exercise(options) {
  const {context, origin, state, scenario} = options;
  async function isa(instruction, args, operation) {
    const key = operation ? digest(JSON.stringify([state.name, instruction, operation])) : undefined;
    const response = await context.request.post(origin + '/api/instructions/execute', {
      data: {schema: 'tfi.hatg-instruction.v2', instruction, arguments: args, idempotency_key: key},
    });
    const receipt = await response.json();
    assert.ok(response.ok() && receipt.status === 'committed',
      [instruction, response.status(), receipt.instruction_id, receipt.error?.code, receipt.status].join(' '));
    return receipt;
  }
  async function ownProject() {
    const id = 'TAU-' + state.name;
    const receipt = await isa('CreateProject', {project_id: id, project_type: 'personal'}, id);
    assert.equal(receipt.result.project.resource_id, id);
    return {id, receipt: receipt.instruction_id};
  }
  if (scenario === 'initialize-permissions') {
    // Only the browser that just registered the first admin can enter this phase.
    // Materialize the already selected installation policy for the new principal.
    const catalog = await isa('ListPermissionSchemes', {});
    const selected = catalog.result.schemes.filter(s => s.active);
    assert.equal(selected.length, 1);
    assert.equal(selected[0].builtin, true, 'fresh installation must use its built-in policy');
    const schemeId = selected[0].scheme_id;
    const applied = await isa('ActivatePermissionScheme', {scheme_id: schemeId}, schemeId);
    assert.equal(applied.result.scheme_id, schemeId);
    const system = await isa('GetPermissionSystem', {});
    assert.equal(system.result.enabled, true, 'permission checks must be enabled');
    assert.equal(system.result.scheme.scheme_id, schemeId);
    return {active_builtin_scheme: schemeId, permission_system_enabled: true,
      list_receipt: catalog.instruction_id, activation_receipt: applied.instruction_id,
      status_receipt: system.instruction_id};
  }
  if (scenario === 'native-before' || scenario === 'native-after') {
    return nativeObservation(isa, state, scenario, options.target, options.messageIds);
  }
  if (scenario === 'provider-inventory') {
    const receipt = await isa('ListProviderAccounts', {});
    return {registered_accounts_visible: receipt.result.accounts.length, receipt: receipt.instruction_id};
  }
  if (scenario === 'session-revocation') {
    if (!options.target) {
      const project = await ownProject();
      const directory = path.join(state.root, 'data/projects', project.id, 'closure-' + state.name);
      fs.mkdirSync(directory, {mode: 0o700});
      const filename = '预览.txt';
      const bytes = Buffer.from('独占资源 ' + state.name);
      fs.writeFileSync(path.join(directory, filename), bytes, {flag: 'wx'});
      const registration = await isa('RegisterWorkspace', {path: directory, owner_id: project.id,
        title: 'TAU same resource', operation_id: state.name + '-workspace'}, directory);
      const address = registration.result.workspace_id + '/file/' + filename;
      const result = await sessionRevocation({...options, address});
      assert.equal(result.original.sha256, digest(bytes));
      return {...result, project, registration: registration.instruction_id};
    }
    return sessionRevocation({...options, address: options.target});
  }
  const journal = path.join(state.base, 'message-intent.json');
  // Never resubmit an uncertain creation or delivery after a transport failure.
  if (scenario === 'message-before') {
    const intent = {instance: state.name, title: '[TAU:fixture:' + state.name + '] replay',
      messages: ['different', 'equal', 'equal'].map(text => ({
        id: 'msg_' + crypto.randomBytes(16).toString('hex'), text: state.name + ' ' + text,
      }))};
    const persist = () => fs.writeFileSync(journal, JSON.stringify(intent));
    fs.writeFileSync(journal, JSON.stringify(intent), {flag: 'wx', mode: 0o600});
    intent.project = await ownProject();
    persist();
    const lineage = await isa('CreateLineage', {project_id: intent.project.id, title: intent.title}, intent.title);
    intent.lineage_id = lineage.result.lineage_id;
    intent.create_lineage_receipt = lineage.instruction_id;
    persist();
    const resident = await isa('CreateResident', {lineage_id: intent.lineage_id, title: intent.title}, intent.title);
    intent.resident_id = resident.result.resident_id;
    intent.create_resident_receipt = resident.instruction_id;
    persist();
    const intake = await isa('SetIntakeOpen', {resident_ids: [intent.resident_id], open: false}, intent.resident_id);
    intent.intake_receipt = intake.instruction_id;
    persist();
    for (const msg of intent.messages) {
      const accepted = await isa('DeliverMessage', {resident_id: intent.resident_id,
        message: {message_id: msg.id, role: 'user', content_parts: [{type: 'text', text: msg.text}]}}, msg.id);
      assert.equal(accepted.result.message_id, msg.id);
      msg.receipt = accepted.instruction_id;
      persist();
    }
  }
  const intent = JSON.parse(fs.readFileSync(journal));
  assert.equal(intent.instance, state.name);
  const mailbox = await isa('GetMailbox', {resident_id: intent.resident_id});
  const rows = mailbox.result.pending;
  const counts = [];
  for (const msg of intent.messages) {
    const actual = await isa('GetMessage', {resident_id: intent.resident_id, message_id: msg.id});
    const input = await isa('GetInputState', {resident_id: intent.resident_id, message_id: msg.id});
    const found = rows.filter(row => row.message_id === msg.id);
    assert.equal(found.length, 1, 'pending input multiplicity for ' + msg.id);
    assert.ok(msg.receipt, 'missing original delivery receipt');
    assert.equal(input.result.input_state.state, 'queued');
    assert.equal(actual.result.message.content_parts[0].text, msg.text);
    counts.push({message_id: msg.id, text_sha256: digest(msg.text), count: found.length,
      state: input.result.input_state.state, original_receipt: msg.receipt});
  }
  const observation = {lineage_id: intent.lineage_id, resident_id: intent.resident_id, counts};
  const before = path.join(state.base, 'before-service-stop.json');
  if (scenario !== 'message-after') fs.writeFileSync(before, JSON.stringify(observation), {flag: 'wx'});
  else assert.deepEqual(observation, JSON.parse(fs.readFileSync(before)));
  return observation;
}
module.exports = {exercise};
