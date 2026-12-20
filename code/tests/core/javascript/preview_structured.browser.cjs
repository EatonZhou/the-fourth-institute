'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const http = require('node:http');
const { execFileSync } = require('node:child_process');
const { chromium } = require('../../../management_portal/features/test_framework/tau_runtime/node_modules/playwright');
const { staticPath } = require('../../support/frontend_fixture_paths.cjs');

(async () => {
  const png = 'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+a2XsAAAAASUVORK5CYII=';
  const book = {nbformat:4, metadata:{language_info:{name:'Python'}},cells:[
    {cell_type:'markdown',source:['# 指标对比\n','对比 **基线** 和当前版本，保留每次实验的记录。']},
    {cell_type:'code',source:['import numpy as np\n','print(np.mean(scores))'],execution_count:4,
      outputs:[{output_type:'stream',text:['0.875\n']},{output_type:'display_data',data:{'image/png':png}}]},
    {cell_type:'code',source:'plot(results)',execution_count:5,outputs:[
      {output_type:'display_data',data:{'text/html':'<script>window.ran=true</script>','text/plain':'<b>saved</b>'}},
      {output_type:'error',traceback:['Error', '\u001b[31mMissing data\u001b[0m']}]},
    {cell_type:'markdown',source:'![plot](attachment:plot.png)', attachments:{'plot.png':{'image/png':png}}},
  ]};
  const patch = ['diff --git a/src/model.py b/src/model.py','--- a/src/model.py','+++ b/src/model.py',
    '@@ -2,3 +2,4 @@ def train():','     score = evaluate(model)','-    return score','+    log(score)','+    return round(score, 3)',' ',
    'diff --git a/notes.txt b/notes.txt','--- a/notes.txt','+++ b/notes.txt','@@ -0,0 +1 @@','+<b>saved</b>'].join('\n');
  const archive = execFileSync('python3',['-c',`
import io, sys, zipfile
out = io.BytesIO()
with zipfile.ZipFile(out,'w') as z:
    z.writestr('报告/汇总.csv', 'id,score')
    z.writestr('assets/fig.png', b'a'*80000)
    for i in range(1200): z.writestr('data/record-%04d.json'%i, '{}')
sys.stdout.buffer.write(out.getvalue())
`]);
  const requests = [];
  const server = http.createServer((req, res) => {
    const url = new URL(req.url,'http://fixture');
    if (url.pathname === '/') return res.writeHead(200, {'Content-Type':'text/html; charset=utf-8'}).end(
      '<style>body{margin:0;color:#182337;--mono:monospace;--text:#182337;--panel:white;--bg:#eef2f8;--border:#dbe1ed;--muted:#677080;--accent:#315dce}#previewBox{height:460px;overflow:auto}</style><div id="previewBox"></div>');
    if (url.pathname.startsWith('/static/')) {
      const file = staticPath(url.pathname.slice(8));
      if (fs.existsSync(file)) return res.writeHead(200, {'Content-Type':file.endsWith('.css')?'text/css':'application/javascript'}).end(fs.readFileSync(file));
    }
    const address = url.searchParams.get('address') || url.pathname;
    if (address.endsWith('.zip')) {
      const range = req.headers.range;
      if (!range) return res.writeHead(200).end(archive);
      requests.push(range);
      const [,first,last] = range.match(/^bytes=(\d*)-(\d+)$/);
      const a = first ? Number(first) : archive.length - Number(last);
      const b = first ? Number(last) : archive.length - 1;
      return res.writeHead(206,{'Content-Range':'bytes '+a+'-'+b+'/'+archive.length}).end(archive.subarray(a,b+1));
    }
    if (address.endsWith('/delay.ipynb')) return setTimeout(()=>res.end(JSON.stringify(book)),300);
    if (address.endsWith('.ipynb')) return res.end(JSON.stringify(book));
    if (address.endsWith('.patch')) return res.end(patch);
    res.writeHead(404).end();
  });
  const browser = await chromium.launch();
  try {
    await new Promise(resolve=>server.listen(0,'127.0.0.1',resolve));
    const page = await browser.newPage({viewport:{width:820,height:460}});
    page.context().setDefaultTimeout(5000);
    const errors = [];
    page.context().on('weberror',event=>errors.push(event.error().message));
    await page.goto('http://127.0.0.1:'+server.address().port);
    await page.addStyleTag({path:staticPath('portal_workbench.css')});
    for (const file of ['portal_text','portal_ui_primitives','portal_preview_contract','portal_preview_runtime','portal_pdf_preview','portal_preview_renderers']) {
      await page.addScriptTag({path:staticPath(file+'.js')});
    }
    await page.evaluate(()=>{
      window.PortalResourceRoutes = {routes: [],identity_parameters:[],text_resource_types:[]};
      window.PortalAPI = {raw:(url,options)=>fetch(url,options)};
      window.preview = doc=>PortalPreview.render({root:'#previewBox',document:doc}).promise;
    });
    await page.addScriptTag({path:staticPath('portal_resource_chips.js')});
    const open = path => page.evaluate(async path=>preview(await PortalResourceChips.loadPreview('workspace_0123456789ab/file/'+path,
      {reference:{filename:path,content_kind:'binary'}})),path);
    const show = (path,content,other={})=>page.evaluate(doc=>preview(doc),{path,content,kind:'text',...other});
    const capture = async name=>{
      if (process.env.PREVIEW_EVIDENCE) await page.screenshot({path:process.env.PREVIEW_EVIDENCE+'/'+name+'.png'});
    };
    await open('analysis.ipynb');
    assert.equal(await page.locator('.notebookCell').count(),4,await page.locator('#previewBox').innerText());
    assert.equal(await page.locator('h1').innerText(),'指标对比');
    await page.waitForFunction(()=>document.querySelectorAll('.notebookCell img').length===2 &&
      [...document.querySelectorAll('.notebookCell img')].every(img=>img.naturalWidth===1));
    assert.equal(await page.locator('.notebookOutput pre').first().textContent(),'0.875\n');
    assert.equal(await page.locator('.notebookOutput b, .notebookOutput script').count(),0);
    assert.equal(await page.locator('.isError pre').textContent(),'Error\nMissing data');
    await capture('notebook');
    await page.getByRole('button',{name:'折叠代码'}).click();
    assert.equal(await page.locator('.notebookInput:visible').count(),0);
    assert.equal(await page.locator('.notebookOutput:visible').count(),4);
    await open('train.patch');
    assert.equal(await page.locator('.patchLine.added').count(),3);
    assert.equal(await page.locator('.patchLine.removed').count(),1);
    assert.deepEqual(await page.locator('.patchLine.context').last().locator('span').allTextContents(),['4','5']);
    assert.equal(await page.locator('.patchLine code b').count(),0);
    await capture('patch');
    await page.locator('.patchFile summary').last().click();
    await page.locator('select').selectOption('1');
    assert.equal(await page.locator('.patchFile[open]').count(),2);
    await show('change.diff','--- a/old\n+++ b/new\n@@ -1 +1 @@\n-before\n+after');
    assert.equal(await page.locator('.patchLine.added code').textContent(),'+after');
    await open('data.zip');
    assert.equal(requests.length,2);
    assert.equal(await page.locator('.sheetGrid tbody tr').count(),100);
    await page.locator('.sheetSearch').fill('报告');
    assert.deepEqual(await page.locator('tbody td').allTextContents(),['报告/汇总.csv','8','8']);
    const records = '{"id":12345678901234567890,"label":"<i>text</i>"}\n\n{"score":8,"id":"0012","nested":{"v":2}}';
    await show('data.ndjson',records);
    assert.equal(await page.locator('tbody td').first().textContent(),'12345678901234567890');
    assert.equal(await page.locator('tbody th').last().textContent(),'3');
    assert.equal(await page.locator('tbody i').count(),0);
    assert.equal(await page.locator('tbody td').last().textContent(),'{"v":2}');
    await page.getByRole('button',{name:'查看原文'}).click();
    assert.equal(await page.locator('[data-preview-line="3"] .previewLineContent').textContent(), records.split('\n')[2]);
    await page.getByRole('button',{name:'查看表格'}).click();
    assert.equal(await page.locator('.sheetGrid:visible').count(),1);
    await show('log.jsonl','{"ok":true}\n{bad line}');
    assert.equal(await page.locator('[data-preview-line="2"] .previewLineContent').textContent(),'{bad line}');
    await show('log.jsonl',records,{lineStart:3});
    assert.equal(await page.locator('[data-preview-line="3"]').count(),1);
    await show('workflow.mmd','flowchart LR\n  A[读取] --> B[统计] --> C[汇报]');
    await page.waitForSelector('.diagramFile svg');
    const width = () => page.locator('.diagramFile svg').evaluate(svg=>svg.getBoundingClientRect().width);
    const baseline = await width();
    await page.getByRole('button',{name:'放大'}).click();
    assert.ok(await width()>baseline);
    await page.getByRole('button',{name:'适宽'}).click();
    assert.equal(await width(),baseline);
    await capture('mermaid');
    await show('bad.mermaid','not a diagram');
    await page.waitForSelector('.diagramFile details[open]');
    assert.equal(await page.locator('.diagramFile pre').textContent(),'not a diagram');
    await show('bad.ipynb','{unreadable');
    assert.match(await page.locator('#previewBox').innerText(),/无法读取/);
    const popup = page.waitForEvent('popup');
    await page.evaluate(()=>PortalPreviewRenderers.openRenderedDocument(document.getElementById('previewBox'),{
      reload:async()=>({kind:'binary',binary:true,path:'train.patch',rawUrl:'/train.patch'}),
    }));
    const large = await popup;
    await large.locator('.patchFile summary').last().click();
    assert.equal(await large.locator('.patchFile[open]').count(),1);
    await large.locator('.portalButton').click();
    await large.waitForFunction(()=>document.querySelectorAll('.patchFile[open]').length===2);
    await large.close();
    await page.evaluate(()=>{ window.previous=preview({binary:true,kind:'binary',path:'delay.ipynb',rawUrl:'/delay.ipynb'}); });
    await show('saved.txt','current');
    await page.evaluate(()=>window.previous);
    assert.equal(await page.locator('.previewLineContent').innerText(),'current');
    assert.deepEqual(errors,[]);
  } finally { await browser.close(); server.close(); }
})().catch(error=>{console.error(error);process.exitCode=1;});
