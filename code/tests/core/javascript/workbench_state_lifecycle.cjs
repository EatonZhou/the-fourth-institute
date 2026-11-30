'use strict';
const assert = require('node:assert/strict');
const test = require('node:test');
const {createHarness, plain} = require('./workbench_visibility_state.cjs');

// Stable case test_59d180cc7313: exercise the actual controller and its DOM
// instead of extracting nested factory declarations from generated scripts.
test('hiding and reopening a split Panel preserves its prior ratio', async () => {
  const harness = createHarness();
  const {window} = harness;
  try {
    window.PortalWorkbench.registerPanelPackage({
      type:'ratio-fixture',version:1,instances:'multiple',capabilities:[],
      presentation:{title:'Ratio',icon:'panel'},sizing:{minWidth:100,minHeight:100},
      behavior:{canHide:true,canCollapse:true,canMove:true,closable:true},
      context:{channels:['*']},persistence:{schemaVersion:1},
      create:()=>window.document.createElement('section'),
    });
    const {split,stack}=window.PortalWorkbench.model;
    const controller=harness.create({id:'ratioFixture',label:'ratio fixture',
      initialEditors:['navigation','canvas','preview'].map(id=>({id,type:'ratio-fixture',title:id})),
      defaultLayout:split('horizontal',[stack(['navigation']),stack(['canvas']),stack(['preview'])],[1,2,1]),
      store:window.PortalWorkbench.storage.createMemoryStore(),
    });
    await harness.settle();
    assert.equal(await controller.applyWorkspace({layout:split('horizontal',[stack(['navigation']),stack(['canvas'])],[2,5]),hidden:['preview']}),true);
    assert.equal(await controller.hidePanel('navigation'),true);
    const hidden=plain(controller.getState());
    assert.deepEqual(hidden.hidden.sort(),['navigation','preview']);
    assert.equal(hidden.layout.type,'stack');
    assert.deepEqual(hidden.layout.children.map(panel=>panel.panelId),['canvas']);
    assert.equal(await controller.showPanel('navigation'),true);
    const restored=plain(controller.getState());
    assert.equal(restored.layout.type,'split');assert.equal(restored.layout.orientation,'horizontal');
    assert.deepEqual(restored.layout.weights,[2,5]);
    assert.deepEqual(restored.layout.children.map(group=>group.children.map(panel=>panel.panelId)),[['navigation'],['canvas']]);
    assert.deepEqual(restored.hidden,['preview']);
  } finally { await harness.cleanup(); }
});
