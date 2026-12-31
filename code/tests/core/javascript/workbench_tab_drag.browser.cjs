'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { chromium, webkit, firefox } = require("../../../management_portal/features/test_framework/tau_runtime/node_modules/playwright");
const { portalWorkbenchScripts, STATIC } = require('./portal_workbench_scripts.cjs');
const { nativeScript } = require('../../support/native_fixture_modules.cjs');
const { PORTAL_COMPONENTS_STYLES } = require('./portal_components_styles.cjs');
const { babelParse } = require('./babel_parse.cjs');

(async () => {
  for (const engine of [chromium, webkit, firefox]) await testEngine(engine);
})().catch(error => { console.error(error); process.exitCode = 1; });

async function testEngine(engine) {
  const browser = await engine.launch({ headless: true });
  try {
    const page = await browser.newPage({ viewport: { width: 1200, height: 900 } });
    const errors = [];
    page.on('pageerror', error => errors.push(String(error)));
    await page.route('**/*', route => route.request().url() === 'http://workbench.fixture/'
      ? route.fulfill({ contentType: 'text/html', body: '<!doctype html><body><main id="root" style="height:800px"><section id="nested" style="height:100%"></section></main></body>' })
      : route.abort());
    await page.goto('http://workbench.fixture/');
    for (const file of ['portal_design_system','portal_themes',...PORTAL_COMPONENTS_STYLES,'portal_workbench'])
      await page.addStyleTag({path:path.join(STATIC,file+'.css')});
    // Hold tab strips revealed so this test isolates native drag, not hover animation timing.
    const reveal = await page.addStyleTag({ content: ':root{--accent:#36c;--panel:#fff;--text:#123;--border:#ccc} .portalWorkbenchTabs{opacity:1!important;clip-path:none!important;pointer-events:auto!important;transform:translate(-50%,0)!important;transition:none!important}' });
    const state = fs.readFileSync(path.join(STATIC, 'portal_state.js'), 'utf8');
    const mod = babelParse(state, 'portal_state.js').program.body[0];
    await page.addScriptTag({ content: state.slice(mod.start, mod.end) });
    for (const file of ['portal_text.js', 'portal_ui.js', 'portal_ui_primitives.js', 'portal_editor_open_service.js',
      'portal_command_registry.js', 'portal_workbench_context.js', ...portalWorkbenchScripts()]) {
      await page.addScriptTag({ content: nativeScript(path.join(STATIC, file)) });
    }
    await page.evaluate(() => {
      PortalWorkbench.registerPanelPackage({ type: 'fixture-drag', version: 1,
        presentation: { title: 'Fixture', icon: 'panel' }, sizing: { minWidth: 100, minHeight: 100 },
        instances: 'multiple', capabilities: [], context: { channels: ['*'] }, persistence: { schemaVersion: 1 },
        behavior: { canHide: true, canCollapse: true, canMove: true, closable: false },
        create: options => { const element = options.source ? document.querySelector(options.source) : document.createElement('section');
          if (!options.source) element.textContent = 'Synthetic content'; return element; },
      });
      const { stack, split } = PortalWorkbench.model;
      const store = () => ({ read: () => ({}), replace: value => value });
      window.outer = PortalWorkbench.create({ id: 'outer', root: '#root', store: store(),
        initialEditors: [{ id: 'nested', type: 'fixture-drag', options: { source: '#nested' } }], defaultLayout: stack(['nested']) });
      window.inner = PortalWorkbench.create({ id: 'inner', root: '#nested', store: store(),
        initialEditors: ['a', 'b'].map(id => ({ id, title: id, type: 'fixture-drag' })),
        defaultLayout: split('vertical', [stack(['a']), stack(['b'])]) });
      window.beforeOuter = JSON.stringify(outer.getLayout());
      window.dragEvents = [];
      for (const name of ['dragstart', 'dragend', 'dragover', 'drop', 'blur']) window.addEventListener(name, event => {
        dragEvents.push({ name, target: event.target?.tagName, tab: event.target?.dataset?.portalWorkbenchTab,
          workbench: event.target?.closest?.('[data-portal-workbench-id]')?.dataset.portalWorkbenchId,
          types: event.dataTransfer ? Array.from(event.dataTransfer.types) : [] });
      }, true);
      document.querySelectorAll('.portalWorkbenchStack,.portalWorkbenchTabs').forEach(element => {
        for (const name of ['dragover', 'dragleave']) element.addEventListener(name, event => dragEvents.push({
          name: 'after-' + name, current: element.className, prevented: event.defaultPrevented,
          zone: element.dataset.portalWorkbenchDropZone, related: event.relatedTarget?.tagName,
        }));
      });
    });
    const a = page.locator('[data-portal-workbench-tab="a"]');
    const b = page.locator('[data-portal-workbench-tab="b"]');
    const source = await a.boundingBox();
    let target = await b.boundingBox();
    assert.ok(source && target);
    await page.mouse.move(source.x + 12, source.y + source.height / 2);
    await page.mouse.down();
    await page.mouse.move(source.x + 12, source.y + source.height + 25, { steps: 5 });
    target = await b.boundingBox();
    await page.mouse.move(target.x + 12, target.y + target.height / 2, { steps: 12 });
    await page.mouse.move(target.x + 18, target.y + target.height / 2);
    // Chromium first enters the child control, then delivers dragover on the next move.
    await page.mouse.move(target.x + 18, target.y + target.height / 2);
    console.log(JSON.stringify({ source, target, observed: await page.evaluate(() => ({ events: dragEvents.slice(-16), dragging: document.body.classList.contains('draggingWorkbenchTab') })) }));
    if (await page.locator('[data-portal-workbench-drop-zone]').count() !== 1) await page.screenshot({ path: '/tmp/workbench-drag-debug.png' });
    assert.equal(await page.locator('[data-portal-workbench-drop-zone]').count(), 1, 'native drag has one preview');
    await page.mouse.up();
    assert.deepEqual(await page.evaluate(() => ({
      overlays: document.querySelectorAll('[data-portal-workbench-drop-zone]').length,
      dragging: document.body.classList.contains('draggingWorkbenchTab'),
      sameStack: document.querySelector('[data-portal-workbench-tab="a"]').closest('.portalWorkbenchStack') === document.querySelector('[data-portal-workbench-tab="b"]').closest('.portalWorkbenchStack'),
      outerUnchanged: JSON.stringify(outer.getLayout()) === beforeOuter,
    })), { overlays: 0, dragging: false, sameStack: true, outerUnchanged: true });
    await page.evaluate(() => { inner.destroy(); outer.destroy(); });
    assert.deepEqual(errors, []);
    console.log(engine.name(), 'inner native drag committed, outer layout unchanged');
    await reveal.evaluate(node=>node.remove());
    await testDocuments(page, engine.name());
    await testParked(page, engine.name());
    assert.deepEqual(errors, []);
  } finally { await browser.close(); }
}

