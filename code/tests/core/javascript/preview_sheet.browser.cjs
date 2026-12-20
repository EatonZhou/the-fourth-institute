'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const http = require('node:http');
const { chromium } = require('../../../management_portal/features/test_framework/tau_runtime/node_modules/playwright');
const { staticPath } = require('../../support/frontend_fixture_paths.cjs');
const { nativeScript } = require('../../support/native_fixture_modules.cjs');
const XLSX = require(staticPath('vendor/sheetjs/xlsx.full.min.js'));

(async () => {
  const book = XLSX.utils.book_new();
  XLSX.utils.book_append_sheet(book, XLSX.utils.aoa_to_sheet([['编号','数量'], ['0012',5],['0034',3]]), '汇总');
  XLSX.utils.book_append_sheet(book, XLSX.utils.aoa_to_sheet([['项目','内容'],['中文','<b>原文</b>']]), '明细');
  const formats = ['xlsx','xls','xlsm','xlsb','ods'];
  const files = new Map(formats.map(format => ['/test.' + format, XLSX.write(book,{type:'buffer',bookType:format})]));
  const server = http.createServer((req, res) => {
    const path = new URL(req.url,'http://fixture').pathname;
    if (path === '/') return res.writeHead(200, {'Content-Type':'text/html; charset=utf-8'})
      .end('<link rel="stylesheet" href="/static/portal_workbench.css"><link rel="stylesheet" href="/static/portal_design_system.css"><style>body{margin:0;color:#182337}#host{height:400px}</style><div id="host" class="portalPreviewPanelComponent"><div id="previewBox"></div></div>');
    if (path.startsWith('/static/')) {
      const file = staticPath(path.slice(8));
      if (fs.existsSync(file)) return res.writeHead(200, {'Content-Type':path.endsWith('.css')?'text/css':'application/javascript'}).end(fs.readFileSync(file));
    }
    if (files.has(path)) return res.writeHead(200).end(files.get(path));
    res.writeHead(404).end();
  });
  const browser = await chromium.launch();
  try {
    await new Promise(resolve => server.listen(0,'127.0.0.1',resolve));
    const page = await browser.newPage({viewport:{width:1080,height:400}});
    page.context().setDefaultTimeout(5000);
    const errors = [];
    page.context().on('weberror', error => errors.push(error.error().message));
    await page.goto('http://127.0.0.1:' + server.address().port);
    for (const file of ['portal_text','portal_ui_primitives','portal_preview_contract','portal_preview_runtime',
      'portal_pdf_preview','portal_preview_renderers']) await page.addScriptTag({path:staticPath(file+'.js')});
    const render = doc => page.evaluate(doc => {
      PortalPreview.render({root:document.getElementById('previewBox'), document:doc});
    }, doc);
    const rows = page.locator('tbody tr');
    const csv = ['\uFEFF方案,处理,主体 P,动作 A,资源 R,效果,entry_id,版本,停用'];
    for (let i=0; i<120; i++) csv.push('project_inheritance_20261220,保留,@principals,@use_backend,aibackend_07a388e30ac3,permit,entry_b109a1ca74117bce824b791,' + (120-i) + ',False');
    csv.push('"带,逗号","跨行\n""文字""",00123,=1+2,<img onerror=alert()>,,,,');
    await render({kind:'text',path:'current.CSV',content:csv.join('\r\n'),editable:true});
    await rows.first().waitFor();
    assert.equal(await rows.count(),100);
    assert.equal(await page.locator('thead button').count(),9);
    assert.equal(await page.locator('td a').count(),0);
    assert.equal(await rows.first().locator('td').nth(4).textContent(),'aibackend_07a388e30ac3');
    if (process.env.SHEET_SCREENSHOT) await page.screenshot({path:process.env.SHEET_SCREENSHOT});
    const entry = page.locator('thead th').nth(7);
    const divider = entry.getByRole('separator');
    const start = await divider.boundingBox();
    const original = (await entry.boundingBox()).width;
    await page.mouse.move(start.x+3,start.y+6);
    await page.mouse.down();
    await page.mouse.move(start.x+93,start.y+6);
    await page.mouse.up();
    assert.ok((await entry.boundingBox()).width >= original+80);
    await divider.dblclick();
    assert.ok(await rows.first().locator('td').nth(6).evaluate(cell=>cell.scrollWidth<=cell.clientWidth));
    assert.equal(await entry.getAttribute('aria-sort'),null);
    await page.locator('.sheetGrid').evaluate(grid=>{grid.scrollLeft=0;});
    const host = page.locator('#host');
    for (const width of [986, 330, 1080]) {
      await host.evaluate((el, w) => { el.style.width = w + 'px'; }, width);
      const bar = await page.locator('.sheetBar').evaluate(el => {
        const rects = [...el.children].map(child=>child.getBoundingClientRect());
        return {
          aligned: rects.every(r=>Math.abs(r.y+r.height/2-rects[0].y-rects[0].height/2)<1),
          fits: el.scrollWidth <= el.clientWidth && rects.at(-1).width >= 85,
        };
      });
      assert.deepEqual(bar, {aligned:true, fits:true}, 'toolbar at ' + width);
    }
    const grid = page.locator('.sheetGrid');
    const wheel = async (target, delta) => {
      await target.hover();
      await page.mouse.wheel(0,delta);
    };
    await wheel(grid, 200);
    await page.waitForFunction(()=>document.querySelector('.sheetGrid').scrollTop>0);
    assert.ok(await grid.evaluate(el=>Math.abs(el.querySelector('thead th').getBoundingClientRect().top-el.getBoundingClientRect().top)<1));
    const top = await grid.evaluate(el=>el.scrollTop);
    await wheel(page.locator('.sheetSearch'), 180);
    await page.waitForFunction(y=>document.querySelector('.sheetGrid').scrollTop>y,top);
    await wheel(page.locator('.sheetFoot'), -600);
    await page.waitForFunction(()=>document.querySelector('.sheetGrid').scrollTop===0);
    // A host can own the vertical scrollbar while the grid only scrolls horizontally.
    await host.evaluate(el=>{el.style.display='block';el.style.overflow='auto';});
    assert.ok(await host.evaluate(el=>el.scrollHeight>el.clientHeight));
    await page.mouse.move(215,180);
    await page.mouse.wheel(0,240);
    await page.waitForFunction(()=>document.getElementById('host').scrollTop>0);
    await host.evaluate(el=>{el.scrollTop=0;el.removeAttribute('style');});
    await page.locator('.sheetFoot > button').last().click();
    assert.equal(await rows.count(),21);
    await page.locator('.sheetSearch').fill('跨行');
    assert.equal(await rows.count(),1);
    assert.deepEqual(await rows.locator('td').allTextContents(),['带,逗号','跨行 ↵ "文字"','00123','=1+2','<img onerror=alert()>','','','','']);
    assert.equal(await rows.locator('img').count(),0);
    await rows.locator('td').nth(1).click();
    assert.equal(await page.locator('.sheetValue b').textContent(),'B122');
    assert.equal(await page.locator('.sheetValue span').textContent(),'跨行\n"文字"');
    await page.locator('.sheetSearch').fill('保留');
    await page.getByRole('button',{name:'版本'}).click();
    assert.equal(await rows.first().locator('td').nth(7).textContent(),'1');
    await page.locator('input[type=checkbox]').uncheck();
    assert.equal(await page.locator('thead button').first().textContent(),'A');
    await render({kind:'text',path:'data.tsv',content:'id\ttext\n007\thello,world'});
    assert.equal(await rows.first().locator('td').last().textContent(),'hello,world');
    await render({kind:'text',path:'data.csv',content:'sep=;\nA;B\n123;456'});
    assert.equal(await rows.first().locator('td').last().textContent(),'456');
    for (const format of formats) {
      await render({kind:'binary',path:'test.'+format,raw_url:'/test.'+format,binary:true});
      await page.locator('.sheetTabs button').nth(1).waitFor();
      assert.equal(await rows.first().locator('td').first().textContent(),'0012',format);
      await page.getByRole('button',{name:'明细'}).click();
      assert.equal(await rows.first().locator('td').last().textContent(),'<b>原文</b>',format);
    }
    await page.addScriptTag({content:nativeScript(staticPath('lineage_workbench_preview_rendering.mjs'),'viewModule')});
    const popup = page.waitForEvent('popup');
    await page.evaluate(() => {
      const doc = PortalPreview.normalizeDocument({kind:'binary',path:'test.xlsx',raw_url:'/test.xlsx',binary:true});
      const view = viewModule.createPreviewRendering({
        ...Object.fromEntries(viewModule.dependencies.map(key => [key, () => {}])),
        activePreviewPayload:()=>doc, activePreviewSnapshot:()=>({dirty:false}),
        previewState:{agentPreviewSource:{refreshKey:()=>doc.path, reload:async()=>doc}},
        $id:id=>document.getElementById(id), previewTitleForPayload:doc=>doc.path,
      });
      view.openPreviewInNewTab();
    });
    const large = await popup;
    await large.getByRole('button',{name:'明细'}).click();
    assert.equal(await large.locator('tbody td').first().textContent(),'中文');
    await large.locator('.portalButton').click();
    await large.waitForSelector('.sheetTabs button:first-child[aria-pressed=true]');
    await large.close();
    await render({kind:'binary',path:'broken.xlsx',raw_url:'/missing'});
    await page.waitForFunction(()=>document.getElementById('previewBox').textContent.includes('无法读取表格'));
    await render({kind:'text',path:'data.csv',content:''});
    await page.locator('.sheetNotice').waitFor();
    await render({kind:'text',path:'data.csv',content:'name\n'+'x\n'.repeat(20001)});
    await page.locator('.sheetLimit').waitFor();
    assert.deepEqual(errors,[]);
  } finally {
    await browser.close();
    server.close();
  }
})().catch(error => { console.error(error); process.exitCode=1; });
