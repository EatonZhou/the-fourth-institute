'use strict';
const { fixturePath } = require('../../support/frontend_fixture_paths.cjs');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const http = require('node:http');
const { staticPath } = require('../../support/frontend_fixture_paths.cjs');
const { chromium } = require('../../../management_portal/features/test_framework/tau_runtime/node_modules/playwright');

// Use the actual Resource reference shape: its filename is not an absolute path.
const input = process.argv[2] ? JSON.parse(fs.readFileSync(process.argv[2], 'utf8')) : {};
const address = input.address || 'decision_13725a7900f6';
const root = input.content_root || fixturePath('projects/example/knowledge_base/decision');
const images = input.images || ['four_layers.png', 'primitives_and_wire_settings.png', 'apply_duty_to_resident.png'];
const reference = input.reference || {address, resource_id:address, resource_type:address.split('_',1)[0], content_kind:'markdown',
  path:address, filename:`${address}.md`, attributes:{content_root:root}, capabilities:{download:true}};
const content = input.content || images.map(name => `![${name}](${address}/${name})`).join('\n\n');
const pixel = Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aK1sAAAAASUVORK5CYII=', 'base64');
const data = {reference, content, ...input};
const contentRoot = data.reference.attributes.content_root;
const reads = [], errors = [];
const server = http.createServer(async (req, res) => {
  const url = new URL(req.url, 'http://fixture');
  if (url.pathname.startsWith('/static/')) {
    res.setHeader('Content-Type', url.pathname.endsWith('.css') ? 'text/css' : 'text/javascript');
    return res.end(fs.readFileSync(staticPath(url.pathname)));
  }
  if (url.pathname === '/api/instructions/execute') {
    let body = '';
    for await (const chunk of req) body += chunk;
    const call = JSON.parse(body);
    assert.equal(call.instruction, 'GetResourceReference');
    assert.deepEqual(call.arguments, {address});
    res.setHeader('Content-Type','application/json');
    return res.end(JSON.stringify({status: 'committed', result: data.reference}));
  }
  if (url.pathname === '/api/resources/content') {
    assert.equal(url.searchParams.get('address'), address);
    res.setHeader('Content-Type','text/markdown');
    res.setHeader('Content-Length',Buffer.byteLength(data.content));
    return res.end(data.content);
  }
  if (url.pathname === '/api/agent-workbench/link-file-raw') {
    const target = url.searchParams.get('path'); reads.push(target);
    const name = images.find(name => target === `${contentRoot}/${address}/${name}`);
    if (!name) {res.writeHead(403); return res.end();}
    res.setHeader('Content-Type','image/png');
    return res.end(data.imageFiles ? fs.readFileSync(data.imageFiles[name]) : pixel);
  }
  res.setHeader('Content-Type','text/html');
  res.end('<!doctype html><meta charset="utf-8"><style>body{font:16px system-ui;background:#f4f5f7;color:#20242b;padding:18px}.panels{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:14px}.panel{background:white;border:1px solid #cdd1d8;border-radius:12px;padding:14px;overflow:auto}.markdownBody img{max-width:100%}h2{font-size:16px}</style><link rel="stylesheet" href="/static/portal_components_markdown.css"><h1></h1><div class="panels"><section class="panel"><h2>Preview</h2><div id="preview" class="markdownBody"></div></section><section class="panel"><h2>Chat resource preview</h2><div id="chat-preview" class="markdownBody"></div></section><section class="panel"><h2>Resource Reader</h2><div id="reader" class="markdownBody"></div></section></div>');
});
(async () => {
  await new Promise(resolve => server.listen(0,'127.0.0.1',resolve));
  const browser = await chromium.launch({headless:true});
  try {
    const page = await browser.newPage();
    page.setDefaultTimeout(5000);
    page.on('pageerror', error => errors.push(error.message));
    await page.goto(`http://127.0.0.1:${server.address().port}/resource/article`);
    await page.evaluate(() => {
      const template=(parts,...args)=>parts.reduce((s,p,i)=>s+p+(args[i]??''),'');
      window.PortalI18n={t:String,html:template,text:template,requestLanguage:()=>'zh-CN'};
      window.PortalCompatibility={schemaMatches:(value,expected)=>value===expected};
      window.PortalResourceRoutes={schema:'tfi.resource-portal-routes.v1',text_resource_types:['decision'],navigation_resource_types:[],identity_parameters:[],routes:[]};
      window.renderers=[];
      window.PortalPreview={registerRenderer:r=>{renderers.push(r);return ()=>{};},registerPresentation(){}};
      window.PortalPdfPreview={};
    });
    for (const name of ['portal_ui_primitives.js','portal_api.js','portal_instruction_client.js','portal_preview_contract.js','portal_resource_chips.js','portal_file_links.js','markdown.js','portal_preview_renderers.js']) {
      await page.addScriptTag({url:'/static/'+name});
    }
    await page.evaluate(async ({address, content, root, filename}) => {
      window.previewDocument=PortalPreviewContract.normalizeDocument(await PortalResourceChips.loadPreview(address));
      renderers.find(r=>r.id==='text').render(document.getElementById('preview'),previewDocument,{});
      const chatDocument=PortalPreviewContract.normalizeDocument(await PortalResourceChips.loadPreview(address));
      renderers.find(r=>r.id==='text').render(document.getElementById('chat-preview'),chatDocument,{});
      document.querySelector('h1').textContent=address;
      document.getElementById('reader').innerHTML=window.MD.render(content,{basePath:`${root}/${filename}`});
    }, {address,content:data.content,root:contentRoot,filename:reference.filename});
    assert.equal(await page.evaluate(()=>previewDocument.path), address, 'resource identity stays canonical');
    assert.equal(await page.evaluate(()=>previewDocument.basePath),`${contentRoot}/${data.reference.filename}`);
    const rendered=page.locator('#preview img');
    assert.equal(await rendered.count(),images.length);
    for (let i=0;i<images.length;i++) {
      await rendered.nth(i).scrollIntoViewIfNeeded();
      await rendered.nth(i).evaluate(img=>img.decode());
      assert.equal(await rendered.nth(i).evaluate(img=>img.naturalWidth>0),true);
    }
    assert.deepEqual([...new Set(reads)].sort(),images.map(name=>`${contentRoot}/${address}/${name}`).sort());
    for (const panel of ['#chat-preview','#reader']) {
      const panelImages=page.locator(`${panel} img`);
      assert.equal(await panelImages.count(),images.length);
      for (const image of await panelImages.all()) {
        await image.scrollIntoViewIfNeeded();
        await image.evaluate(img=>img.decode());
        assert.ok(await image.evaluate(img=>img.naturalWidth>0));
      }
    }
    if (process.env.PORTAL_V33_EVIDENCE_DIR) {
      fs.mkdirSync(process.env.PORTAL_V33_EVIDENCE_DIR,{recursive:true});
      await page.screenshot({path:require('node:path').join(process.env.PORTAL_V33_EVIDENCE_DIR,`${address}-preview-chat-reader.png`),fullPage:true});
    }
    // Existing absolute/API images keep their own URLs; denied bytes are not bypassed.
    await page.evaluate(() => {
      const documentValue={...previewDocument, content:'![denied](./denied.png)\n\n![inline](data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aK1sAAAAASUVORK5CYII=)'};
      renderers.find(r=>r.id==='text').render(document.getElementById('preview'),documentValue,{});
    });
    await rendered.first().scrollIntoViewIfNeeded();
    assert.equal(await rendered.first().evaluate(img=>img.decode().then(()=>true,()=>false)),false);
    assert.equal(reads.at(-1),`${contentRoot}/denied.png`);
    assert.equal(await rendered.nth(1).evaluate(img=>img.decode().then(()=>true)),true);
    assert.deepEqual(errors,[]);
    console.log(`PASS: ${address} → Preview and Chat resource preview with ${images.length} decoded relative image(s), plus Resource Reader; canonical ID, protected reads, denied image and inline image`);
  } finally {
    await browser.close();
    server.closeAllConnections();
    await new Promise(resolve=>server.close(resolve));
  }
})().catch(error=>{console.error(error);process.exitCode=1;server.close();});
