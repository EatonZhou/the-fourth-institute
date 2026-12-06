const {fixtureScript, nativeScript} = require('../../support/native_fixture_modules.cjs');
// Execute complete production readers in isolated VM globals. No browser,
// server mutation, real navigation, or live-tour action execution.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const { test } = require('node:test');

const STATIC = path.resolve(__dirname, '../../../management_portal/static');
const clone = value => JSON.parse(JSON.stringify(value));
const template = (parts, ...values) => parts.reduce((out, part, i) => out + part + (values[i] ?? ''), '');
const i18n = { t: value => value, definition: value => value, html: template, text: template };
// The window name a page script reads each native module's default export by.
const NATIVE_GLOBALS = { 'lineage_program.mjs': 'PortalLineageProgram' };
function load(file, globals) {
  const context = vm.createContext({ URL, console, ...globals });
  context.window = context;
  context.location ||= { pathname: '/', search: '', hash: '' };
  context.document ||= { title: '', readyState: 'loading', addEventListener() {} };
  context.addEventListener ||= () => {};
  context.__PORTAL_SITE__ = { compatibility: { format_namespaces: ['archive.'], browser_identifiers: {} } };
  vm.runInContext(fixtureScript(path.join(STATIC, 'portal_json.mjs')), context, {filename: 'portal_json.mjs'});
  vm.runInContext(fs.readFileSync(path.join(STATIC, 'portal_state.js'), 'utf8'), context,
    { filename: 'portal_state.js' });
  vm.runInContext(nativeScript(path.join(STATIC, file), NATIVE_GLOBALS[file]), context, { filename: file });
  return context;
}
function invalidTags(name) {
  return [undefined, null, '', 1, [ `tfi.${name}.v1` ], { schema: `tfi.${name}.v1` },
    `tfi.${name}.v2`, `archive.${name}.v1`, `archive.${name}.v2`, `other.${name}.v1`,
    'tfi.unrelated.v1', `archive.${name}-other.v1`, `tfi.${name}.v01`,
    `TFI.${name}.v1`, `tfi.${name}.v1.extra`, ` tfi.${name}.v1`, `tfi.${name}.v1\n`];
}

function routeReader(schema, overrides = {}) {
  const contract = {
    schema,
    routes: [{ resource_type: 'article', path: '/resource/article', parameter: 'item' }],
    text_resource_types: ['article'], navigation_resource_types: ['resident'],
    identity_parameters: ['item', 'resident'],
    content_route: { path: '/api/resources/content', parameter: 'address' },
    ...overrides,
  };
  const context = load('portal_resource_chips.js', {
    PortalResourceRoutes: contract,
    PortalI18n: i18n,
    PortalUIPrimitives: { escapeHtml: String, registerEnhancer() {} },
    location: { protocol: 'https:', origin: 'https://portal.test', href: 'https://portal.test/' },
    document: { readyState: 'loading', addEventListener() {} },
  });
  return { reader: context.PortalResourceChips, contract };
}
for (const prefix of ['tfi']) {
  test(`resource routes: ${prefix} same-name/version accepted, identity constraints retained`, () => {
    const schema = `${prefix}.resource-portal-routes.v1`;
    const { reader, contract } = routeReader(schema);
    const address = 'article_012345abcdef';
    assert.equal(reader.resourceAddressFromPortalHref(`/resource/article?item=${address}`), address);
    assert.equal(reader.resourceAddressFromPortalHref(`https://evil.test/resource/article?item=${address}`), '');
    assert.equal(reader.resourceAddressFromPortalHref(`/resource/article?item=${address}&item=${address}`), '');
    assert.equal(reader.resourceAddressFromPortalHref(`/resource/article?item=${address}&resident=resident_012345abcdef`), '');
    assert.equal(reader.resourceAddressFromPortalHref('/resource/article?item=resident_012345abcdef'), '');
    assert.equal(reader.normalizeResourceAddress(`${address}/file/notes.md`), `${address}/file/notes.md`);
    assert.equal(contract.schema, schema, 'reader must not rewrite producer tag');
    assert.throws(() => routeReader(schema, { routes: null }), /published resource route contract/);
  });
}
test('resource routes read current fields without relying on the producer label', () => {
  for (const label of [undefined, "different-format-label"]) {
    const {reader} = routeReader(label);
    assert.equal(reader.resourceAddressFromPortalHref('/resource/article?item=article_012345abcdef'), 'article_012345abcdef');
  }
  assert.throws(() => routeReader(undefined, {identity_parameters: null}), /published resource route contract/);
  assert.throws(() => routeReader(undefined, {routes: [{path: "//other.test/", parameter: "item", resource_type: "article"}]}),
    /published resource route contract/);
});