// Exercise both directions with native mouse events and actual child documents.
// WebKit also covers the portable path if a newer build gains moveBefore.
async function testDocuments(page, engine) {
  await page.evaluate(async portable => {
    if (portable) Object.defineProperty(Element.prototype, 'moveBefore', {value:undefined, configurable:true});
    document.documentElement.dataset.portalTheme = 'liquid-glass';
    const {stack, split} = PortalWorkbench.model;
    const store = {read:()=>({}), replace:value=>value};
    const editors = (...ids) => ids.map(id=>({id, type:'fixture-drag', title:id}));
    window.outer = PortalWorkbench.create({id:'documents', root:'#root', store,
      initialEditors:editors('doc','plain','child'),
      defaultLayout:split('horizontal',[stack(['doc']),stack(['plain']),stack(['child'])])});
    const panel = id => outer.descriptors.get(id).element;
    window.inner = PortalWorkbench.create({id:'embedded', root:panel('child'), store,
      initialEditors:editors('inside'), defaultLayout:stack(['inside'])});
    window.childLayout = JSON.stringify(inner.getLayout());
    window.failures = [];
    document.querySelector('#root').addEventListener('portal:workbench-layout-error', event=>failures.push(event.detail));
    window.reader = document.createElement('iframe');
    reader.style.cssText = 'width:100%;height:100%;border:none';
    const loaded = new Promise(resolve=>reader.onload=resolve);
    reader.srcdoc = '<input value="initial">';
    panel('doc').replaceChildren(reader);
    await loaded;
    window.originalDocument = reader.contentDocument;
    originalDocument.querySelector('input').value = 'unsaved draft';
    window.disconnections = 0;
    customElements.define('test-live-panel',class extends HTMLElement {
      disconnectedCallback() { window.disconnections++; }
      connectedMoveCallback() {}
    });
    const live = document.createElement('test-live-panel');
    live.attachShadow({mode:'open'}).innerHTML='<video></video>';
    panel('child').append(live);
  },engine === 'webkit');
  const tab = id => page.locator(`[data-portal-workbench-tab="${id}"]`);
  async function drag(source, target, xRatio, zone, owner) {
    const start = await tab(source).boundingBox();
    assert.ok(start,source);
    await page.mouse.move(start.x+10,start.y+1);
    assert.ok(await tab(source).evaluate(el=>{
      const rect = el.getBoundingClientRect();
      return el.contains(document.elementFromPoint(rect.x+10,rect.y+rect.height/2));
    }), engine+' tab revealed over '+source);
    const end = await target.boundingBox();
    assert.ok(end, source);
    const x = end.x + end.width*xRatio, y = end.y + end.height/2;
    await page.mouse.move(start.x+10,start.y+start.height/2);
    await page.mouse.down();
    await page.mouse.move(start.x+10,start.y+start.height+28,{steps:6});
    await page.mouse.move(x-3,y,{steps:12});
    await page.mouse.move(x,y);
    await page.mouse.move(x,y);
    const preview = await page.locator('[data-portal-workbench-drop-zone]').evaluateAll(nodes=>nodes.map(node=>[
      node.dataset.portalWorkbenchDropZone,
      node.querySelector(':scope > .portalWorkbenchTabs [data-portal-workbench-tab]').dataset.portalWorkbenchTab,
    ]));
    assert.deepEqual(preview, [[zone,owner]], engine+' '+source+' preview '+JSON.stringify(preview));
    const readerHit = await page.locator('iframe').evaluate(frame=>({
      visible: !!frame.getClientRects().length, pointer:getComputedStyle(frame).pointerEvents,
    }));
    if (readerHit.visible) assert.equal(readerHit.pointer,'none');
    await page.mouse.up();
    await page.evaluate(()=>new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(()=>resolve()))));
    const state = await page.evaluate(()=>({
      draft:reader.contentDocument?.querySelector('input')?.value,
      same:reader.contentDocument === originalDocument,
      nested:JSON.stringify(inner.getLayout()) === childLayout, disconnections, failures,
      dragging:document.body.classList.contains('draggingWorkbenchTab'),
      previews:document.querySelectorAll('[data-portal-workbench-drop-zone]').length,
      interactive:getComputedStyle(reader).pointerEvents !== 'none',
    }));
    assert.deepEqual(state,{draft:'unsaved draft',same:true,nested:true,disconnections:0,failures:[],
      dragging:false,previews:0,interactive:true},engine+' '+source+': '+JSON.stringify(state));
  }
  const panel = id=>page.locator(`[data-portal-workbench-panel="${id}"]`);
  const groups = () => page.evaluate(()=> {
    const layout = outer.getLayout();
    return (layout.type==='stack'?[layout]:layout.children).map(stack=>stack.children.map(child=>child.panelId));
  });
  await drag('plain',page.locator('iframe'),0.5,'center','doc');
  assert.deepEqual(await groups(),[['doc','plain'],['child']]);
  assert.equal(await page.locator('iframe').isVisible(),false);
  await drag('doc',panel('plain'),0.95,'right','doc');
  assert.deepEqual(await groups(),[['plain'],['doc'],['child']]);
  const box = await page.locator('iframe').boundingBox();
  const slot = await page.locator('[data-portal-workbench-panel-slot="doc"]').boundingBox();
  assert.ok(box && slot && Math.abs(box.x-slot.x)<2 && Math.abs(box.width-slot.width)<2, JSON.stringify({box,slot}));
  const handle = page.locator('#root > .portalWorkbenchStage > .portalWorkbenchCanvas > .portalWorkbenchSplit > .portalWorkbenchSplitHandle').first();
  const handleBox = await handle.boundingBox();
  await page.mouse.move(handleBox.x+3,handleBox.y+80);
  // Focus the divider with a separate click after the native drag session.
  await page.mouse.click(handleBox.x+3,handleBox.y+80);
  await page.mouse.down();
  await page.mouse.move(handleBox.x+48,handleBox.y+80,{steps:5});
  assert.equal(await page.locator('iframe').evaluate(frame=>getComputedStyle(frame).pointerEvents),'none');
  await page.mouse.up();
  await page.waitForFunction(()=>{
    const slot=document.querySelector('[data-portal-workbench-panel-slot="doc"]').getBoundingClientRect();
    const doc=reader.getBoundingClientRect();
    return Math.abs(slot.x-doc.x)<2 && Math.abs(slot.width-doc.width)<2;
  },null,{timeout:2500});
  assert.ok((await page.locator('iframe').boundingBox()).x > box.x+20);
  assert.equal(await page.locator('iframe').evaluate(frame=>getComputedStyle(frame).pointerEvents),'auto');
  await drag('doc',panel('plain'),0.5,'center','plain');
  assert.deepEqual(await groups(),[['plain','doc'],['child']]);
  await drag('plain',panel('inside'),0.5,'center','child');
  assert.deepEqual(await groups(),[['doc'],['child','plain']]);
  await drag('child',page.locator('iframe'),0.5,'center','doc');
  assert.deepEqual(await groups(),[['doc','child'],['plain']]);
  await page.evaluate(()=>{outer.hidePanel('child');outer.showPanel('child');outer.focusPanel('doc');});
  await page.waitForFunction(()=>reader.offsetWidth>0,null,{timeout:2500});
  assert.deepEqual(await page.evaluate(()=>[
    originalDocument===reader.contentDocument,originalDocument.querySelector('input').value,
    document.querySelectorAll('[data-portal-workbench-panel-frame="child"]').length,
    disconnections,failures,
  ]),[true,'unsaved draft',1,0,[]]);
  await page.evaluate(()=>{inner.destroy();outer.destroy();});
  console.log(engine, 'bidirectional iframe and nested drops, document, draft, custom element and flat edges preserved');
}

