'use strict';
const { isStaticPath, staticPath: fixtureStaticPath } = require("../../../support/frontend_fixture_paths.cjs");

const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const http = require('node:http');
const repo = path.resolve(__dirname, "../../../..");
const staticRoot = path.resolve(__dirname, "../../../../management_portal/static");
const playwright = require(path.resolve(__dirname, "../../../../management_portal/features/test_framework/tau_runtime/node_modules/playwright"));
const { portalWorkbenchScripts } = require("../../../core/javascript/portal_workbench_scripts.cjs");
const { portalWorkspaceSurfaceScripts } = require("../../../core/javascript/portal_workspace_surface_scripts.cjs");
const { chatWorkspaceScripts } = require("../../../core/javascript/chat_workspace_modules.cjs");
const { pageScript } = require("../../../core/javascript/chat_workspace_bundle.cjs");
const routes = JSON.parse(fs.readFileSync(0, 'utf8')).routeScript;
const scripts = ['portal_state.js', 'portal_page_state.js', 'portal_text.js', 'portal_i18n.js',
  'portal_refresh_coordinator.js', 'portal_ui_primitives.js', 'portal_ui.js', 'portal_overlay.js', 'portal_resource_chips.js', 'portal_file_links.js',
  'portal_image_editor.js', 'portal_editor_open_service.js', 'portal_command_registry.js',
  'portal_workbench_context.js', ...portalWorkbenchScripts(), ...portalWorkspaceSurfaceScripts(),
  'portal_preview_contract.js', 'portal_preview_runtime.js', 'portal_pdf_preview.js', 'portal_preview_renderers.js',
  'portal_resident_service.mjs', 'portal_resident_runtime_controller.js', 'resident_protocol.js',
  ...chatWorkspaceScripts(), 'markdown.js', 'portal_document_statistics.mjs', 'vendor/monaco/vs/loader.js', 'portal_code_editor.mjs',
  'portal_source_editor_panel.js', 'portal_repository_panels.js', 'repo_workspace_development.js'];
const styles = ['portal_components.css', 'portal_components_markdown.css', 'portal_components_chat_frame.css',
  'portal_components_messages.css', 'portal_components_composer.css', 'portal_components_queue.css',
  'portal_components_resource_chips.css', 'portal_workbench.css', 'portal_source_editor_panel.css',
  'portal_repository_panels.css', 'repo_workspace_development.css', 'portal_design_system.css', 'portal_themes.css'];
const html = `<!doctype html><html><head><meta charset="utf-8">${styles.map(n=>`<link rel="stylesheet" href="/static/${n}">`).join('')}</head><body>
  <main id="host"></main><script src="/routes.js"></script>${scripts.map(n=>`<script src="/static/${n}"></script>`).join('')}</body></html>`;
