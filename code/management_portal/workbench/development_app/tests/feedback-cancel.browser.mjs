import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { gunzipSync } from 'node:zlib';
import { createServer } from 'node:http';
import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';
import { build } from 'esbuild';

const app = fileURLToPath(new URL('../', import.meta.url));
const require = createRequire(import.meta.url);
const { chromium } = require(app + '../../features/test_framework/tau_runtime/node_modules/playwright');
const { outputFiles } = await build({ stdin: { resolveDir: app, contents: `
  export { mountExploration } from './src/architecture/exploration-app.js';
  export { default as review } from './src/architecture/exploration-source-review.js';
  export { mount as progress } from './src/progress/index.js';
  export { fixture } from './tests/progress-fixtures.mjs';
  export { mount as evolution } from './src/evolution/index.js';
  export { REFS } from './src/evolution/data.js';
` }, bundle: true, format: 'iife', globalName: 'regions', loader: { '.css': 'empty' }, write: false });
const model = JSON.parse(gunzipSync(await readFile(new URL('./fixtures/frozen-exploration/model.json.gz', import.meta.url))));
const server = createServer((_req, res) => res.end('<!doctype html><meta charset="utf-8"><main></main><dialog><button>取消</button></dialog>'));
await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
const browser = await chromium.launch();
try {
  for (const area of ['architecture', 'progress', 'evolution']) {
    const page = await browser.newPage();
    page.setDefaultTimeout(5000);
    const errors = [];
    page.on('pageerror', error => errors.push(error.message));
    await page.goto('http://127.0.0.1:' + server.address().port);
    await page.addScriptTag({ content: outputFiles[0].text });
    await page.evaluate(async ({ area, model }) => {
      const root = document.querySelector('main'), dialog = document.querySelector('dialog');
      const cancel = () => Object.assign(Error('已取消确认'), { code: 'projection.cancelled' });
      window.confirmations = 0;
      const sdk = {
        feedback() {
          window.confirmations++;
          dialog.showModal();
          return new Promise((resolve, reject) => {
            dialog.querySelector('button').onclick = () => {
              dialog.close();
              if (area === 'architecture') reject(cancel());
              else resolve({ cancelled: true });
            };
          });
        },
        async focus() {
          if (area === 'architecture' && !window.finishSelection) {
            await new Promise(resolve => { window.finishSelection = resolve; });
            throw cancel(); // The newer submit-time focus won.
          }
          return { revision: 2 };
        },
        async context() { return {}; }, async state() { return {}; }, async setState() {},
      };
      const context = { sdk, onFocus() {}, signal: new AbortController().signal };
      if (area === 'architecture') {
        const review = regions.review;
        for (const object of model.objects) {
          const record = review.objects[object.id];
          if (record?.status === 'current') object.identity.resource_ref = record.address;
        }
        context.resources = { async read() { return { readable: true, data: 'modules:\n  - id: resources\n' }; } };
        window.view = await regions.mountExploration(root, context, { candidate: { exploration: {
          status: 'available', mode: 'current', batchKey: 'feedback-cancel', model, sourceReview: review,
          binding: { module_map: { address: review.map } }, requiredRefs: [],
        } } });
      } else if (area === 'progress') {
        context.resources = (await regions.fixture()).resources;
        await regions.progress(root, context);
      } else {
        const id = 'agent-society-city';
        const direction = { id, title: '城市', status: 'proposed', modules: [], plans: [],
          visual: { title: '城市体验', storyboard: [{ id: 'scene', title: '开始', duration_ms: 1000 }] } };
        context.resources = { async read(ref, format) {
          const evo = ref === regions.REFS.evolution;
          const data = format === 'yaml' ? (evo ? { directions: [direction] } : { modules: [] })
            : (evo ? 'directions:\n  - id: ' + id : 'modules: []');
          return { readable: true, data, metadata: { content_sha256: 'fixture' } };
        } };
        await regions.evolution(root, context);
      }
    }, { area, model: area === 'architecture' ? model : null });
    if (area === 'architecture') {
      await page.locator('[data-object-id="resources"]').first().click();
      await page.waitForFunction(() => !!window.finishSelection);
    }
    const actions = {
      architecture: ['反馈所选对象', '交宿主确认'],
      progress: ['讨论这项成果', '提交反馈'],
      evolution: ['讨论这个方向', '确认对象并发送反馈'],
    };
    const [open, submit] = actions[area];
    await page.getByRole('button', { name: open, exact: true }).first().click();
    const draft = page.getByLabel('反馈内容', { exact: true });
    const original = '原反馈第一行\n第二行，保留空格  ';
    await draft.fill(original);
    await page.getByRole('button', { name: submit, exact: true }).click();
    await page.getByRole('dialog').getByRole('button', { name: '取消' }).click().catch(async error => {
      throw new Error(area + ': ' + (await page.locator('body').innerText()).slice(-450), { cause: error });
    });
    if (area === 'architecture') {
      await page.evaluate(async () => {
        window.finishSelection();
        await new Promise(resolve => setTimeout(resolve, 0));
      });
      const state = await page.evaluate(() => window.view.session.snapshot());
      assert.equal(state.status, 'ready');
      assert.equal(state.selectionId, 'resources');
    }
    await draft.waitFor({ state: 'visible' });
    assert.equal(await draft.inputValue(), original);
    assert.equal(await draft.evaluate(node => node === document.activeElement), true);
    await page.keyboard.press('End');
    await page.keyboard.type('O');
    await page.evaluate(() => new Promise(requestAnimationFrame));
    await page.keyboard.type('K');
    assert.equal(await draft.inputValue(), original + 'OK');
    assert.equal(await page.evaluate(() => window.confirmations), 1);
    assert.deepEqual(errors, []);
    console.log(area + ' cancel: visible draft, exact text, keyboard continuation, one confirmation');
    await page.close();
  }
} finally {
  await browser.close();
  await new Promise(resolve => server.close(resolve));
}