const primitiveFixture = JSON.parse(fs.readFileSync(path.join(STATIC, 'lineage_primitive_definitions.json'), 'utf8'));
function primitiveReader(payload) {
  const calls = [];
  const context = load('lineage_program.mjs', {
    PortalI18n: i18n,
    PortalAPI: { get: async (url, options) => { calls.push({ url, options }); return clone(typeof payload === "function" ? payload(calls.length) : payload); } },
  });
  return { reader: context.PortalLineageProgram, calls };
}
test('primitive definitions install by structure and share the same fetch before and after installation', async () => {
  for (const schema of [undefined, "archive.primitive.v47", "tfi.hatg-primitive-definitions.v1"]) {
    const payload = {...primitiveFixture, schema};
    const {reader, calls} = primitiveReader(payload);
    const first = reader.loadPrimitiveDefinitions();
    assert.equal(reader.loadPrimitiveDefinitions(), first, "in-flight reads coalesce");
    const manifest = await first;
    assert.equal(manifest.default_types.event, payload.default_types.event);
    assert.equal(manifest.component_kinds.event_source.default_config.event_type, payload.default_types.event);
    assert.ok(Object.isFrozen(manifest.event_types));
    assert.equal(await reader.loadPrimitiveDefinitions(), manifest);
    assert.equal(calls.length, 1, "successful reads stay cached even without a label");
    assert.equal(calls[0].url, "/static/lineage_primitive_definitions.json");
    assert.equal(calls[0].options.cache, "no-store");
  }
});

test('primitive definitions reject invalid shape and retry a failed install exactly once', async () => {
  for (const key of ["default_types", "event_type_categories", "event_types"]) {
    for (const invalid of [null, []]) {
      await assert.rejects(primitiveReader({...primitiveFixture, [key]: invalid}).reader.loadPrimitiveDefinitions(), new RegExp(key));
    }
  }
  await assert.rejects(primitiveReader({...primitiveFixture, event_common_fields: {}}).reader.loadPrimitiveDefinitions(), /event_common_fields/);
  const {reader, calls} = primitiveReader(attempt => attempt === 1
    ? {...primitiveFixture, default_types: {event: "constructor"}}
    : Object.fromEntries(Object.entries(primitiveFixture).filter(([key]) => key !== "schema")));
  const original = reader.manifest.event_types;
  await assert.rejects(reader.loadPrimitiveDefinitions(), /默认事件类型无效/);
  assert.equal(reader.manifest.event_types, original, "failed validation leaves the manifest intact");
  assert.equal((await reader.loadPrimitiveDefinitions()).default_types.event, primitiveFixture.default_types.event);
  await reader.loadPrimitiveDefinitions();
  assert.equal(calls.length, 2, "one failed request plus one successful retry and no warm read");
});

test('Paper Exp separates provenance only when the document identifies the current paper', () => {
  const {expView} = load("../features/paper/static/paper_artifact_presentation.js", {PortalI18n: i18n}).PortalPaperArtifactPresentation;
  for (const schema of ["", "schema: archive.exp.v9\n", "schema: tfi.paper_exp.v1\n"]) {
    const exp = "---\n" + schema + "paper_id: paper_example\ngenerated_at: 1795923947.22\nllm_model: Model A\n---\n## Experiment\n";
    assert.equal(expView(exp, "paper_example").body, "## Experiment\n");
    assert.equal(expView(exp, "paper_example").provenance.model, "Model A");
    assert.equal(expView(exp, "paper_other").body, exp);
    assert.deepEqual(clone(expView(exp, "paper_other").provenance), {});
  }
  const plain = "---\nmodel: note\npaper_id: paper_example\n---\nKeep this front matter.";
  assert.equal(expView(plain, "paper_example").body, plain);
});

