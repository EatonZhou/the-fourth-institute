const assert=require('node:assert/strict'),vm=require('node:vm'),fs=require('node:fs');
const {JSDOM}=require('jsdom');const {homeStatements}=require('./home_modules.cjs');
const {babelParse}=require('./babel_parse.cjs');
const dom=new JSDOM('<section id="panel"></section>'),document=dom.window.document;
const tag=(p,...a)=>p.reduce((s,v,i)=>s+v+(a[i]??''),'');
const account={account_id:'codex',provider:'codex',kind:'subscription_login',credits_supported:true,allow_credits:false,
 max_concurrency:2,dispatch_interval_min_seconds:2,dispatch_interval_max_seconds:6,
 close_threshold:{supported:true,metric:'percent',unit:'%',value:0}};
let canWrite=true,fail=false,held,persisted=false;const calls=[];
const context=vm.createContext({document,URL,AbortController,console,
 window:{PortalI18n:{t:x=>x,html:tag,text:tag,markup:x=>x},PortalUI:{errorMessage:(_,e)=>e.message},
 PortalInstructionClient:{execute:async(name,args)=>{calls.push({name,args});
   if(name==='GetAccountResidentOverview'){
     assert.equal(args.account_id,'codex');
     assert.equal(args.account_scope,'execution');
     return new Promise(resolve=>{held=resolve;});
   }
   if(name==='ListProviderAccounts')return {accounts:[{...account,max_concurrency:7,allow_credits:persisted}]};if(fail)throw Error('save denied');if ('allow_credits' in args) persisted=args.allow_credits;return {settings:{...account,...args,allow_credits:persisted}};}}},
 PortalUIPrimitives:{randomUUID:()=> 'credits-fixture'},esc:x=>String(x??''),formatDateTime:()=>'',
 currentCanSetScheduler:()=>canWrite,currentAgentStatusData:()=>({accounts:[account]}),
 accountIntervalEdits:new Map(),accountThresholdEdits:new Map(),accountConcurrencyEdits:new Map(),accountIntakePending:new Map(),
 syncAccountDetailsButtons:()=>{},loadAgentStatus:()=>{},changeAccountResidentsIntake:()=>{},
 accountDetails:{accountId:'codex',requestVersion:0,panel:document.querySelector('#panel'),snapshot:{total:3,open_resident_ids:['r'],closed_resident_ids:['c']},popover:{isOpen:()=>true,reposition(){},close(){}}}});
let statements=homeStatements();
if(process.env.HOME_ACCOUNTS_SOURCE){const text=fs.readFileSync(process.env.HOME_ACCOUNTS_SOURCE,'utf8');const ast=babelParse(text,'home_accounts.js');
 const factory=ast.program.body[0].expression.callee.body.body.find(n=>n.type==='FunctionDeclaration'&&n.id.name.startsWith('create'));
 statements=statements.filter(s=>s.file!=='home_accounts.js').concat(factory.body.body.map(node=>({node,source:text.slice(node.start,node.end)})));}
const names=['executionAccounts','accountConcurrencyRows','accountConcurrencyHtml','accountThresholdHtml','accountIntervalHtml','accountSettingsPending','accountQuotaWindowIsStale','accountQuotaWindows','accountSummaryQuotaWindows','accountQuotaWarning','accountSubscriptionHtml','accountBillingUrl', 'accountCreditsHtml','accountReloginButton', 'renderAccountDetails','loadAccountThresholds','loadAccountDetails','saveAccountThreshold'];
for(const name of names)vm.runInContext(statements.find(s=>s.node.type==='FunctionDeclaration'&&s.node.id.name===name).source,context);
const form=()=>document.querySelector('[data-account-threshold]');
const toggle=()=>form().elements.allow_credits;
(async()=>{try{
 context.renderAccountDetails();assert(toggle(),'supported Codex offers credits');assert.equal(toggle().checked,false);
 assert(document.querySelector('[data-account-interval]'),'interval editor retained');
 const settle=()=>new Promise(resolve=>setImmediate(resolve));
 toggle().focus();toggle().click();await settle();
 assert.equal(calls[0].name,'ListProviderAccounts');assert.equal(calls[1].args.allow_credits,true);
 assert(!('max_concurrency' in calls[1].args));assert(!('close_threshold_percent' in calls[1].args));
 assert(!calls.some(c=>/Intake|OpenResident/.test(c.name)));
 context.accountThresholdEdits.clear();account.allow_credits=false;
 context.accountDetails.thresholds=new Map();context.accountDetails.abort=new AbortController();
 await context.loadAccountThresholds(context.accountDetails,context.accountDetails.requestVersion);
 assert.equal(toggle().checked,true,'fresh owner read restores saved consent');
 fail=true;toggle().click();await settle();
 assert.equal(toggle().checked,true,'unsaved opt-out restores persisted state');
 assert.match(document.querySelector('[role=alert]').textContent,/save denied/);fail=false;
 toggle().click();await settle();assert.equal(persisted,false,'one click persists opt-out');
 canWrite=false;context.renderAccountDetails();assert(toggle().disabled);let count=calls.length;await context.saveAccountThreshold(form());assert.equal(calls.length,count);canWrite=true;
 context.accountThresholdEdits.clear();
 const refreshing=context.loadAccountDetails(context.accountDetails);
 assert.equal(form().elements.close_threshold.value,'0','pending read keeps threshold');
 assert.match(form().textContent,/%/);assert.doesNotMatch(document.body.textContent,/正在读取/);
 assert.equal(document.querySelector('[data-account-metric=total]').textContent,'3','node refresh keeps old count');
 held({account_id:'codex',total:4});await refreshing;
 assert.equal(document.querySelector('[data-account-metric=total]').textContent,'4');
 account.credits_supported=false;context.accountDetails.thresholds=new Map();context.renderAccountDetails();assert.equal(toggle(),undefined);
 form().elements.close_threshold.value='5';await context.saveAccountThreshold(form());
 assert.equal(calls.at(-1).args.close_threshold_percent,5,'positive thresholds retained');
 assert.equal(Object.hasOwn(calls.at(-1).args,'allow_credits'),false,'unsupported routes omit field');
 account.provider='future';delete account.kind;delete account.credits_supported;
 context.accountDetails.thresholds=new Map();context.renderAccountDetails();
 assert.equal(toggle(),undefined,'missing capability never enables credits');
 account.credits_supported=true;context.renderAccountDetails();
 assert(toggle(),'declared credits capability is sufficient without provider or kind checks');
 toggle().click();await settle();assert.equal(persisted,true,'new provider can save credits');
 count=calls.length;
 account.credits_supported=false;
 toggle().click();await settle();
 assert.deepEqual(calls.slice(count).map(call=>call.name),['ListProviderAccounts'],'revoked support blocks the write');
 assert.match(document.querySelector('[role=alert]').textContent,/不支持 credits/);
 console.log('credits permissions, fresh read, omission, zero threshold, error/draft/focus and stable refresh pass');
}finally{dom.window.close();}})().catch(e=>{console.error(e);process.exitCode=1;});
