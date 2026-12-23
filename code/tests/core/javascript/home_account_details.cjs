const assert = require('node:assert/strict'), vm = require('node:vm');
const {JSDOM} = require('jsdom');
const {homeStatements} = require('./home_modules.cjs');
const dom = new JSDOM('<section id="panel"></section>'), document = dom.window.document;
const tag = (parts,...args) => parts.reduce((s,p,i) => s+p+(args[i]??''),'');
const actions = [];
const snapshot = {total:8, queued_messages:3, intake:{open:5,closed:3}, work:{running:2,idle:6},
  without_session:1, latest_input:{failed:2}, open_resident_ids:['r1'],closed_resident_ids:['r2'],
  quota:{status:'reserved',remaining:1}};
const account = {account_id:'api',capabilities:{resident_details:true,scheduler_settings:true},
  balance:{display:'500 CNY',billing_url:'https://billing.invalid'},credits:{balance:10},rate_limits:[{remaining_percent:5}]};
const context = vm.createContext({document,URL,window:{PortalI18n:{t:x=>x,html:tag,text:tag,markup:x=>x}},
  esc:x=>String(x??'').replaceAll('&','&amp;').replaceAll('"','&quot;').replaceAll('<','&lt;'), formatDateTime:()=>'', executionAccounts:d=>d.accounts,
  currentAgentStatusData:()=>({accounts:[account]}),accountIntakePending:new Map(),
  currentCanSetScheduler:()=>false,accountConcurrencyEdits:new Map(),accountThresholdEdits:new Map(),accountIntervalEdits:new Map(),
  syncAccountDetailsButtons:()=>{}, loadAgentStatus:()=>{},loadAccountDetails:()=>actions.push('refresh'),
  changeAccountResidentsIntake:(_,action)=>actions.push(action),
  accountDetails:{accountId:'api',panel:document.querySelector('#panel'),snapshot,
    popover:{isOpen:()=>true,reposition:()=>{},close:()=>{}}}});