async function testParked(page, engine) {
  const result = await page.evaluate(async () => {
    const {stack,split}=PortalWorkbench.model;
    const wb=PortalWorkbench.create({id:'parking',root:'#root',
      initialEditors:['first','later'].map(id=>({id, type:'fixture-drag', title:id})),
      defaultLayout:stack(['first','later']),store:{read:()=>({}),replace:value=>value}});
    const root=document.querySelector('#root');
    const failures=[];
    root.addEventListener('portal:workbench-layout-error',e=>failures.push(e.detail.code));
    function embed(id) {
      const frame=document.createElement('iframe');
      frame.style.cssText='height:100%;width:100%;border:none';
      wb.descriptors.get(id).element.replaceChildren(frame);
      frame.contentDocument.body.innerHTML='<input>';
      frame.contentDocument.querySelector('input').value=id;
      return {id, frame, doc:frame.contentDocument};
    }
    const first=embed('first');
    wb.hidePanel('later');
    const later=embed('later');
    const opened=wb.showPanel('later');
    root.style.transformOrigin='0 0';
    root.style.transform='scale(.8)';
    const applied=wb.applyWorkspace({layout:split('horizontal',[stack(['later']),stack(['first'])]),hidden:[]});
    await new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve)));
    const errors=[later,first].map(({id, frame})=>{
      const rect=frame.getBoundingClientRect();
      const slot=root.querySelector('[data-portal-workbench-panel-slot="'+id+'"]')?.getBoundingClientRect();
      return slot ? Math.max(...['x','y','width','height'].map(axis=>Math.abs(rect[axis]-slot[axis]))) : null;
    });
    const documents=[first,later].map(({frame,doc})=>doc===frame.contentDocument && doc.querySelector('input').value);
    wb.destroy();
    root.style.transform='';
    return {opened,applied,failures,documents,errors};
  });
  console.log(engine,'compatibility',JSON.stringify(result));
  assert.equal(result.opened,true);
  assert.equal(result.applied,true);
  assert.deepEqual(result.failures,[]);
  assert.deepEqual(result.documents,['first','later']);
  assert.ok(result.errors.every(value=>value!==null && value<2));
}