function descriptor(schema) {
  return { schema, case_id: 'demo-case', revision: 'rev-1', demo: {
    mode: 'direct', risk: 'read-only', adapter: 'design-lineage', adapter_version: 1,
    target: '/lineage', direct_steps: [{ capability: 'inspect' }],
  } };
}
function tourReader(payload, origin = '/development?view=test') {
  const writes = [], navigation = [], requests = [];
  const current = new URL(origin, 'https://portal.test');
  const context = load('portal_live_tour.js', {
    CustomEvent, dispatchEvent() {},
    PortalLiveTourSessionStore: { key: 'unchanged-key', readRaw: () => null, write: value => writes.push(clone(value)), clear() {} },
    PortalUIPrimitives: { randomUUID: () => '01234567-89ab-cdef-0123-456789abcdef' },
    PortalToolClient: { execute: async (tool, name, args) => { requests.push({ tool, name, args: clone(args) }); return clone(payload); } },
    location: { origin: current.origin, href: current.href, pathname: current.pathname,
      search: current.search, hash: current.hash, replace: target => navigation.push(target) },
  });
  return { reader: context.PortalLiveTour, writes, navigation, requests };
}
const caseRecord = { id: 'demo-case', demo: { mode: 'direct', risk: 'read-only' } };
for (const prefix of ['tfi']) {
  test(`live tour: ${prefix} accepted through public start; session/navigation contract preserved`, async () => {
    const { reader, writes, navigation, requests } = tourReader(descriptor(`${prefix}.portal-live-tour.v1`));
    assert.equal(await reader.start(caseRecord), true);
    assert.deepEqual(navigation, ['/lineage']);
    assert.equal(writes.length, 1);
    assert.equal(writes[0].v, 1);
    assert.equal(writes[0].caseId, 'demo-case');
    assert.equal(writes[0].revision, 'rev-1');
    assert.equal(writes[0].phase, 'target');
    assert.equal(reader.key, 'unchanged-key');
    assert.deepEqual(requests, [{tool: 'builtin:test_framework', name: 'GetTestDemo', args: {case_id: 'demo-case'}}]);
  });
  test(`live tour: ${prefix} retains case, mode, risk, step and origin guards`, async () => {
    const baseline = descriptor(`${prefix}.portal-live-tour.v1`);
    const changes = [
      p => { p.case_id = 'another-case'; }, p => { delete p.demo; },
      p => { p.demo.mode = 'embedded'; }, p => { p.demo.risk = 'write'; },
      p => { p.demo.adapter = ''; },
      p => { p.demo.direct_steps = {}; }, p => { p.demo.direct_steps = []; },
      p => { p.demo.direct_steps = Array.from({ length: 41 }, () => ({ capability: 'inspect' })); },
      p => { p.demo.direct_steps = [null]; }, p => { p.demo.direct_steps = [{}]; },
      p => { p.demo.target = 'https://evil.test/lineage'; },
      ...['selector', 'target', 'action', 'expect', 'url', 'method'].map(key => p => { p.demo.direct_steps[0][key] = 'blocked'; }),
    ];
    for (const change of changes) {
      const payload = clone(baseline); change(payload);
      const { reader, writes, navigation } = tourReader(payload);
      await assert.rejects(reader.start(caseRecord));
      assert.deepEqual(writes, []);
      assert.deepEqual(navigation, []);
    }
    const wrongOrigin = tourReader(baseline, '/lineage');
    await assert.rejects(wrongOrigin.reader.start(caseRecord), /Test 工作区/);
    assert.deepEqual(wrongOrigin.writes, []);
  });
}
test('live tour accepts a current plan across labels while keeping its revision', async () => {
  for (const label of [undefined, "different-format-label"]) {
    const payload = descriptor(label);
    payload.demo.adapter_version = 42;
    const {reader, writes, navigation} = tourReader(payload);
    await reader.start(caseRecord);
    assert.equal(writes[0].revision, "rev-1");
    assert.equal(navigation.length, 1);
  }
});

test('Test Lab Live entry checks the read-only capability contract by fields', async () => {
  const {babelParse} = require("./babel_parse.cjs");
  const traverse = require('@babel/traverse').default;
  const source = fs.readFileSync(path.join(STATIC, 'portal_design_live_testlab.js'), 'utf8');
  let method;
  traverse(babelParse(source, 'portal_design_live_testlab.js'), {
    ObjectMethod(path) {
      if (path.node.key.value === 'testlab.live-entry') method = source.slice(path.node.start, path.node.end);
    },
  });
  assert.ok(method);
  let descriptor;
  const check = vm.runInNewContext(`({${method}})["testlab.live-entry"]`, {
    URL, location: new URL('https://portal.test/development?view=test'),
    element: () => ({disabled: false}), checkSignal() {},
    requireCondition: (condition, message) => assert.ok(condition, message),
    same: (a, b) => JSON.stringify(a) === JSON.stringify(b),
    test: () => ({call: async (name, args) => {
      assert.equal(name, "GetTestDemo");
      assert.equal(args.case_id, "demo-case");
      return descriptor;
    }}),
  });
  const live = {mode: 'direct', risk: 'read-only', target: '/lineage', adapter: 'design-lineage',
    direct_steps: [{capability: 'inspect', caption: 'Inspect'}]};
  const section = {isConnected: true};
  const prepared = {item: {id: 'demo-case', live}, target: {querySelector: () => section}};
  for (const adapterLabel of [undefined, 42]) {
    descriptor = {case_id: 'demo-case', demo: {...live, adapter_version: adapterLabel}};
    assert.equal((await check(prepared)).target, section);
  }
  descriptor.demo.risk = 'write';
  await assert.rejects(check(prepared), /只读适配器契约/);
});