(async () => {
  const server = http.createServer((req,res) => {
    const url = new URL(req.url,'http://fixture');
    if (url.pathname === '/fixture.pdf') { res.setHeader('Content-Type','application/pdf'); return res.end(fs.readFileSync(path.resolve(__dirname, "../../../fixtures/paper-synthetic-means.pdf"))); }
    if (url.pathname === '/') { res.setHeader('Content-Type','text/html'); return res.end(html); }
    if (url.pathname === '/routes.js') { res.setHeader('Content-Type','text/javascript'); return res.end(routes); }
    if (url.pathname === '/api/agent-workbench/link-file-raw') {
      res.setHeader('Content-Type', 'image/png');
      return res.end(Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jRZkAAAAASUVORK5CYII=', 'base64'));
    }
    const file = fixtureStaticPath('.' + url.pathname.replace(/^\/static/, ''));
    if (!url.pathname.startsWith('/static/') || !isStaticPath(file)) { res.writeHead(404); return res.end(); }
    // Native entries run as classic bundles, keeping the page's script order.
    try { res.setHeader('Content-Type',file.endsWith('.css')?'text/css':'text/javascript');
      res.end(file.endsWith('.mjs') ? pageScript(url.pathname.slice('/static/'.length)) : fs.readFileSync(file)); }
    catch { res.writeHead(404); res.end(); }
  });
  await new Promise(resolve=>server.listen(0,'127.0.0.1',resolve));
  let browser;
  try {
    browser = await playwright.chromium.launch({headless:true});
    const page = await browser.newPage({viewport:{width:1800,height:1000}});
    page.setDefaultTimeout(10000);
    const errors=[]; page.on('pageerror',error=>errors.push(error.message));
    const origin=`http://127.0.0.1:${server.address().port}`;
    await page.route('**/*', route=>route.request().url().startsWith(origin+'/')?route.continue():route.abort());
    await page.goto(origin);
    await page.evaluate(async () => {
      window.notices=[]; window.writes=[];
      const monaco = await PortalCodeEditor.loadMonaco(), create = monaco.editor.create.bind(monaco.editor);
      window.editors=[];
      monaco.editor.create=(...args)=>{const editor=create(...args);editors.push(editor);return editor;};
      window.PortalIdentity={username:()=> 'repo-development-fixture'};
      window.files={ 'main.js':{path:'main.js',content:'const value = 1;\n',hash:'v1',editable:true},
        'README.md':{path:'README.md',content:'# Example\n\n![diagram](fig.png)',hash:'md1',editable:true},
        'main.tex':{path:'main.tex',content:'\\documentclass{article}\n',hash:'tex1',editable:true} };
      window.chatCalls = [];
      const runInstruction = async (name, args) => {
        chatCalls.push({ name, args });
        if (name !== 'GetKnowledgeChat') throw new Error(name);
        return {binding_state: window.allowSend ? 'bound' : 'unbound', resident_id: window.allowSend ? 'resident_fixture' : '',
          chat_workspace:{schema:'portal.chat_workspace.v3',
          target:{kind:'knowledge_item',id:'repo_123456789abc'},header:{title:'Repo chat'},messages:[],
          composer:{can_send:true,history_scope:'repo-fixture'}}};
      };
      const writeInstruction = async (name, args) => {
        chatCalls.push({ name, args });
        if (!window.allowSend || name !== 'PrepareKnowledgeChat') throw new Error('Unexpected chat preparation');
        return { resident_id: 'resident_fixture' };
      };
      window.navigationReads = [];
      const readRepo=async (name, {path:file})=>{
          if (['ListRepoTree', 'SearchRepoFiles', 'GetRepoWorkspace'].includes(name)) navigationReads.push(name);
          if (name === 'ReadRepoFile') { if (!files[file]) throw new Error('Missing file'); return {...files[file]}; }
          if (name === 'ListRepoTree') return {id:'repo_123456789abc',path:'',entries:Object.values(files).map(f=>({name:f.path,path:f.path,kind:'file'}))};
          if (name === 'SearchRepoFiles') return {results:Object.values(files).map(f=>({path:f.path,name:f.path}))};
          if (name === 'GetRepoLatexBuild') return {status:'idle',pdf_available:false};
          if (name === 'GetRepoDiff') return {path:file,diff:'diff --git a/main.js b/main.js\n--- a/main.js\n+++ b/main.js\n@@ -1 +1 @@\n-const value = 0;\n+const value = 1;\n'};
          if (name === 'GetRepoWorkspace') return window.overview;
          throw new Error('Unexpected repo read '+name);
      };
      const writeRepo=async (name,data)=>{
          writes.push({name,data});
          if (name === 'WriteRepoFile') {
            const f=files[data.path]; if(f.hash!==data.expected_hash) throw Object.assign(new Error('conflict'),{status:409});
            Object.assign(f,{content:data.content,hash:f.hash+'x'}); return {...f};
          }
          if (name === 'CompileRepoLatex') {
            if (window.compileFailure) throw Object.assign(new Error('compile failed'),{status:422,details:{report:{status:'error',log:'fixture compile diagnostic',pdf_available:true,pdf_url:'/fixture.pdf'}}});
            return {status:'success',log:'fixture compile finished',compiled_at:String(writes.length),pdf_available:true,pdf_url:'/fixture.pdf'};
          }
          throw new Error('Unexpected repo write '+name);
      };
      window.overview={id:'repo_123456789abc',checkout_path:'/fixture/repo',current_branch:'main',
        capabilities:{git:true,write_files:true,search_files:true},status:{changes:[{path:'main.js',status:' M',worktree:'M'}]}};
      window.options={root:document.getElementById('host'),repoId:overview.id,overview,runInstruction,writeInstruction,readRepo,writeRepo,
        onError:e=>notices.push(e.message||String(e)),renderMarkdown:(content,path)=>MD.render(content,{basePath:path,repoId:overview.id})};
      options.root.hidden = true;
      window.session=PortalRepoDevelopment.mount(options);
    });
    assert.deepEqual(await page.evaluate(() => [navigationReads, chatCalls]), [[], []], 'hidden mount waits for presentation');
    await page.evaluate(() => { options.root.hidden = false; });
    await page.waitForFunction(() => chatCalls.some(call => call.name === 'GetKnowledgeChat'));
    await page.evaluate(()=>session.openFile('main.js'));
    await page.waitForSelector('.monaco-editor');
    assert.deepEqual(await page.evaluate(async () => {
      const panel = id => session.workbench.getPanel(id);
      await panel('search').restore({query:'main'});
      await panel('git').restore({scrollTop:42});
      await session.refresh();
      return [navigationReads.includes('ListRepoTree'), navigationReads.filter(name => name !== 'ListRepoTree'),
        panel('git').snapshot().scrollTop, panel('search').snapshot().query];
    }), [true, [], 42, 'main'], 'inactive navigation tabs restore state without fetching');
    const rail = await page.locator('.repoDevelopmentTools').boundingBox();
    const workbench = await page.locator('.repoDevelopmentWorkbench').boundingBox();
    assert.ok(rail.width <= 60 && rail.x + rail.width <= workbench.x + 1, 'tools form a narrow left activity rail');
    assert.ok(Math.abs(rail.y - workbench.y) < 2, 'tools consume no row above the editing area');
    assert.ok(workbench.height >= 900, 'workbench uses available viewport height');
    // A narrow navigation stack retains its width, selected tool and live
    // editor when toggled. Chat/inputs and detached Repo sessions own no B key.
    const sidebar = page.locator('.portalRepositoryPanel-files');
    const firstHandle = page.locator('.portalWorkbenchSplitHandle').first();
    const handleBox = await firstHandle.boundingBox();
    await page.mouse.move(handleBox.x + handleBox.width / 2, handleBox.y + 100);
    await page.mouse.down();
    await page.mouse.move(workbench.x + 40, handleBox.y + 100, {steps: 8});
    await page.mouse.up();
    const narrowed = await sidebar.boundingBox();
    assert.ok(narrowed.width >= 138 && narrowed.width <= 144, `navigation minimum: ${narrowed.width}`);
    const layoutBeforeToggle = await page.evaluate(() => session.workbench.getLayout());
    const sourceBeforeToggle = await page.locator('.monaco-editor:visible').first().boundingBox();
    await page.evaluate(() => editors[0].focus());
    await page.keyboard.press('Control+b');
    await page.waitForFunction(() => session.workbench.isPanelCollapsed('files'));
    assert.equal(await sidebar.isVisible(), false, 'navigation collapses entirely into the activity rail');
    await page.waitForFunction(width => document.querySelector('.monaco-editor').getBoundingClientRect().width > width + 50, sourceBeforeToggle.width);
    const sourceHidden = await page.locator('.monaco-editor:visible').first().boundingBox();
    assert.ok(sourceHidden.width > sourceBeforeToggle.width + 50, 'hiding navigation gives the editor more room');
    assert.deepEqual(await page.evaluate(() => session.workbench.getLayout()), layoutBeforeToggle, 'collapse retains layout and widths');
    await page.keyboard.press('Meta+b');
    await page.waitForFunction(() => !session.workbench.isPanelCollapsed('files'));
    assert.ok(Math.abs((await sidebar.boundingBox()).width - narrowed.width) < 2, 'restore retains the dragged width');
    assert.equal(await page.evaluate(() => editors[0].hasTextFocus()), true, 'editor focus survives both toggles');
    await page.locator('[data-activity-view="search"]').click();
    assert.equal(await page.evaluate(() => navigationReads.filter(name => name === 'SearchRepoFiles').length), 1);
    const search = page.locator('.repositorySearchForm input');
    await search.fill('main');
    await page.keyboard.press('Control+b');
    assert.equal(await page.evaluate(() => session.workbench.isPanelCollapsed('search')), false, 'search input keeps its shortcuts');
    await page.evaluate(() => editors[0].focus());
    await page.keyboard.press('Control+b');
    await page.waitForFunction(() => session.workbench.isPanelCollapsed('search'));
    await page.keyboard.press('Control+b');
    await page.waitForFunction(() => !session.workbench.isPanelCollapsed('search'));
    assert.equal(await search.inputValue(), 'main', 'search draft and selected navigation tab survive');
    await page.evaluate(() => session.workbench.getPanel('chat').workspace.focusComposer());
    await page.keyboard.press('Control+b');
    assert.equal(await page.evaluate(() => session.workbench.isPanelCollapsed('search')), false, 'chat retains formatting shortcut');
    await page.evaluate(() => { document.getElementById('host').hidden = true; document.activeElement?.blur(); });
    await page.keyboard.press('Control+b');
    assert.equal(await page.evaluate(() => session.workbench.isPanelCollapsed('search')), false, 'inactive Repo does not consume shortcut');
    await page.evaluate(() => { document.getElementById('host').hidden = false; });
    await page.locator('[data-activity-view="files"]').click();
    await page.locator('[data-activity-view="files"]').click();
    assert.equal(await sidebar.isVisible(), false, 'active navigation icon also hides the sidebar');
    const [before, treeReads] = await page.evaluate(async () => {
      const count = () => navigationReads.filter(name => name === 'ListRepoTree').length;
      const initial = count();
      await session.refresh();
      await session.refresh();
      return [initial, count()];
    });
    assert.equal(treeReads, before, 'collapsed tree defers refresh');
    await page.locator('[data-activity-view="files"]').click();
    assert.equal(await sidebar.isVisible(), true, 'activity rail restores navigation');
    assert.equal(await page.evaluate(() => navigationReads.filter(name => name === 'ListRepoTree').length), treeReads + 1);
    if (process.env.REPO_SIDEBAR_EVIDENCE) {
      fs.mkdirSync(process.env.REPO_SIDEBAR_EVIDENCE, {recursive: true});
      await page.screenshot({path: path.join(process.env.REPO_SIDEBAR_EVIDENCE, 'narrow-sidebar.png')});
      fs.writeFileSync(path.join(process.env.REPO_SIDEBAR_EVIDENCE, 'measurements.json'), JSON.stringify({narrowed, sourceBeforeToggle, sourceHidden}, null, 2));
    }
    await page.getByRole('button',{name:'刷新文件状态',exact:true}).click();
    const value=await page.evaluate(()=>session.workbench.getPanel('source').activeDocument().content);
    assert.match(value,/const value = 1/);
    await page.evaluate(()=>session.openFile('README.md'));
    await page.locator('[data-activity-view="preview"]').click();
    await page.waitForSelector('.markdownBody h1');
    assert.equal(await page.locator('.markdownBody h1').textContent(),'Example');
    assert.equal(await page.evaluate(()=>writes.length),0,'preview must not write or compile');
    // Explicit selection action remains available, without using the file shortcut.
    await page.evaluate(()=>session.workbench.getPanel('chat').workspace.setDraftText('请解释这段代码'));
    await page.evaluate(async()=>{session.workbench.focusPanel('source');await session.workbench.getPanel('source').openFile('main.js',{selection:{startLineNumber:1,startColumn:1,endLineNumber:1,endColumn:16}});});
    await page.getByRole('button',{name:'选区加入聊天',exact:true}).click();
    await page.waitForFunction(()=>session.workbench.getPanel('chat').workspace.payload().text.includes('const value'));
    const refs=await page.evaluate(()=>session.workbench.getPanel('chat').workspace.payload().text);
    assert.match(refs,/repo_123456789abc/); assert.match(refs,/main.js/); assert.match(refs,/start_line/);
    assert.match(refs,/请解释这段代码/);
    assert.equal(await page.evaluate(()=>writes.length),0,'shortcut only adds a reference');
    assert.equal(await page.evaluate(()=>session.workbench.getPanel('chat').workspace.element('input')===document.activeElement),true,'shortcut focuses the composer');
    // A live dirty editor survives a host tab switch and an external modification.
    await page.evaluate(async()=>{await session.openFile('main.js');session.workbench.focusPanel('source');});
    await page.locator('.monaco-editor:visible').first().click();
    await page.keyboard.press('Control+End'); await page.keyboard.type('// local draft');
    assert.equal(await page.evaluate(()=>session.hasDirty()),true);
    // Mouse selection auto-adds once on release, keeps focus and replaces only
    // the preceding automatic reference. Explicitly added references stay pinned.
    const drag = async (start, end) => {
      await page.evaluate(async()=>{
        editors[0].revealLine(1, monaco.editor.ScrollType.Immediate);
        await new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve)));
      });
      const points=await page.evaluate(([start,end])=>{
        const editor=editors[0],box=editor.getDomNode().getBoundingClientRect();
        return [start,end].map(column=>{const p=editor.getScrolledVisiblePosition({lineNumber:1,column});return{x:box.left+p.left,y:box.top+p.top+p.height/2};});
      },[start,end]);
      await page.evaluate(points=>{
        window.dragEvidence={points,hits:points.map(p=>document.elementFromPoint(p.x,p.y)?.outerHTML.slice(0,160)),events:[]};
        editors[0].onDidChangeCursorSelection(event=>dragEvidence.events.push({source:event.source,selection:event.selection}));
        for(const name of ['pointerdown','mousedown','mouseup'])window.addEventListener(name,event=>dragEvidence.events.push({name,buttons:event.buttons,target:event.target.className}),true);
      },points);
      const target = await page.evaluate(p=>{
        const t=editors[0].getTargetAtClientPoint(p.x,p.y);return {type:t?.type,position:t?.position};
      }, points[0]);
      assert.equal(target.type, 6, JSON.stringify({target,points}));
      await page.mouse.move(points[0].x+1,points[0].y);await page.mouse.down();
      await page.mouse.move(points[1].x,points[1].y,{steps:8});await page.mouse.up();
    };
    await drag(1,6);
    await page.waitForFunction(()=>session.workbench.getPanel('chat').workspace.attachments().length===2).catch(async error=>{
      console.error('automatic reference', JSON.stringify(await page.evaluate(()=>({notices,dragEvidence,selection:session.workbench.getPanel('source').activeDocument().selection,
        editors:editors.map(e=>({value:e.getValue().slice(0,60),position:e.getPosition(),focus:e.hasTextFocus()})),attachmentCount:session.workbench.getPanel('chat').workspace.attachments().length}))));
      throw error;
    });
    assert.equal(await page.evaluate(()=>editors[0].hasTextFocus()),true,'automatic context never steals focus');
    await drag(7,12);
    await page.waitForFunction(()=>session.workbench.getPanel('chat').workspace.attachments().some(a=>JSON.parse(a.reference_text).file.selection?.text==='value'));
    assert.equal(await page.evaluate(()=>session.workbench.getPanel('chat').workspace.attachments().length),2,'automatic reference replaces the old one');
    assert.equal(await page.evaluate(()=>editors[0].hasTextFocus()),true);
    await page.keyboard.press('Control+Alt+Enter');
    await page.waitForFunction(()=>session.workbench.getPanel('chat').workspace.attachments().length===3);
    const wholeFile=await page.evaluate(()=>JSON.parse(session.workbench.getPanel('chat').workspace.attachments().at(-1).reference_text).file);
    assert.equal(wholeFile.path,'main.js');assert.equal(wholeFile.dirty,true);assert.equal(wholeFile.hash,'v1');
    assert.match(wholeFile.content,/local draft/);assert.equal(wholeFile.selection,null);
    const fileReference=await page.evaluate(()=>{
      const workspace=session.workbench.getPanel('chat').workspace;
      const item=workspace.attachments().at(-1);
      const token=workspace.element('input').querySelector(`[data-portal-composer-attachment-token="${CSS.escape(item.id)}"]`);
      return {label:token.textContent,title:token.title,payload:workspace.payload().text,
        editorContent:session.workbench.getPanel('source').activeDocument().content};
    });
    assert.equal(fileReference.label,'main.js','whole-file chip must not claim to reference only L1');
    assert.equal(fileReference.title,'repo_123456789abc/file/main.js');
    assert.equal(wholeFile.content,fileReference.editorContent,'the complete unsaved buffer is referenced');
    assert.match(fileReference.payload,/\[引用: repo_123456789abc\/file\/main\.js\]/);
    assert.match(fileReference.payload,/\[引用: repo_123456789abc\/file\/main\.js#L1\]/,
      'the separate line selection keeps its line range');
    assert.match(await page.evaluate(()=>session.workbench.getPanel('chat').workspace.payload().text),/请解释这段代码/);
    assert.equal(await page.evaluate(()=>writes.length),0,'auto selection and file shortcut do not send or save');
    await page.evaluate(()=>{window.retained=session.workbench.getPanel('source');document.getElementById('host').replaceChildren();});
    await page.evaluate(()=>{PortalRepoDevelopment.mount(options); files['main.js']={...files['main.js'],content:'const remote = 2;\n',hash:'v2'};});
    await page.evaluate(()=>session.workbench.getPanel('source').refresh());
    assert.equal(await page.evaluate(()=>session.workbench.getPanel('source')===retained),true);
    assert.match(await page.evaluate(()=>retained.activeDocument().content),/local draft/);
    assert.equal(await page.evaluate(()=>writes.length),0);
    // Conflict comparison is explicit; accepting disk restores clean source.
    await page.evaluate(()=>retained.showDiff('main.js'));
    await page.locator('[data-source-action="use-disk"]').click();
    assert.equal(await page.evaluate(()=>session.hasDirty()),false);
    assert.equal(await page.evaluate(() => navigationReads.includes('GetRepoWorkspace')), false, 'saving never loads a hidden Git panel');
    await page.locator('[data-activity-view="git"]').click();
    await page.locator('[data-repository-diff="main.js"]').click();
    assert.equal(await page.evaluate(() => navigationReads.filter(name => name === 'GetRepoWorkspace').length), 1);
    await page.waitForSelector('.portalSourceEditorComparison');
    assert.match(await page.locator('.portalSourceEditorComparison').innerText(),/main.js/);
    await page.locator('[data-source-action="close-diff"]').click();
    // Draft LaTeX changes are saved by the compilation action, not by previewing.
    await page.evaluate(async()=>{await session.openFile('main.tex');session.workbench.focusPanel('preview');await session.workbench.getPanel('preview').setDocument(session.workbench.getPanel('source').activeDocument());});
    assert.equal(await page.evaluate(()=>writes.length),0);
    // Compile saves pending edits first and renders the real PDF via the shared viewer.
    await page.evaluate(()=>session.workbench.focusPanel('source'));
    await page.locator('.monaco-editor:visible').first().click();
    await page.keyboard.press('Control+End'); await page.keyboard.type('% edited');
    await page.locator('[data-activity-view="preview"]').click();
    await page.evaluate(()=>session.workbench.getPanel('preview').compile());
    await page.waitForSelector('.portalRepositoryPanel-preview canvas');
    assert.deepEqual(await page.evaluate(()=>writes.map(w=>w.name)),['WriteRepoFile','CompileRepoLatex']);
    assert.equal(await page.evaluate(()=>session.hasDirty()),false);
    assert.ok((await page.locator('.repositoryPdfHost').boundingBox()).height > 400,
      'PDF preview occupies the remaining viewport rather than collapsing inside the flex host');
    if (process.env.REPO_DEVELOPMENT_EVIDENCE) await page.screenshot({path:process.env.REPO_DEVELOPMENT_EVIDENCE,fullPage:true});
    await page.evaluate(async()=>{window.compileFailure=true; await session.workbench.getPanel('preview').compile();});
    assert.match(await page.locator('.repositoryCompileLog').innerText(),/fixture compile diagnostic/);
    assert.ok(await page.locator('.portalRepositoryPanel-preview canvas').first().isVisible(),'compile errors retain the last PDF');
    // The compile error is expected and surfaced once; no other integration errors.
    assert.equal(await page.evaluate(()=>notices.length),1);
    await page.evaluate(()=>notices.length=0);
    assert.deepEqual(errors,[]);
    assert.deepEqual(await page.evaluate(()=>notices),[]);
    // Send through the real Resident panel using isolated transport, then render
    // an image-bearing reply via the same callback that failed on the Repo page.
    await page.evaluate(async()=>{
      window.allowSend=true;window.sent=[];
      const snapshot={messages:[],controls:{can_send:true},queue:{items:[]}};
      const detail={resident:{resident_id:'resident_fixture',backend:'codex'},
        chat_workspace:{schema:'portal.chat_workspace.v3',target:{kind:'resident',id:'resident_fixture'},
          header:{title:'Fixture chat'},messages:[],composer:{can_send:true}}};
      window.PortalResidentProjection={load:async()=>detail,subscribe:()=>()=>{}};
      window.PortalResidentRuntimeController=PortalResidentRuntimeController.create({service:{
        projection:async()=>detail,runtimeSettings:async()=>({settings:{}}),runtimeCatalog:async()=>({}),
        observeSessionRestart:()=>()=>{},sessionRestartOptions:async()=>({})}});
      window.PortalInstructionClient={execute:async instruction=>{
        if(instruction==='ListResidentInputHistory')return{entries:[]};throw new Error(instruction);}};
      window.PortalResidentProtocol={...PortalResidentProtocol,
        acquire:()=>({load:async()=>snapshot,snapshot:()=>snapshot,destroy(){}}),
        sendInput:async(body,options)=>{await options.prepare(body,snapshot);sent.push(body);return{message_id:body.message.message_id};}};
      const chat=session.workbench.getPanel('chat');session.workbench.focusPanel('chat');
      await chat.send();
      chat.workspace.setMessages([{id:'reply',role:'assistant',content:'已收到\n\n[image: /fixture/result.png]'}]);
    });
    assert.equal(await page.evaluate(()=>sent.length),1);
    const calls = await page.evaluate(async () => {
      const chat = session.workbench.getPanel('chat');
      await chat.options.resolveBeforeSettings({ kb_id: overview.id, project_id: 'project_fixture' });
      return chatCalls;
    });
    assert.ok(calls.some(call => call.name === 'PrepareKnowledgeChat' && call.args.purpose === 'send' && call.args.message));
    assert.deepEqual(calls.slice(-2), [
      {name:'PrepareKnowledgeChat', args:{kb_id:'repo_123456789abc', project_id:'project_fixture', purpose:'settings'}},
      {name:'GetKnowledgeChat', args:{kb_id:'repo_123456789abc', project_id:'project_fixture'}},
    ]);
    await page.waitForFunction(()=>[...document.querySelectorAll('.repoDevelopment img')].some(img=>img.src.includes('link-file-raw')&&img.naturalWidth>0));
    assert.deepEqual(errors,[]);assert.deepEqual(await page.evaluate(()=>notices),[]);
    console.log('Repo Workbench/editor/Markdown/PDF/Chat composition, selection reference, conflict/Git diff and save-before-compile passed');
  } finally {await browser?.close();await new Promise(resolve=>server.close(resolve));}
})().catch(error=>{console.error(error);process.exitCode=1;});
