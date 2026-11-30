'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const portal = path.resolve(__dirname, '../../../../management_portal');
const paper = path.join(portal, 'features/paper');
const {chromium} = require(path.join(portal,'features/test_framework/tau_runtime/node_modules/playwright'));
(async () => {
  const browser = await chromium.launch();
  try {
    const page = await browser.newPage();
    const doc = {paper_id:'paper_example',attachment_id:'attachment_pdf',attachment_version:'v1'};
    const commits = [], calls = [], ranges = [];
    let actor = 'alice';
    await page.route('http://localhost/**', async route => {
      const req = route.request(), p = new URL(req.url()).pathname;
      if (p === '/') return route.fulfill({contentType:'text/html',body:'<title>Reader</title>'});
      if (p === '/api/tools/execute') {
        const {tool, operation, arguments:args} = req.postDataJSON();
        assert.equal(tool,'builtin:paper');
        calls.push(operation);
        if (args.expected_principal !== actor)
          return route.fulfill({status:409,json:{status:'failed',error:{code:'instruction.conflict',message:'reopen Reader'}}});
        let result;
        if (operation === 'OpenPaperReader') result = {principal:actor,document:doc};
        else if (operation === 'ReadPaperAnnotations') result = {document:doc,revision:'0',annotations:[]};
        else if (operation === 'CommitPaperAnnotations') {
          commits.push(args.batch);
          if (commits.length === 1) return route.abort('failed');
          result = {document:doc,revision:'1',acknowledged_operation_id:args.batch.operation_id};
        } else if (operation === 'RequestPaperReaderTranslation') {
          result = {task_id:'task-1',status:'queued',cache:'miss'};
        } else if (operation === 'GetPaperReaderTranslation') {
          assert.equal(args.task_id,'task-1');
          result = {task_id:'task-1',status:'succeeded',text:'译文',provider:'google'};
        } else throw Error(operation);
        return route.fulfill({json:{status:'committed',result}});
      }
      if (p === '/paper/api/reader/pdf') {
        const range = req.headers().range;
        assert.equal(req.headers()['x-reader-principal'],'alice');
        ranges.push(range);
        const start = Number(range.match(/bytes=(\d+)-/)[1]), end = start ? 65539 : 65535;
        return route.fulfill({status:206,headers:{'Content-Range':`bytes ${start}-${end}/65540`,
          'Content-Type':'application/pdf','Cache-Control':'private, no-store'},body:Buffer.alloc(end-start+1)});
      }
      const files = {'/transport.js':'static/paper_reader_http_transport.js','/reader_operations.js':'reader_app/reader_operations.js',
        '/translation_client.js':'reader_app/translation_client.js','/translation_contract.js':'reader_app/translation_contract.js'};
      assert.ok(files[p],p);
      return route.fulfill({contentType:'text/javascript',body:fs.readFileSync(path.join(paper,files[p]))});
    });
    await page.goto('http://localhost/');
    await page.evaluate(()=>{window.PortalI18n={message:s=>s,requestLanguage:()=>'zh-CN'};});
    for(const name of ['portal_api.js','portal_instruction_client.js']) await page.addScriptTag({path:path.join(portal,'static',name)});
    const readback = await page.evaluate(async () => {
      const {openHttpDocument} = await import('/transport.js');
      const {readerOperations} = await import('/reader_operations.js');
      const {translateSelection} = await import('/translation_client.js');
      const principal='alice', operations=readerOperations(principal,window.PortalToolClient);
      const opened = await openHttpDocument({paperId:'paper_example',principal,operations});
      const loaded = await opened.options.load();
      const tail = await loaded.pdfSource.read(65536,65540);
      const note = [{id:'NOTE0001',type:'note',comment:'sample',position:{pageIndex:0}}];
      let lost = false;
      try {await opened.persistence.save(note);} catch {lost = true;}
      await opened.persistence.save(note);
      const args = {selection:{text:'selected',document:opened.document},mode:'google',principal,operations};
      const result = await translateSelection({...args,operationId:'one',signal:new AbortController().signal});
      const abort = new AbortController();
      const pending = translateSelection({...args,operationId:'two',signal:abort.signal});
      setTimeout(()=>abort.abort(),60);
      let aborted = false;
      try {await pending;} catch (e) {aborted=e.name==='AbortError';}
      window.checkPrincipal = () => operations.read(opened.document).catch(e=>e.status);
      return {lost,tail:tail.length,revision:opened.persistence.snapshot().revision,text:result.text,aborted};
    });
    assert.deepEqual(readback,{lost:true,tail:4,revision:'1',text:'译文',aborted:true});
    assert.deepEqual(commits[0],commits[1]);
    assert.deepEqual(ranges,['bytes=0-65535','bytes=65536-65539']);
    assert.equal(calls.filter(n=>n==='GetPaperReaderTranslation').length,1);
    actor='bob';assert.equal(await page.evaluate(()=>window.checkPrincipal()),409);
    console.log(JSON.stringify({browser:browser.version(),calls,ranges,...readback}));
  } finally {await browser.close();}
})().catch(error=>{console.error(error);process.exitCode=1;});
