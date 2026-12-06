'use strict';
const { staticPath: fixtureStaticPath } = require("../../../support/frontend_fixture_paths.cjs");
const { nativeScript } = require("../../../support/native_fixture_modules.cjs");

// Real Markdown, link binding, browser clicks and navigation; only HTTP data is a fixture.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const http = require('node:http');
const path = require('node:path');
const { chromium } = require("../../../../management_portal/features/test_framework/tau_runtime/node_modules/playwright");
const routeScript = fs.readFileSync(0, 'utf8');
const base = path.resolve(__dirname, "../../../../management_portal/static");
const id = 'article_0123456789ab';
const nested = id + '/file/main.tex';
const workspaceFile = 'workspace_3b0fde01f618/file/talk_tfi/';
const fileAddresses = [workspaceFile + 'TFI_Agent_Dynamics_Talk_EN_v2.pptx',
  workspaceFile + encodeURIComponent('第四大学_Agent动力学_汇报初稿_v1.pptx'),
  workspaceFile + '中文 稿件.pptx'];
const scripts = ['portal_state.js', 'portal_text.js', 'portal_i18n.js', 'portal_ui_primitives.js',
  'portal_api.js', 'portal_instruction_client.js', 'portal_preview_contract.js', 'portal_resource_chips.js', 'markdown.js',
  'chat_workspace_message_content.mjs'];
const html = '<!doctype html><meta charset="utf-8"><main id="chat"></main><output id="notice"></output>' +
  '<script src="/routes.js"></script>' + scripts.map(name => `<script src="/static/${name}"></script>`).join('') +
  `<script>
window.previews=[];
window.PortalUI={toast:message=>document.getElementById('notice').textContent=message};
window.renderLinks=markdown=>{
  const chat=document.getElementById('chat');
  const renderer=PortalChatWorkspaceMessageContent.createMessageContent({
    escapeHtml:PortalUIPrimitives.escapeHtml,resourceChips:PortalResourceChips,
  });
  chat.innerHTML=renderer.renderMessageContent({role:'assistant',content_parts:[{type:'text',text:markdown}]},
    {renderMarkdown:source=>MD.render(source)});
  PortalResourceChips.enhance(chat,{onResourcePreview:async request=>{
    previews.push({address:request.address,document:await request.load()});return true;
  }});
};
</script>`;

