'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { chromium } = require(process.env.PORTAL_PLAYWRIGHT_MODULE);
const { origin, foreign, evidence } = JSON.parse(fs.readFileSync(0, 'utf8'));
const results = [], http = [], errors = [];
let browser;
(async () => {
  browser = await chromium.launch({ headless: true });
  for (const language of ['zh-CN', 'en', 'original']) {
    const page = await browser.newPage({ viewport: { width: 1050, height: 750 } });
    page.on('pageerror', e => errors.push(e.message));
    await page.route('**/*', route => [origin, foreign].some(o => route.request().url().startsWith(o + '/')) ? route.continue() : route.abort());
    await page.goto(`${origin}/?lang=${language}`);
    await page.context().addCookies([{ name: 'portal_language', value: language, url: origin }]);
    await page.evaluate(foreign => {
      window.results = [];
      const calls = {
        flat: () => PortalAPI.get('/api/error'),
        nested: () => PortalAPI.get('/api/error?mode=nested'),
        unknown: () => PortalAPI.get('/api/error?mode=unknown'),
        cjk: () => PortalAPI.get('/api/error?mode=cjk'),
        parameter: () => PortalAPI.get('/api/error?mode=parameter'),
        noParameters: () => PortalAPI.get('/api/error?mode=no-parameters'),
        local: () => { throw new Error(PortalI18n.message('指令名无效：{p1}</script>')); },
        success: () => PortalAPI.get('/api/error?mode=success'),
        instruction: () => PortalInstructionClient.execute('FixtureHttp', {}),
        protocol200: () => PortalInstructionClient.execute('FixtureProtocol', {}),
        stream: () => PortalInstructionClient.watch('FixtureStream').done,
        upload: () => PortalInstructionClient.upload(new File(['fixture'], 'test.txt')),
        external: () => PortalAPI.get('/external'),
        foreign: () => PortalAPI.get(foreign + '/foreign'),
      };
      for (const [name, call] of Object.entries(calls)) {
        const button = document.createElement('button');button.textContent = name;button.id = name;
        button.onclick = async () => {
          let result;
          try { result = { name, success: await call() }; }
          catch (error) { result = { name, message: error.message, code: error.code, status: error.status,
            data: error.data, body: error.body, details: error.details,
            display: PortalUI.errorMessage('save', error) }; }
          results.push(result);document.querySelector('#result').textContent = JSON.stringify(result, null, 2);
        };
        document.querySelector('#buttons').append(button);
      }
    }, foreign);
    for (const name of ['flat', 'nested', 'unknown', 'cjk', 'parameter', 'noParameters', 'local', 'success', 'instruction', 'protocol200', 'stream', 'upload', 'external', 'foreign']) {
      await page.click('#' + name);
      await page.waitForFunction(name => results.some(r => r.name === name), name);
      const r = await page.evaluate(name => results.find(r => r.name === name), name);
      const zh = language === 'zh-CN', original = language === 'original';
      const structured = ['nested', 'instruction', 'protocol200', 'stream', 'upload'].includes(name);
      const heading = name === 'parameter' ? (zh ? '指令服务暂不可用' : 'Instruction service unavailable') + ' ({p0}</script>)'
        : structured ? (zh ? '无权执行指令' : 'Instruction forbidden') : (zh ? '请求无法处理' : 'Unprocessable request');
      const diagnostic = name === 'cjk' ? '指令名无效：{p1}</script>' : 'Access denied';
      const expected = original || name === 'unknown' || name === 'protocol200' ? diagnostic : heading + (zh ? '：' : ': ') + diagnostic;
      if (name === 'success') {
        assert.equal(r.success.error, 'Access denied');
        assert.equal(r.success.parameters.p0, 'Access denied');
      } else {
        if (name === 'local') assert.equal(r.message, language === 'en' ? 'Invalid instruction: {p1}</script>' : '指令名无效：{p1}</script>');
        else if (name === 'noParameters') assert.equal(r.message, language === 'en' ? 'Instruction in progress: 指令仍在执行' : '指令仍在执行');
        else if (['external', 'foreign'].includes(name)) assert.equal(r.message, zh ? '无访问权限' : 'Access denied');
        else assert.equal(r.message, expected, `${language}/${name}`);
        if (name !== 'local') {
          assert.equal(r.status, ['protocol200', 'stream'].includes(name) ? 200 : 422);
          assert.equal(r.code, name === 'foreign' ? 'vendor.denied' : name === 'external' ? '' : name === 'unknown' ? 'unknown.code' : name === 'noParameters' ? 'instruction.in_progress' : name === 'parameter' ? 'instruction.owner_unavailable' : structured ? 'instruction.forbidden' : 'operation.unprocessable');
        }
        assert.ok(!r.display.includes('重复匹配错误'));
        if (r.data || r.body) {
          const body = r.data || r.body;
          if (body.parameters) assert.equal(body.parameters.p0, 'Access denied');
          const detail = body.error && typeof body.error === 'object' ? body.error : body;
          if (detail.details) assert.equal(detail.details.message, 'Access denied');
          if (detail.commit_state) assert.equal(detail.commit_state, 'not_committed');
          if ('retryable' in detail) assert.equal(detail.retryable, false);
        }
      }
      results.push({ language, ...r });
    }
    await page.screenshot({ path: path.join(evidence, language + '.png') });
    // Capture real HTTP headers/body independently of the exception projection.
    const response = await page.request.get(origin + '/api/error?mode=nested', { headers: { 'X-Portal-Language': language } });
    const body = await response.json();
    assert.equal(response.status(), 422);
    assert.equal(body.error.code, 'instruction.forbidden');
    assert.equal(body.error.message, language === 'original' ? 'Access denied' : language === 'zh-CN' ? '无权执行指令：Access denied' : 'Instruction forbidden: Access denied');
    if (language !== 'original') assert.equal(response.headers()['content-language'], language);
    http.push({ language, status: response.status(), headers: response.headers(), body });
    await page.close();
  }
  assert.deepEqual(errors, []);
  const report = { status: 'passed', browser: browser.version(), results, http, errors,
    scope: 'Isolated real HTTP page loading production PortalText/I18n/API/InstructionClient/UI, real ASGI localization middleware; fixture responses only, no authenticated live Portal operations.' };
  fs.writeFileSync(path.join(evidence, 'browser-http-report.json'), JSON.stringify(report, null, 2));
  console.log(JSON.stringify({ status: report.status, browser: report.browser, paths: [...new Set(results.map(r => r.name))], languages: http.map(r => r.language), errors }));
})().catch(error => { console.error(error);process.exitCode = 1; }).finally(async () => { await browser?.close(); });
