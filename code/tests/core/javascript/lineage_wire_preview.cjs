const assert = require('node:assert/strict');
const {test} = require('node:test');
const fs = require('node:fs');
const vm = require('node:vm');

test('wire task previews read one current wire and retain its edit precondition', async () => {
  const lineageId = 'lineage_000000000001';
  const residentId = 'resident_000000000001';
  const wireId = 'wire_000000000001';
  const wire = {id: wireId, source: 'event_source_000000000001', target: residentId, kind: 'route',
                config: {prompt: 'Old prompt'}};
  const row = {addEventListener() {}};
  const menuState = {lineage: {lineage_id: lineageId}, nodeMenuContext: {residentId}};
  const seen = [];
  let current = {...wire, config: {invoke_profiles: {agent: {arguments: {prompt: 'New prompt'}}}}};
  const tag = (parts, ...values) => parts.reduce((out, part, i) => out + part + (values[i] ?? ''), '');
  const window = {PortalI18n: {t: String, text: tag, html: tag}, PortalInstructionClient: {
    async execute(name, args) {
      seen.push([name, JSON.parse(JSON.stringify(args))]);
      if (name === 'GetPromptInjectionPreview') return {parts: []};
      if (args.wire_ids) return {lineage: {lineage_id: lineageId, revision: 18,
                                         program: {wires: current ? [current] : []}}};
      return {lineage: {lineage_id: lineageId, revision: 17, program: {wires: [wire]}}};
    },
  }};
  const path = require('node:path').resolve(__dirname, '../../../management_portal/static/portal_resident_menu_memory.js');
  vm.runInNewContext(fs.readFileSync(path, 'utf8'), {window});
  const memory = window.PortalResidentMenuMemory.createMemory({
    $id: () => row, esc: String, focusNodeDuty() {}, menuState, switchNodeSettingsTab() {},
  });
  await memory.loadNodeMemory();
  assert.equal(seen.length, 2, 'no extra read until the user opens the preview');
  const preview = menuState.memoryPreviewRequests.get(`memory-wire:${lineageId}:${wireId}`);
  const document = await preview.load();
  assert.deepEqual(seen.at(-1), ['GetLineage', {lineage_id: lineageId, wire_ids: [wireId]}]);
  assert.equal(document.content, 'New prompt');
  assert.equal(document.revision, 18);
  assert.equal(document.prompt_location, 'config.invoke_profiles.agent.arguments.prompt');
  assert.equal(document.base_config, current.config);

  current = null;
  await assert.rejects(preview.load(), /变更或删除/);
});
