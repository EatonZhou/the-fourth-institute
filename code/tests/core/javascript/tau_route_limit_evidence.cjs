'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {openNativeModulePage} = require('./tau_native_module_page.cjs');
const {serverBoundary} = require('./route_message_limit_dom.cjs');
const source = path.resolve(__dirname, '../../..');
const statics = path.join(source, 'management_portal/static');
const { chromium } = require(path.resolve(__dirname, "../../../management_portal/features/test_framework/tau_runtime/node_modules/playwright"));
const { openRouteLimitSaveEvidence } = require(path.join(source, 'management_portal/features/test_framework/tau_route_limit_evidence.js'));
const copy = x => JSON.parse(JSON.stringify(x));
const translations = fs.readFileSync(path.join(statics, 'portal_translations.json'), 'utf8');
const translator = fs.readFileSync(path.join(statics, 'portal_i18n.js'), 'utf8');
const textSource = fs.readFileSync(path.join(statics, 'portal_text.js'), 'utf8');
const setupLanguage = language => `window.PortalCompatibility={identifier:()=>"fixture_language"};window.__PORTAL_LANGUAGE__=${JSON.stringify(language)};window.__PORTAL_TRANSLATIONS__=${translations};`;

(async () => {
  const browser = await chromium.launch({ headless: true });
  try {
    const page = await browser.newPage({ viewport: { width: 1200, height: 1400 } });
    const errors = [], requests = [];
    page.on('pageerror', e => errors.push(e.message));
    page.on('request', r => requests.push(r.url()));
    await openNativeModulePage(page, '<!doctype html><section id="programInspectorPanel"></section>');
    await page.addScriptTag({content: textSource + '\n' + setupLanguage('original') + '\n' + translator});
    await page.addScriptTag({url:'/static/portal_ui_primitives.js'});
    let index = 0;
    const prepare = async (expected = { max: 1, sent: 0, remaining: 1, reached: false }, language = 'original') => {
      const boundary = serverBoundary();
      const graph = boundary.server, wire = graph.program.wires[0];
      wire.config.max_messages = expected.max;
      Object.assign(graph.program_invoke_wire_runtime[wire.id], {
        max_messages: expected.max, sent_count: expected.sent, remaining_messages: expected.remaining, message_limit_reached: expected.reached,
      });
      await page.evaluate(async ({graph, language}) => {
        PortalI18n.apply(language);
        const panel = document.getElementById('programInspectorPanel');
        panel.replaceWith(panel.cloneNode(false));
        const {PortalHatgGraphModel} = await import('/static/hatg_graph_model.js');
        const {PortalHatgProgramInspector} = await import('/static/hatg_program_inspector.js');
        const wire = graph.program.wires[0];
        const viewWire = {...wire, type:wire.kind};
        const state = {lineage:graph, selectedProgramObjectId:wire.id};
        const strict = module => Object.fromEntries(module.dependencies.map(name => [name, () => {
          throw new Error('Unexpected inspector fixture call: '+name);
        }]));
        const shared = {state, esc:PortalUIPrimitives.escapeHtml, clone:structuredClone};
        const model = PortalHatgGraphModel.createGraphModel({...strict(PortalHatgGraphModel),...shared});
        const inspector = PortalHatgProgramInspector.createProgramInspector({
          ...strict(PortalHatgProgramInspector), ...shared, ...model,
          isPacketOperatorComponent:PortalHatgGraphModel.isPacketOperatorComponent,
          $id:id=>document.getElementById(id), displayedProgram:()=>graph.program,
          definitionRevisions:new WeakMap(), displayProgramComponentById:()=>null,
          displayProgramWireById:id=>id===wire.id ? viewWire : null,
          programResourceAddressHtml:model.programResourceAddressHtml,
          programExecutionExplanationHtml:()=>'', refreshFunctionBlockMenu:()=>{},
          syncProgramLeaderGuidance:()=>{},
        });
        inspector.renderProgramInspector();
      }, {graph, language});
      index++;
      const options = { actionId: 'save_' + index, lineageId: graph.lineage_id, wireId: wire.id,
        sourceId: wire.source, targetId: wire.target, expected };
      const data = {
        receipt: { instruction: 'UpdateWire', instruction_id: 'inst_fixture_' + index, status: 'committed', result: { wire: copy(wire) } },
        lineageResult: { lineage: copy(graph), version: graph.revision },
      };
      const rows = [], requestCount = requests.length;
      const window = await openRouteLimitSaveEvidence(page.locator('#programInspectorPanel'), { ...options, record: async r => rows.push(r) });
      return { window, rows, data, requestCount, options };
    };
    for (const [expected, language] of [
      [{ max: 1, sent: 0, remaining: 1, reached: false }, 'original'],
      [{ max: 1, sent: 1, remaining: 0, reached: true }, 'en'],
      [{ max: 0, sent: 0, remaining: 0, reached: true }, 'original'],
      [{ max: null, sent: 3, remaining: null, reached: false }, 'en'],
    ]) {
      const h = await prepare(expected, language);
      if (expected.max === null) delete h.data.lineageResult.lineage.program.wires[0].config.max_messages;
      assert.equal((await h.window.finish(h.data)).public_read.wires.length, 1);
      const sample = h.rows.at(-1).sample;
      assert.equal(sample.input.value, expected.max === null ? '' : String(expected.max));
      if (expected.max === null) assert.equal(sample.remaining.text, 'Remaining: unlimited');
      assert.equal(requests.length, h.requestCount, 'sampler makes no request');
      await h.window.close();
    }
    const partial = await prepare();
    const report = await partial.window.finish({});
    assert.ok(report.evidence_gaps.length);
    assert.equal(Object.hasOwn(report, 'ready'), false);
    const supplement = await partial.window.finish(partial.data);
    assert.ok(supplement.public_read.wires.length);
    await partial.window.close();
    assert.deepEqual(errors, []);
    console.log('Route native Inspector observations and supplementary report material verified');
  } finally { await browser.close(); }
})().catch(error => { console.error(error); process.exitCode = 1; });
