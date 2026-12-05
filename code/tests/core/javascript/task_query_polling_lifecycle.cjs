const {fixtureScript} = require('../../support/native_fixture_modules.cjs');
const { staticPath: fixtureStaticPath } = require("../../support/frontend_fixture_paths.cjs");
const assert = require('node:assert/strict');
const fs = require('node:fs');
const { SourceTextModule } = require('node:vm');
const path = require('node:path');
const {JSDOM} = require('jsdom');
const tick = async () => { for (let i=0;i<4;i++) await new Promise(setImmediate); };
function deferred() {
  let resolve, reject;
  const promise = new Promise((yes, no) => { resolve = yes; reject = no; });
  return {promise, resolve, reject};
}
const code = path.resolve(__dirname, '../../../management_portal/static');

async function check(name) {
  const dom = new JSDOM('<main id="root"></main><div id="paperModal"><form id="paperForm"><input name="title"><input name="registration_upload_id"></form><p id="paperRegisterUploadStatus"></p><button id="paperRegisterUploadBtn"></button><button id="submitPaperBtn"></button></div>',
    {url:'http://fixture/',runScripts:'outside-only',pretendToBeVisual:true});
  const w=dom.window, timers=new Map(); let serial=0;
  w.PortalI18n={t:text=>text,message:text=>text};
  w.setTimeout=(fn,delay)=>{timers.set(++serial,{fn,delay});return serial;};
  w.clearTimeout=id=>timers.delete(id);
  const run=async delay=>{
    const item=[...timers].find(([,v])=>v.delay===delay); assert.ok(item,`missing ${delay} timer`);
    timers.delete(item[0]);item[1].fn();await tick();
  };
  const load=file=>w.eval(fixtureScript(fixtureStaticPath(file)));
  try {
    if (name.startsWith('paper-')) {
      load('paper_registration.js');
      const state={registrationEditedFields:new Set()};const modal=w.document.getElementById('paperModal');
      const uploaded=deferred(), query=deferred(); let reads=0;
      const api={postForm:()=>uploaded.promise, get:async()=>{
        reads++;
        if(name==='paper-query-close')return query.promise;
        if(name==='paper-terminal')return {status:'done',metadata:{title:'Finished'}};
        throw Object.assign(new Error('query rejected'),{status:name==='paper-transient'?503:Number(name.split('-')[1])});
      }};
      const registration=w.PortalPaperRegistration.createRegistration({
        $:id=>w.document.getElementById(id),state,paperApi:api,
        paperDialog:{open(){modal.hidden=false;},close(){modal.hidden=true;}},
        loadLibrary:async()=>{},mergeDetailPayload(){},setMode(){},syncPaperLocation(){},
      });
      registration.openPaperModal();
      const upload=registration.uploadPaperRegistrationPdf(new w.File(['fixture'],'fixture.pdf'));
      if(name==='paper-close') {
        registration.closePaperModal(); registration.openPaperModal();
        uploaded.resolve({upload_id:'old',status:'queued'});await upload;
        assert.equal(state.registrationUploadId,'','late upload must not bind the reopened form');
        assert.equal(timers.size,0,'late upload must not restart polling');return;
      }
      uploaded.resolve({upload_id:'upload',status:'queued'});await upload;
      await run(1500);assert.equal(reads,1);
      if(name==='paper-query-close') {
        modal.hidden=true; // Escape/backdrop closes the shared dialog directly.
        query.resolve({status:'extracting',metadata:{title:'Old query'}});await tick();
        assert.equal(timers.size,0,'late query cannot restart a closed dialog');
        assert.equal(w.document.querySelector('[name="title"]').value,'');return;
      }
      if(name==='paper-transient') {
        assert.equal(timers.size,1,'temporary error keeps bounded retry timer');
        registration.closePaperModal(); assert.equal(timers.size,0);return;
      }
      assert.equal(timers.size,0,'terminal response or permanent rejection stops polling');
      assert.equal(state.registrationDraftInFlight,false);
      assert.equal(w.document.getElementById('paperRegisterUploadBtn').disabled,false);
      return;
    }
    w.PortalUIPrimitives={radioGroup:()=>({root:w.document.createElement('span')})};
    const mediaRead=deferred();let requests=0, validationReads=0;
    const snapshot={title:'Fixture',report_id:'report_123456789abc',revision:1,latest_revision:1,
      target:{kind:'project',id:'fixture'},version:'v1',quality:'low',warnings:[],sources:[],rows:[],counts:{},reasoning:{},
      media:{status:'pending',quality:'medium'}};
    w.PortalInstructionClient={execute:async (instruction, args)=>{
      assert.equal(instruction,'ResolveResource');
      assert.equal(args.address,snapshot.report_id+'/revision/1');
      requests++;
      return {target:{detail:snapshot}};
    }};
    w.PortalToolClient={execute:async (tool, action)=>{
      assert.equal(tool,'builtin:home_report');
      requests++;
      if(action==='GetReportMedia')return {media:await mediaRead.promise};
      assert.equal(action,'ValidateReportSources');
      validationReads++;
      return {validation:name==='report-validation-hidden'?await mediaRead.promise:{}};
    }};
    const reportSource = path.join(code, '../features/home_report/static/home_report.js');
    const reportModule = new SourceTextModule(fs.readFileSync(reportSource, 'utf8'), {context: dom.getInternalVMContext()});
    await reportModule.link(() => { throw new Error('Unexpected report module dependency'); });
    await reportModule.evaluate();
    const view=reportModule.namespace.create({root:w.document.getElementById('root')});
    await view.show({kind:'report',id:snapshot.report_id,revision:1});
    await run(name==='report-validation-hidden'?20000:1000);
    if(name==='report-destroy')view.destroy();
    if(['report-hidden','report-resume','report-validation-hidden'].includes(name)){
      Object.defineProperty(w.document,'hidden',{configurable:true,value:true});
      w.document.dispatchEvent(new w.Event('visibilitychange'));
    }
    const status=Number(name.split('-')[1]);
    if(Number.isFinite(status))mediaRead.reject(Object.assign(new Error('query denied'),{status}));
    else mediaRead.resolve({status:name==='report-terminal'?'cancelled':'pending'});
    await tick();
    if(name==='report-terminal') {
      assert.equal([...timers.values()].some(t=>t.delay<20000),false,'terminal media stops task polling');
      assert.equal([...timers.values()].filter(t=>t.delay===20000).length,1,'visible report retains its access recheck');
    } else {
      assert.equal(timers.size,0,'withdrawn, hidden or destroyed view must not restart timers');
      const before=requests;await tick();assert.equal(requests,before);
    }
    assert.equal(validationReads,name==='report-validation-hidden'?1:0);
    if(name==='report-resume') {
      Object.defineProperty(w.document,'hidden',{configurable:true,value:false});
      w.document.dispatchEvent(new w.Event('visibilitychange'));await tick();
      assert.equal(validationReads,1,'visible restoration rechecks access');
      await run(1000);
      assert.equal([...timers.values()].filter(t=>t.delay===3000).length,1,'media polling resumes once');
    }
    view.destroy();
  } finally {dom.window.close();}
}
check(process.argv[2]).then(()=>console.log(process.argv[2]+': passed')).catch(error=>{console.error(error);process.exitCode=1;});
