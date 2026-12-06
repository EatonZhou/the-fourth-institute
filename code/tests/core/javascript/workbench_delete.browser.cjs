'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { chromium } = require('../../../management_portal/features/test_framework/tau_runtime/node_modules/playwright');
const staticRoot = path.resolve(__dirname, '../../../management_portal/static');
// The studio's own code with each import bound to the window global the case
// supplies, as the case stubs its collaborators instead of loading their modules.
const studioSource = '(() => {\n' + fs.readFileSync(path.join(staticRoot, 'workbench_studio.mjs'), 'utf8')
  .replace(/^import "[^"]+";\n/gm, '')
  .replace(/^import ([A-Za-z_$][\w$]*) from "[^"]+";$/gm, 'const $1 = window.$1;')
  .replace(/^export default /m, '') + '})();\n';
const id = 'workbench_0123456789ab';
const settings = 'http://studio.test/workbenches?panel=settings&id=' + id;
const catalog = 'http://studio.test/workbenches';
const definition = {workbench_id:id, title:'Fixture', revision:1, bindings:{}, allows:{UpdateResource:true}};
const missing = {status:404, code:'instruction.not_found', reason:'projection.not_found'};
const unavailable = {status:503, code:'instruction.failed', commit_state:'unknown'};

async function scenario(browser, {write = unavailable, checks = [], cancel = false, race = ''} = {}, verify) {
  const page = await browser.newPage();
  page.setDefaultTimeout(3000);
  const calls = [];
  const writeKeys = new Set();
  let release, started;
  const checking = new Promise(resolve => { started = resolve; });
  const barrier = new Promise(resolve => { release = resolve; });
  await page.route('**/*', async route => {
    const url = new URL(route.request().url());
    assert.equal(url.host, 'studio.test');
    if (url.pathname === '/workbenches') {
      const html = '<header class="projectionHeading"><h1 id="pageTitle"></h1><p id="pageDescription"></p></header>'
        + '<main id="projectionContent"></main><p id="projectionError" hidden></p>';
      return route.fulfill({contentType:'text/html', body:html});
    }
    assert.equal(url.pathname, '/api/instructions/execute');
    const { instruction, arguments: args, idempotency_key: key } = route.request().postDataJSON();
    calls.push(instruction);
    assert.equal(args.workbench_id, id);
    let reply;
    if (instruction === 'DeleteWorkbenchDefinition') {
      assert.ok(key);
      writeKeys.add(key);
      reply = write;
    } else {
      assert.equal(instruction, 'GetWorkbenchDefinition');
      if (calls.length === 1) reply = definition;
      else {
        started();
        if (race) await barrier;
        reply = checks.shift();
        assert.ok(reply, 'unexpected extra read');
      }
    }
    if (reply === 'disconnect') return route.abort('failed');
    const body = reply.status ? {status:'failed', error:{code:reply.code, message:reply.code,
      details:{reason:reply.reason}, commit_state:reply.commit_state || 'not_committed'}}
      : {status:'committed', result:reply};
    return route.fulfill({status:reply.status || 200, json:body});
  });
  try {
    await page.goto(settings);
    await page.evaluate(({cancel, simulatePending, timeout}) => {
      const tag = (parts,...values) => parts.reduce((s,p,i) => s + p + (values[i] ?? ''), '');
      Object.assign(window, {
        PortalI18n:{t:String, markup:String, text:tag, html:tag, message:String, requestLanguage:() => 'zh'},
        PortalSocietyService:{createClient:() => ({listLineages:async () => ({lineages:[]})})},
        PortalUIPrimitives:{escapeHtml:String, randomUUID:() => String(Math.random())},
        PortalSite:{setTitle() {}}, PortalUI:{confirmAction:async () => !cancel},
      });
      if (simulatePending) {
        const schedule = window.setTimeout.bind(window);
        window.setTimeout = (fn, ms, ...args) => schedule(fn, ms <= 10000 ? 0 : ms, ...args);
      }
      if (timeout) {
        const fetch = window.fetch.bind(window);
        window.fetch = (url, options) => JSON.parse(options.body).instruction === 'DeleteWorkbenchDefinition'
          ? Promise.reject(new DOMException('Request timed out','TimeoutError')) : fetch(url, options);
      }
    }, {cancel, simulatePending:write?.code === 'instruction.projection_pending', timeout:write === 'timeout'});
    for (const script of ['portal_api.js','portal_instruction_client.js']) {
      await page.addScriptTag({path:path.join(staticRoot,script)});
    }
    await page.addScriptTag({content:studioSource});
    await page.locator('details').filter({has:page.locator('#delete')}).locator('summary').click();
    await page.locator('#delete').click();
    if (race) {
      await Promise.race([checking, page.waitForURL(catalog).then(() => {throw Error('early navigation');})]);
      await page.evaluate(event => {
        document.querySelector('#delete').click();
        if (event === 'change-target') history.replaceState(null, '', '?panel=settings&id=workbench_bbbbbbbbbbbb');
        else window.dispatchEvent(new Event(event));
      }, race);
      release();
    }
    await verify(page, calls);
    assert.ok(writeKeys.size <= 1, 'only one logical delete');
  } finally { release(); await page.close(); }
}