for (const name of ['accountBillingUrl', 'accountConcurrencyRows', 'accountConcurrencyHtml', 'accountThresholdHtml', 'accountIntervalHtml', 'accountSettingsPending', 'accountQuotaWindowIsStale', 'accountQuotaWindows', 'accountSummaryQuotaWindows', 'accountQuotaWarning', 'accountSubscriptionHtml','accountCreditsHtml', 'accountReloginButton', 'renderAccountDetails', 'refreshAccountQuotaWindows']) {
  vm.runInContext(homeStatements().find(({node:n})=>n.type==='FunctionDeclaration' && n.id.name===name).source,context);
}
const fs = require('node:fs'), path = require('node:path');
const staticRoot = path.resolve(__dirname, '../../../management_portal/static');
const i18nSource = fs.readFileSync(path.join(staticRoot, 'portal_i18n.js'), 'utf8');
const priceTranslation = vm.createContext({
  catalog: JSON.parse(fs.readFileSync(path.join(staticRoot, 'portal_translations.json'), 'utf8')),
  preference:'en', locale:()=> 'en', currency:'$', amount:19,
});
vm.runInContext(i18nSource.slice(i18nSource.indexOf('  function t('), i18nSource.indexOf('  function message(')), priceTranslation);
assert.equal(vm.runInContext('text`${currency}${amount}/月`', priceTranslation), '$19/month');
priceTranslation.locale=()=> 'zh-CN';priceTranslation.currency='¥';priceTranslation.amount=99;
assert.equal(vm.runInContext('text`${currency}${amount}/月`', priceTranslation), '¥99/月');
try {
  context.renderAccountDetails();
  const price = (amount, currency) => ({status:'estimated', amount, currency, effective_at: 1});
  Object.assign(account, {tier_label:'promax', monthly_estimate: price(500,'USD'), show_refresh_cards:true, kind:'subscription_login',provider:'codex',subscription:{tier:{name:'promax'}},
    refresh_cards:{available_count:3,observed_at:1000,cards:[{title:'Weekly <reset>',expiresAt:2000,status:'available',grantedAt:1000,description:'Greeting: hello, thanks for using the service'}]}});
  context.formatDateTime = value => value ? new Date(value).toISOString() : '';
  context.renderAccountDetails();
  assert.equal(document.querySelector('[data-account-tier]').textContent,'$500/月');
  const tierTip = document.querySelector('[data-account-tier-tooltip]');
  assert(tierTip.contains(document.querySelector('[data-account-tier]')));
  assert(tierTip.querySelector('dt'),'the tier label and value share the tooltip target');
  assert.equal(tierTip.getAttribute('tabindex'),'0');
  assert.match(tierTip.title,/promax.*标准月价/);
  const codexSubscription = {...account};
  Object.assign(account, {provider:'future', tier_label:'Moderato', region_label_key:'中国区',
    monthly_estimate:price(99,'CNY'), show_refresh_cards:false});
  context.renderAccountDetails();
  assert.equal(document.querySelector('[data-account-tier]').textContent,'¥99/月');
  assert.match(document.querySelector('[data-account-tier-tooltip]').title,/Moderato.*中国区/);
  assert.equal(document.querySelector('[data-account-refresh-cards]'), null);
  account.region_label_key='国际区';account.monthly_estimate=price(19,'USD');context.renderAccountDetails();
  assert.equal(document.querySelector('[data-account-tier]').textContent,'$19/月');
  for (const estimate of [{status:'unknown'}, {...price(19,'USD'), expires_at:2}]) {
    account.monthly_estimate=estimate;context.renderAccountDetails();
    assert.equal(document.querySelector('[data-account-tier]').textContent,'Moderato');
    assert.match(document.querySelector('[data-account-tier-tooltip]').title,/标准月价未知/);
  }
  account.tier_label='Unknown plan';context.renderAccountDetails();
  assert.equal(document.querySelector('[data-account-tier]').textContent,'Unknown plan');
  Object.assign(account,codexSubscription);context.renderAccountDetails();
  assert.equal(document.querySelector('[data-account-refresh-cards]').textContent,'3');
  const resetTip = () => document.querySelector('[data-account-refresh-cards-tooltip]');
  assert(resetTip().contains(document.querySelector('[data-account-refresh-cards]')));
  assert(resetTip().querySelector('dt'),'the label and count share the tooltip target');
  assert.match(resetTip().title,/Weekly <reset>.*1970-01-01T00:33:20/);
  assert.match(resetTip().title,/部分明细/);
  assert.doesNotMatch(resetTip().title,/Greeting|hello|thanks|发放时间|采样时间|codexRateLimits/);
  assert.equal(document.querySelector('[data-account-refresh-cards] reset'),null);
  account.refresh_cards={available_count:0,cards:[]};context.renderAccountDetails();
  assert.equal(document.querySelector('[data-account-refresh-cards]').textContent,'0');
  assert.equal(resetTip().title,'暂无刷新卡');
  account.refresh_cards={available_count:null,cards:null};context.renderAccountDetails();
  assert.equal(document.querySelector('[data-account-refresh-cards]').textContent,'—');
  assert.equal(resetTip().title,'次数未知');
  account.provider='claude';
  account.refresh_cards={available_count:0,cards:[]};context.renderAccountDetails();
  assert.equal(document.querySelector('[data-account-refresh-cards]').textContent,'0','Claude zero resets remain visible');
  account.refresh_cards={available_count:1,cards:[{title:'Fable reset',expiresAt:3000}]};context.renderAccountDetails();
  assert.equal(document.querySelector('[data-account-refresh-cards]').textContent,'1');
  assert.match(resetTip().title,/Fable reset.*1970-01-01T00:50:00/);
  delete account.refresh_cards;context.renderAccountDetails();
  assert.equal(document.querySelector('[data-account-refresh-cards]').textContent,'—');
  assert.equal(resetTip().title,'次数未知');
  assert.equal(document.querySelector('[data-account-metric="total"]').textContent,'8');
  assert.equal(document.querySelector('[data-account-metric="queued_messages"]').textContent,'3');
  assert.equal(document.querySelector('[data-account-metric="running"]').textContent,'2');
  assert.equal(document.querySelector('[data-account-balance], [data-account-quota-window], .account-details-quota, [data-account-action="backend"]'),null);
  assert(document.querySelector('[name=max_concurrency]').disabled, 'viewers cannot edit concurrency');
  assert.doesNotMatch(document.body.textContent,/500 CNY|调度设置/);
  const creditValue = () => document.querySelector('[data-account-credits] dd')?.textContent;
  assert.equal(creditValue(),'10');
  for (const [credits, expected] of [
    [{balance:44904.190574}, (44904.190574).toLocaleString(undefined,{maximumFractionDigits:2})],
    [{balance:0},'0'], [{balance:12.5,stale:true},'12.5*'],
    [{balance:null},'—'], [{balance:NaN},'—'], [{balance:Infinity},'—'],
    [{balance:'12'},'—'], [{unlimited:true},'不限'], [{unlimited:true,stale:true},'不限*'],
    [undefined,undefined],
  ]) {
    account.credits=credits; context.renderAccountDetails(); assert.equal(creditValue(),expected);
  }
  account.credits={balance:0,stale:true}; context.renderAccountDetails();
  assert.equal(creditValue(),'0*');
  assert.match(document.querySelector('[data-account-credits]').title,/数据已过期/);
  account.credits={balance:9}; context.refreshAccountQuotaWindows();
  assert.equal(creditValue(),'9', 'summary refresh updates open Credits');
  account.status='unavailable'; context.renderAccountDetails(); assert.equal(creditValue(),'9');
  account.status='ok'; account.error='<img src=x onerror=alert(1)>'; context.renderAccountDetails();
  assert.equal(document.querySelector('[data-account-credits] img'),null);
  delete account.error;
  const billing=document.querySelector('[data-account-action="billing"]');
  assert.equal(billing.href,'https://billing.invalid/');
  assert.equal(billing.target,'_blank');
  assert.equal(billing.rel,'noopener noreferrer');
  document.querySelector('[data-account-open-residents]').click();
  document.querySelector('[data-account-close-residents]').click();
  assert.deepEqual(actions,['open','close']);
  document.querySelector('.account-details-more').open=true;
  context.renderAccountDetails();
  assert.equal(document.querySelector('.account-details-more').open,true);
  context.accountDetails.loading=true;
  context.renderAccountDetails();
  assert.equal(creditValue(),'9', 'node reads do not hide known credits');
  assert(document.querySelector('[data-account-open-residents]').disabled);
  context.accountDetails.loading=false; context.accountDetails.error='read failed';
  context.renderAccountDetails();
  assert.match(document.querySelector('[role=alert]').textContent,/read failed/);
  assert(document.querySelector('[data-account-close-residents]').disabled);
  assert.equal(creditValue(),'9', 'node read failures do not hide known credits');
  assert(document.querySelector('[data-account-action="billing"]'), 'billing remains usable when node state cannot load');
  for(const url of ['', 'javascript:alert(1)', 'data:text/html,hello', '/relative']) {
    account.balance.billing_url=url; context.renderAccountDetails();
    assert.equal(document.querySelector('[data-account-action="billing"]'),null);
  }
  console.log('Node details retain actions and safely expose known billing links, even during read failures');
} finally {dom.window.close();}