(async () => {
  let denied = false, browser;
  const requests = [], errors = [];
  const server = http.createServer(async (req, res) => {
    const url = new URL(req.url, 'http://fixture');
    const request = {path:url.pathname,address:url.searchParams.get('address')};
    requests.push(request);
    if (url.pathname === '/routes.js') {
      res.setHeader('Content-Type', 'text/javascript'); return res.end(routeScript);
    }
    if (url.pathname.startsWith('/static/')) {
      res.setHeader('Content-Type', 'text/javascript');
      const name = path.basename(url.pathname);
      return res.end(name.endsWith('.mjs') ? nativeScript(fixtureStaticPath(name), 'PortalChatWorkspaceMessageContent')
        : fs.readFileSync(fixtureStaticPath(name)));
    }
    if (url.pathname === '/api/instructions/execute') {
      let body = '';
      for await (const chunk of req) body += chunk;
      const call = JSON.parse(body);
      if (req.method !== 'POST' || call.instruction !== 'GetResourceReference') {
        res.writeHead(400);
        return res.end('Unexpected reference request');
      }
      const {address} = call.arguments;
      request.address = address;
      const office = address.startsWith(workspaceFile);
      res.writeHead(denied ? 403 : 200, {'Content-Type':'application/json'});
      return res.end(JSON.stringify(denied ? {status:'rejected', error:{code:'permission.denied', message:'无权读取'}} : {status:'committed', result:{
        resource_type:office ? 'workspace' : 'article',title:'Fixture paper',content_kind:office ? 'binary' : 'text',
        media_type:office ? 'application/vnd.openxmlformats-officedocument.presentationml.presentation' : 'text/plain',
        filename:office ? decodeURIComponent(address.split('/').at(-1)) : 'main.tex',
        url: address === id ? '/resource/article?item=' + id : '/api/resources/content?address=' + encodeURIComponent(address),
      }}));
    }
    if (url.pathname === '/api/resources/content') {
      res.setHeader('Content-Type','text/plain'); return res.end('\\documentclass{article}\n');
    }
    if (url.pathname.startsWith('/r/')) {
      res.writeHead(302, {Location:'/resource/article?item=' + id}); return res.end();
    }
    res.setHeader('Content-Type','text/html; charset=utf-8');
    res.end(url.pathname === '/resource/article' ? '<h1>Article editor</h1>' : html);
  });
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
  try {
    browser = await chromium.launch({headless:true});
    const page = await browser.newPage();
    page.setDefaultTimeout(6000);
    page.on('pageerror', error => errors.push(error.message));
    const origin = 'http://127.0.0.1:' + server.address().port;
    const reset = async markdown => {
      requests.length = 0;
      await page.goto(origin + '/lineage');
      await page.evaluate(markdown => renderLinks(markdown), markdown);
    };
    for (const [markdown, selector, suffix] of [
      ['[打开论文继续编辑](' + id + ')', '#chat a', ''],
      ['[论文](/resource/article?item=' + id + '&tab=source#editor)', '#chat a', '&tab=source#editor'],
      [id, '#chat .portalResourceChip', ''],
    ]) {
      await reset(markdown);
      if (markdown.startsWith('[打开')) {
        assert.equal(await page.locator(selector).getAttribute('href'), '/r/' + id);
        assert.equal(await page.locator(selector).textContent(), '打开论文继续编辑');
      }
      await page.locator(selector).click();
      await page.waitForURL(origin + '/resource/article?item=' + id + suffix);
      assert.equal(requests.filter(r => r.path === '/api/instructions/execute' && r.address === id).length, 1);
      assert.equal(requests.some(r => r.path === '/api/resources/content'), false, 'root Article never opens the raw TeX Preview');
    }
    await reset('[新标签打开](' + id + ')');
    const popupEvent = page.context().waitForEvent('page');
    await page.locator('#chat a').click({modifiers:['Control']});
    const popup = await popupEvent;
    await popup.waitForURL(origin + '/resource/article?item=' + id);
    await popup.close();
    assert.equal(new URL(page.url()).pathname, '/lineage');

    await reset('[查看源文件](' + nested + ')');
    await page.locator('#chat a').click();
    await page.waitForFunction(() => previews.length === 1);
    assert.equal(await page.evaluate(() => previews[0].address), nested);
    assert.match(await page.evaluate(() => previews[0].document.content), /documentclass/);
    assert.equal(new URL(page.url()).pathname, '/lineage');

    // A whole inline-code address is a reference, including the nested file path.
    // Use the reported English and encoded Chinese addresses, plus unencoded spaces.
    const reply = fileAddresses.map(address => '`' + address + '`').join('\n\n');
    await reset(reply);
    const chips = page.locator('#chat .portalResourceChip');
    assert.equal(await chips.count(), fileAddresses.length);
    assert.deepEqual(await chips.locator('code').allTextContents(), fileAddresses, 'preserve reply text');
    const rendered = await page.locator('#chat').innerHTML();
    await page.evaluate(() => PortalResourceChips.enhance(document.getElementById('chat')));
    assert.equal(await chips.count(), fileAddresses.length, 'repeated enhancement never nests links');
    // Recreate from the same persisted reply, as on refresh, restoring the preview host.
    await reset(reply);
    assert.equal(await page.locator('#chat').innerHTML(), rendered);
    for (let i = 0; i < fileAddresses.length; i += 1) {
      const expected = await chips.nth(i).getAttribute('data-resource-address');
      assert.equal(decodeURIComponent(expected), decodeURIComponent(fileAddresses[i]));
      assert.equal(await chips.nth(i).getAttribute('href'), '/r/' + encodeURIComponent(expected));
      await chips.nth(i).click();
      await page.waitForFunction(count => previews.length === count, i + 1);
      const preview = await page.evaluate(i => previews[i], i);
      assert.equal(preview.address, expected);
      assert.equal(preview.document.kind, 'office');
      assert.equal(new URL(preview.document.preview_url, origin).searchParams.get('address'), expected);
      assert.equal(new URL(preview.document.preview_url, origin).searchParams.get('preview'), 'pdf');
      assert.equal(new URL(preview.document.download_url, origin).searchParams.has('preview'), false);
      assert.equal(new URL(page.url()).pathname, '/lineage', 'file preview stays in Chat');
    }
    await reset('`' + id + '`\n\n```text\n' + fileAddresses[0] + '\n```\n\n' +
      '`cat ' + fileAddresses[0] + '`\n\n`/tmp/' + fileAddresses[0] + '`');
    await page.evaluate(address => {
      const span = document.createElement('span');
      span.setAttribute('data-resource-chip-skip', '');
      const code = document.createElement('code');
      code.textContent = address;
      span.append(code);
      document.getElementById('chat').append(span);
      PortalResourceChips.enhance(document.getElementById('chat'));
    }, fileAddresses[0]);
    assert.equal(await chips.count(), 1, 'root IDs still work; code blocks, commands and local paths stay literal');
    assert.equal(await page.locator('#chat pre a, #chat [data-resource-chip-skip] a').count(), 0);

    await reset('[打开论文](' + id + ')');
    // Even a successful hover cache cannot authorize a later click.
    await page.evaluate(id => PortalResourceChips.loadReference(id), id);
    denied = true;
    await page.locator('#chat a').click();
    await page.waitForFunction(() => document.getElementById('notice').textContent.includes('不可用'));
    assert.equal(new URL(page.url()).pathname, '/lineage');
    assert.equal(requests.filter(r => r.path === '/api/instructions/execute' && r.address === id).length, 2);
    assert.equal(await page.evaluate(() => previews.length), 0);
    denied = false;

    await reset('[普通文件](main.tex) [外部地址](https://example.test/' + id + ')');
    assert.equal(await page.locator('[data-portal-resource-link-bound]').count(), 0);
    assert.deepEqual(errors, [], 'no unhandled browser errors');
    console.log('Article links: editing navigation, native modified click, nested preview and denied access passed.');
  } finally {
    if (browser) await browser.close();
    await new Promise(resolve => server.close(resolve));
  }
})().catch(error => {console.error(error);process.exitCode=1;});