(async () => {
  const browser = await chromium.launch();
  const read = 'GetWorkbenchDefinition', remove = 'DeleteWorkbenchDefinition';
  const stayed = async page => {
    await page.waitForFunction(() => document.querySelector('#studioContent')?.getAttribute('aria-busy') === 'false');
    assert.equal(page.url(), settings);
  };
  try {
    for (const write of [unavailable, 'disconnect', {deleted:'workbench_bbbbbbbbbbbb'}]) {
      await scenario(browser, {write, checks:[missing]}, async (page,calls) => {
        await page.waitForURL(catalog);
        assert.deepEqual(calls,[read,remove,read]);
      });
    }
    await scenario(browser, {write:'timeout',checks:[missing]}, async (page,calls) => {
      await page.waitForURL(catalog); assert.deepEqual(calls,[read,read]);
    });
    await scenario(browser, {write:{status:503,code:'instruction.projection_pending',commit_state:'committed'},checks:[missing]}, async (page,calls) => {
      await page.waitForURL(catalog);
      assert.equal(calls[0],read); assert.equal(calls.at(-1),read);
      assert.ok(calls.slice(1,-1).length && calls.slice(1,-1).every(name => name === remove));
    });
    for (const check of [definition, {...definition,workbench_id:'workbench_bbbbbbbbbbbb'}, unavailable,
      {...missing,reason:'other.not_found'}, {status:403,code:'instruction.forbidden'}]) {
      await scenario(browser, {checks:[check,missing]}, async (page,calls) => {
        await stayed(page);
        assert.ok(await page.locator('#projectionError').isVisible());
        await page.getByRole('button',{name:'复核删除状态'}).click();
        await page.waitForURL(catalog);
        assert.deepEqual(calls,[read,remove,read,read]);
      });
    }
    for (const race of ['pagehide','portal:identity-changed','portal:permissions-changed']) {
      await scenario(browser, {race,checks:[missing]}, async (page,calls) => {
        await stayed(page);
        assert.deepEqual(calls,[read,remove,read]);
      });
    }
    await scenario(browser, {race:'change-target',checks:[missing]}, async (page,calls) => {
      await page.waitForFunction(() => document.querySelector('#studioContent')?.getAttribute('aria-busy') === 'false');
      assert.ok(page.url().endsWith('id=workbench_bbbbbbbbbbbb'));
      assert.deepEqual(calls,[read,remove,read]);
    });
    await scenario(browser, {cancel:true}, async (page,calls) => {
      await stayed(page); assert.deepEqual(calls,[read]);
    });
    await scenario(browser, {write:{status:403,code:'instruction.forbidden'}}, async (page,calls) => {
      await stayed(page); assert.deepEqual(calls,[read,remove]);
      assert.ok(await page.locator('#projectionError').isVisible());
    });
    await scenario(browser, {write:{deleted:id}}, async (page,calls) => {
      await page.waitForURL(catalog); assert.deepEqual(calls,[read,remove]);
    });
    console.log('PASS Studio delete receipt, lost response, same-ID readback, negative reads, read-only retry, cancellation and lifetime races');
  } finally { await browser.close(); }
})().catch(error => {console.error(error); process.exitCode = 1;});
