const { staticPath: fixtureStaticPath } = require("../../support/frontend_fixture_paths.cjs");
const assert = require('node:assert/strict');
const path = require('node:path');
const {homeStatements} = require('./home_modules.cjs');
const root = path.resolve(__dirname, '../../..');
const {chromium} = require(path.resolve(__dirname, "../../../management_portal/features/test_framework/tau_runtime/node_modules/playwright"));
const functions = ['executionAccounts','accountQuotaWindowIsStale','accountQuotaWindows',
  'accountSummaryQuotaWindows','accountQuotaWarning','accountNeedsLogin', 'accountReloginButton', 'accountLimitStatus','refreshAccountQuotaWindows','accountQuotaWindow','accountLimitContent','accountLimitRow',
  'accountRows','accountApiRow','accountBalanceHtml','accountSubscriptionHtml','accountCreditsHtml','accountBillingUrl', 'accountConcurrencyRows','accountConcurrencyHtml','accountIntervalHtml','accountSettingsPending','accountThresholdHtml','loadAccountThresholds','saveAccountThreshold','syncAccountDetailsButtons','renderAccountDetails'];
const renderer = homeStatements().filter(({node:n})=>n.type==='FunctionDeclaration' && functions.includes(n.id.name)).map(s=>s.source).join('\n');
(async()=>{
  const browser=await chromium.launch({headless:true,args:['--no-sandbox']});
  try {
    const page=await browser.newPage();
    // Exercise the real projection with native fixtures, including partial refreshes.
    await page.exposeFunction('projectSubscriptions', accounts => JSON.parse(require('node:child_process').execFileSync(
      'python3', ['-c', [
        'import sys, json',
        'from management_portal.execution.accounts.resources import home_subscription',
        'json.dump([home_subscription(a) for a in json.load(sys.stdin)], sys.stdout)',
      ].join('\n')], {cwd:root,input:JSON.stringify(accounts),encoding:'utf8'})));
    await page.route('http://home.test/', route=>route.fulfill({contentType:'text/html',
      body:'<main data-home-component="agent-accounts"><div class="agent-status-limit-list"></div></main>'}));
    await page.route('http://home.test/static/portal_management_backend.js', route=>route.fulfill({
      contentType:'application/javascript',
      body:'export function openLogin(id, options){window.loginTarget=id; options.onChanged();}'}));
    await page.goto('http://home.test/');
    await page.addStyleTag({content:'body {margin:16px;font:14px Arial;--muted:#687584;--border:#ccd6de;--chip:#f1f4f6;}'});
    for(const file of ['portal_components.css','home_workbench.css','portal_design_system.css','portal_themes.css','home.css']) await page.addStyleTag({path:fixtureStaticPath(file)});
    await page.addScriptTag({content:`
      const tag=(parts,...values)=>parts.reduce((s,p,i)=>s+p+(values[i]??''),'');
      window.PortalI18n={t:x=>x,html:tag,text:tag,markup:x=>x};
      const esc=x=>String(x??'').replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('"','&quot;');
      const formatDateTime=x=>x?new Date(x).toISOString():'';
      let canWriteSettings=false;
      const currentCanSetScheduler=()=>canWriteSettings;
      const currentAgentStatusData=()=>data;
      const accountIntakePending=new Map();
      const accountConcurrencyEdits=new Map();
      const accountThresholdEdits=new Map();
      const accountIntervalEdits=new Map();
      const loadAgentStatus=force=>{window.loginRefreshed=force;};
      let accountDetails=null;
      ${renderer}
      const quota=(id,label,value,group)=>({id,label,quota_group:group,remaining_percent:value,resets_at:Date.now()/1000+3600});
      const api=(id,balance,capabilities)=>({account_id:id,kind:'api_profile',balance,capabilities});
      const data={accounts:[
        api('deepseek', {status:'ok',display:'123.45 CNY',comparison_amount:123,comparison_currency:'CNY'}),
        {account_id:'claude_one',provider:'claude',kind:'subscription_login',credits:{balance:44904.19},rate_limits:[quota('five_hour','5 小时',72,'claude'),quota('seven_day','每周',64,'claude')]},
        {account_id:'antigravity_one',provider:'antigravity',kind:'subscription_login',rate_limits:[quota('Gemini Models/Weekly Limit Remaining','Gemini Weekly',100,'Gemini Models'),quota('Gemini Models/Five Hour Limit Remaining','Gemini Five Hour',90,'Gemini Models'),quota('other','other models',10,'Claude and GPT models'),quota('Gemini 4 Argon/Gemini 4 Argon Weekly Limit','Gemini 4 Argon · Gemini 4 Argon Weekly Limit',100,'Gemini 4 Argon')]},
        {account_id:'kimi-code',provider:'kimi',kind:'subscription_login',rate_limits:[quota('limit5h','5 小时',75,'kimi-code'),quota('limit7d','每周',58,'kimi-code'),quota('monthCode','每月编程额度',85,'kimi-code')]},
        api('a_very_long_api_account_name', {status:'ok',display:'0 USD'}, {resident_details:false}),
        api('stale', {status:'unavailable',display:'52.12 USD',stale:true}),
        api('unknown', {status:'not_supported'}),
        api('large', {status:'ok',display:'100000 CNY',currency:'CNY',comparison_amount:100000,comparison_currency:'CNY'}),
        {...api('openai-grant', {billing_url:'https://platform.openai.com/settings/organization/billing/credit-grants'}),
         label:'My OpenAI API', organization_credits:true},
        api('availability', {status:'ok',metric_kind:'availability'}),
        {account_id:'codex_one',provider:'codex',kind:'subscription_login',rate_limits:[quota('primary','5 小时',100,'codex'),quota('secondary','每周',0,'codex')]}]};
      data.accounts.push({account_id:'weekly_only',provider:'codex',kind:'subscription_login',
        rate_limits:[quota('seven_day','每周',33,'codex')]});
      async function project() {
        const rows = data.accounts.filter(a => a.kind === 'subscription_login');
        (await projectSubscriptions(rows)).forEach((row, i) => Object.assign(rows[i], row));
      }
    `});
    await page.evaluate(async () => {
      await project();
      document.querySelector('main > div').innerHTML=accountRows(data.accounts);
    });
    const relogin=page.locator('[data-account-limit-account="codex_one"] [data-account-relogin]');
    const refreshLogin=(login_state,error_code,manage)=>page.evaluate(args=>{
      Object.assign(data.accounts.find(a=>a.account_id==='codex_one'),args.state);
      canWriteSettings=args.manage;
      refreshAccountQuotaWindows();
      syncAccountDetailsButtons();
    },{state:{login_state,error_code},manage});
    await refreshLogin('logged_in','provider_authentication_failed',false);
    assert.equal(await relogin.count(),1);
    assert.ok(await relogin.isDisabled());
    assert.match(await relogin.getAttribute('title'),/管理权限/);
    await refreshLogin('logged_in','provider_authentication_failed',true);
    await relogin.click({timeout:3000});
    await page.waitForFunction(()=>window.loginRefreshed===true,null,{timeout:3000});
    assert.equal(await page.evaluate(()=>window.loginTarget),'codex_one');
    await refreshLogin('login_expired','',true);
    assert.equal(await relogin.count(),1);
    await refreshLogin('logged_in','',false);
    assert.equal(await relogin.count(),0);
    for(const id of ['claude_one','antigravity_one','kimi-code']) {
      const row=page.locator('[data-account-limit-account="'+id+'"]');
      assert.deepEqual(await row.locator('.agent-status-window-name').allTextContents(),id==='antigravity_one'?['5 小时','每周','其他 · 5 小时','其他 · 每周','Argon']:['5 小时','每周']);
    }
    assert.deepEqual(await page.locator('[data-account-api] .agent-status-balance-value').allTextContents(),['123.45 CNY','0 USD','52.12 USD*','—','100000 CNY','—']);
    const grant = page.locator('[data-account-api=openai-grant]');
    assert.equal(await grant.locator('.agent-status-account-name').textContent(), 'My OpenAI API');
    assert.match(await grant.locator('[data-account-credit-grants]').getAttribute('href'), /billing\/credit-grants$/);
    assert.equal(await page.locator('[data-account-api=deepseek] .agent-status-balance-coins i').count(),12);
    assert.equal(await page.locator('[data-account-api=large] .agent-status-balance-coins i').count(),24);
    assert.equal(await page.locator('[data-account-api="a_very_long_api_account_name"] [data-account-details]').count(),0);
    await page.evaluate(async ()=>{data.accounts[3].rate_limits[0].stale=true;await project();refreshAccountQuotaWindows();});
    assert.deepEqual(await page.locator('[data-account-limit-account="kimi-code"] .agent-status-limit-meta').allTextContents(),['75%*','58%']);
    const antigravity=page.locator('[data-account-limit-account="antigravity_one"]');
    const notice=antigravity.locator('[data-account-quota-warning]');
    assert.equal(await notice.count(),0);
    await page.evaluate(async ()=>{
      Object.assign(data.accounts[2].rate_limits[2],{id:'other-model-week',label:'Claude and GPT models · Weekly Limit Remaining',remaining_percent:0,observed_at:Date.now()/1000,resets_at:Date.now()/1000+6*86400});
      await project();refreshAccountQuotaWindows();
    });
    assert.match(await notice.innerText(),/其他额度已耗尽/);
    assert.match(await notice.getAttribute('title'),/Claude and GPT models.*剩余 0%.*采样于.*预计重置/);
    assert.deepEqual(await antigravity.locator('.agent-status-window-name').allTextContents(),['5 小时','每周','其他 · 5 小时','其他 · 每周','Argon']);
    assert.deepEqual(await antigravity.locator('.agent-status-limit-meta').allTextContents(),['90%','100%','—','—','100%']);
    const argon=antigravity.locator('[data-account-quota-window="Gemini 4 Argon/Gemini 4 Argon Weekly Limit"]');
    assert.match(await argon.getAttribute('title'),/Gemini 4 Argon Weekly Limit/);
    for(const [remaining,stale,expected] of [[null,false,'—'],[0,false,'0%'],[100,true,'100%*']]) {
      await page.evaluate(async ({remaining,stale})=>{Object.assign(data.accounts[2].rate_limits[3],{remaining_percent:remaining,stale});await project();refreshAccountQuotaWindows();},{remaining,stale});
      assert.equal(await argon.locator('.agent-status-limit-meta').innerText(),expected);
      assert.equal(await antigravity.locator('[data-account-quota-window="Gemini Models/Five Hour Limit Remaining"] .agent-status-limit-meta').innerText(),'90%','Argon cannot block the shared Gemini pool');
    }
    const codex=page.locator('[data-account-limit-account="codex_one"]');
    assert.deepEqual(await codex.locator('.agent-status-limit-meta').allTextContents(),['100%','0%']);
    for(const [index,id,shortId,weekIndex] of [[1,'claude_one','five_hour',1],[2,'antigravity_one','Gemini Models/Five Hour Limit Remaining',0],[3,'kimi-code','limit5h',1]]) {
      const short=page.locator('[data-account-limit-account="'+id+'"] [data-account-quota-window="'+shortId+'"]');
      await page.evaluate(async ({index,weekIndex})=>{Object.assign(data.accounts[index].rate_limits[weekIndex],{remaining_percent:0,stale:false});await project();refreshAccountQuotaWindows();},{index,weekIndex});
      const reading=await page.evaluate(index=>data.accounts[index].rate_limits.find(w=>w.id===({1:'five_hour',2:'Gemini Models/Five Hour Limit Remaining',3:'limit5h'}[index])).remaining_percent,index);
      const expected=String(reading)+'%'+(index===3?'*':'');
      assert.equal(await short.locator('.agent-status-limit-meta').innerText(),expected);
      assert.equal(await short.locator('.agent-status-limit-fill').count(),1,'each window retains its own bar');
      assert.match(await short.getAttribute('title'),/本窗口剩余/);
      await page.evaluate(async ({index,weekIndex})=>{Object.assign(data.accounts[index].rate_limits[weekIndex],{stale:true,resets_at:1});await project();refreshAccountQuotaWindows();},{index,weekIndex});
      assert.equal(await short.locator('.agent-status-limit-meta').innerText(),expected,'another stale zero reading does not change this window');
      await page.evaluate(async ({index,weekIndex})=>{Object.assign(data.accounts[index].rate_limits[weekIndex],{remaining_percent:25,stale:false});await project();refreshAccountQuotaWindows();},{index,weekIndex});
      assert.match(await short.locator('.agent-status-limit-meta').innerText(),/%/);
      assert.equal(await short.locator('.is-blocked').count(),0);
    }
    await page.evaluate(async ()=>{data.accounts[3].rate_limits[2].remaining_percent=0;await project();refreshAccountQuotaWindows();});
    assert.equal(await page.locator('[data-account-limit-account="kimi-code"] [data-account-quota-window="limit5h"] .agent-status-limit-meta').innerText(),'75%*','omitted monthly limits do not replace this reading');
    await page.evaluate(async ()=>{data.accounts[3].rate_limits[2].remaining_percent=85;await project();refreshAccountQuotaWindows();});
    for(const width of [1920,1440,1024,870,768,600,510,390,320]) {
      await page.setViewportSize({width,height:1000});
      const problems=await page.evaluate(()=>{
        const issues=[],box=el=>el.getBoundingClientRect();
        const overlap=(a,b)=>a.left<b.right-1 && a.right>b.left+1 && a.top<b.bottom-1 && a.bottom>b.top+1;
        if(document.documentElement.scrollWidth>innerWidth) issues.push('page overflow');
        const apis=[...document.querySelectorAll('[data-account-api]')];
        for(const row of document.querySelectorAll('.agent-status-account-limit')) {
          const button=row.querySelector('[data-account-details]');
          if(!button) continue;
          const action=box(button);
          if(Math.abs(action.right-box(row).right)>1) issues.push('details not aligned to row end');
          const peers=row.querySelectorAll('.agent-status-account-name, .agent-status-account-rate-windows, .agent-status-account-balance');
          if(![...peers].some(peer=>box(peer).top<action.bottom && box(peer).bottom>action.top))
            issues.push('details on a line of its own: '+button.dataset.accountDetails);
        }
        if(box(apis[1]).top<=box(apis[0]).top) issues.push('APIs not single column');
        for(const row of document.querySelectorAll('.agent-status-account-limit, .agent-status-account-windows, .agent-status-account-window, .agent-status-account-credits, .agent-status-account-balance, .agent-status-balance-visual')) {
          if(getComputedStyle(row).display==='contents') continue;
          const children=[...row.children].flatMap(child=>getComputedStyle(child).display==='contents'?[...child.children]:[child]), bounds=box(row);
          for(let i=0;i<children.length;i++) {
            const a=box(children[i]);
            if(a.left<bounds.left-1 || a.right>bounds.right+1 || children[i].scrollWidth>children[i].clientWidth+1) issues.push('content overflows');
            for(let j=i+1;j<children.length;j++) if(overlap(a,box(children[j]))) issues.push('content overlaps');
          }
        }
        return issues;
      });
      assert.deepEqual(problems,[],width+'px');
      if (process.env.PORTAL_LAYOUT_SCREENSHOT) await page.locator('main').screenshot({path:process.env.PORTAL_LAYOUT_SCREENSHOT.replace('.png',`-accounts-${width}.png`)});
    }
    const metricRows = await page.evaluate(()=>{
      const probe=document.createElement('section');probe.style.width='300px';
      const account={...data.accounts[1],
        refresh_cards:{available_count:0,cards:[]},credits:{balance:0}};
      probe.innerHTML=accountSubscriptionHtml(account)+accountCreditsHtml(account);document.body.append(probe);
      const rows=[...probe.querySelectorAll('.account-details-metrics > div')].map(node=>{
        const r=node.getBoundingClientRect();return {top:r.top,left:r.left,width:r.width};
      });probe.remove();return rows;
    });
    assert.equal(metricRows.length,3);
    assert(metricRows[0].top<metricRows[1].top && metricRows[1].top<metricRows[2].top,'Tier, Resets and Credits occupy three rows');
    assert(metricRows.every(row=>Math.abs(row.left-metricRows[0].left)<1 && Math.abs(row.width-metricRows[0].width)<1));
    await page.evaluate(()=>{
      const panel=document.createElement('section'); panel.className='account-details portalDetailSurface';
      document.body.append(panel);
      accountDetails={accountId:'claude_one',panel,snapshot:{total:1,intake:{},work:{}},
        popover:{isOpen:()=>true,reposition:()=>{},close:()=>{}}};
      renderAccountDetails();
    });
    await page.evaluate(()=>{accountDetails.accountId='antigravity_one';renderAccountDetails();});
    const detailsNotice=page.locator('.account-details-quota-warning');
    assert.match(await detailsNotice.innerText(),/Claude and GPT models.*剩余 0%.*预计重置/);
    for(const width of [1440,390,320]) {
      await page.setViewportSize({width,height:900});
      assert.equal(await page.locator('.account-details-body').evaluate(el=>el.scrollWidth>el.clientWidth),false);
      assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false);
    }
    await page.evaluate(async ()=>{
      data.accounts[2].rate_limits[2].stale=true;
      data.accounts[2].rate_limits[2].resets_at=1;
      await project();refreshAccountQuotaWindows();
    });
    assert.match(await notice.innerText(),/其他额度待确认/);
    assert.match(await detailsNotice.innerText(),/剩余 0%\*，上次读数，待刷新确认/);
    for(const remaining of [null, '0', 10]) {
      await page.evaluate(async value=>{Object.assign(data.accounts[2].rate_limits[2],{remaining_percent:value,stale:false});await project();refreshAccountQuotaWindows();},remaining);
      assert.equal(await notice.count(),0,'unknown and recovered limits do not signal exhaustion');
      assert.equal(await detailsNotice.count(),0);
    }
    await page.evaluate(async ()=>{
      Object.assign(data.accounts[2].rate_limits[2],{remaining_percent:0,label:'<img src=x onerror=alert(1)>',resets_at:Date.now()/1000+6*86400});
      await project();refreshAccountQuotaWindows();
    });
    assert.equal(await detailsNotice.locator('img').count(),0,'quota names are escaped');
    assert.match(await detailsNotice.innerText(),/<img src=x onerror=alert\(1\)>/);
    await page.evaluate(async ()=>{
      data.accounts[2].rate_limits[2].label='Claude and GPT models · Weekly Limit Remaining';
      await project();refreshAccountQuotaWindows();
      accountDetails.accountId='claude_one';renderAccountDetails();
    });
    await page.evaluate(async ()=>{
      data.accounts[2].rate_limits=[];
      await project();refreshAccountQuotaWindows();
    });
    assert.equal(await antigravity.locator('[data-account-quota-window]').count(),0);
    await page.evaluate(async ()=>{
      const group='Claude and GPT models';
      data.accounts[2].rate_limits=[
        {...quota('Gemini Models/Weekly Limit Remaining','Gemini Weekly',99,'Gemini Models'),stale:true},
        quota(group+'/Five Hour Limit Remaining',group+' · Five Hour Limit Remaining',100,group),
        quota(group+'/Weekly Limit Remaining',group+' · Weekly Limit Remaining',100,group),
      ];
      await project();refreshAccountQuotaWindows();
    });
    for (const initialRender of [false,true]) {
      if (initialRender) await page.evaluate(()=>document.querySelector('main > div').innerHTML=accountRows(data.accounts));
      assert.deepEqual(await antigravity.locator('.agent-status-window-name').allTextContents(),['5 小时','每周','其他 · 5 小时','其他 · 每周']);
      assert.deepEqual(await antigravity.locator('.agent-status-limit-meta').allTextContents(),['—','99%*','100%','100%']);
      assert.deepEqual(await antigravity.locator('[data-account-quota-window]').evaluateAll(bars=>bars.map(bar=>bar.dataset.accountQuotaWindow)),['Gemini Models/Five Hour Limit Remaining','Gemini Models/Weekly Limit Remaining','Claude and GPT models/Five Hour Limit Remaining','Claude and GPT models/Weekly Limit Remaining']);
    }
    await page.evaluate(async ()=>{
      const account=data.accounts.find(a=>a.account_id==='codex_one');
      account.rate_limits=[{...account.rate_limits[0],label:'primary',window_duration_mins:43200}];
      await project();refreshAccountQuotaWindows();
    });
    assert.equal(await codex.locator('.agent-status-window-name').innerText(),'每月');
    await page.addScriptTag({path:path.join(root,'management_portal/static/portal_translations.js')});
    await page.evaluate(()=>{
      window.PortalI18n.t=key=>window.__PORTAL_TRANSLATIONS__[key]?.en || key;
      refreshAccountQuotaWindows();
    });
    assert.deepEqual(await antigravity.locator('.agent-status-window-name').allTextContents(),
      ['5 hours','Weekly','Other · 5 hours','Other · Weekly']);
    assert.equal(await codex.locator('.agent-status-window-name').innerText(),'Monthly');
    await page.evaluate(()=>{window.PortalI18n.t=key=>key;refreshAccountQuotaWindows();});
    assert.match(await page.locator('[data-account-credits] dd').innerText(),/44.?904[.,]19/);
    const rowCredits = page.locator('[data-account-limit-account="claude_one"] [data-account-limit-credits]');
    assert.equal(await rowCredits.count(), 1);
    assert.match(await rowCredits.locator('.agent-status-credits-value').innerText(), /44.?904[.,]19/);
    assert.equal(await page.locator('[data-account-limit-account="antigravity_one"] [data-account-limit-credits]').count(), 0);
    assert.equal(await page.locator('[data-account-limit-account="kimi-code"] [data-account-limit-credits]').count(), 0);
    for(const width of [1440,390,320]) {
      await page.setViewportSize({width,height:900});
      assert.equal(await page.locator('.account-details-body').evaluate(el=>el.scrollWidth>el.clientWidth),false);
      assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false);
    }
    await page.evaluate(()=>{data.accounts[1].credits={balance:0,stale:true};refreshAccountQuotaWindows();});
    assert.equal(await page.locator('[data-account-credits] dd').innerText(),'0*');
    assert.equal(await rowCredits.locator('.agent-status-credits-value').innerText(),'0*');
    assert.equal(await rowCredits.evaluate(el => el.classList.contains('is-stale')), true);
    assert.match(await rowCredits.getAttribute('title'), /数据已过期/);
    await page.evaluate(()=>{data.accounts[1].credits={unlimited:true};refreshAccountQuotaWindows();});
    assert.equal(await rowCredits.locator('.agent-status-credits-value').innerText(),'不限');
    assert.equal(await rowCredits.evaluate(el => el.classList.contains('is-stale')), false);
    await page.evaluate(()=>{data.accounts[1].credits={balance:null};refreshAccountQuotaWindows();});
    assert.equal(await rowCredits.locator('.agent-status-credits-value').innerText(),'—');
    assert.equal(await rowCredits.evaluate(el => el.classList.contains('is-stale')), true);
    await page.evaluate(()=>{data.accounts[1].credits={balance:0,stale:true};refreshAccountQuotaWindows();});
    await page.evaluate(()=>{
      canWriteSettings=true;
      Object.assign(data.accounts[0],{details_scope:'model_api',execution_accounts:[
        {account_id:'deepseek_primary',max_concurrency:4,close_threshold:{metric:'balance',unit:'CNY',value:0,supported:true}},
        {account_id:'a_very_long_harness_account_using_deepseek',max_concurrency:8,close_threshold:{metric:'balance',unit:'CNY',value:12.5,supported:true}}]});
      accountDetails.accountId='deepseek';renderAccountDetails();
    });
    assert.equal(await page.locator('.account-details [data-account-relogin]').count(),0);
    assert.equal(await page.locator('[data-account-concurrency]').count(),2);
    const concurrent=page.locator('[data-account-concurrency="deepseek_primary"] input');
    await concurrent.fill('12');
    await page.evaluate(()=>refreshAccountQuotaWindows());
    assert.equal(await concurrent.inputValue(),'12','live refresh keeps unsaved concurrency');
    assert.equal(await concurrent.evaluate(el=>el===document.activeElement),true);
    assert.equal(await page.locator('[data-account-threshold]').count(),2);
    const closeThreshold=page.locator('[data-account-threshold="deepseek_primary"] input');
    assert.equal(await closeThreshold.inputValue(),'0');
    await closeThreshold.fill('8.5');
    await page.evaluate(()=>refreshAccountQuotaWindows());
    assert.equal(await closeThreshold.inputValue(),'8.5','live refresh keeps threshold draft');
    assert.equal(await closeThreshold.evaluate(el=>el===document.activeElement),true);
    for(const width of [1440,390,320]) {
      await page.setViewportSize({width,height:900});
      const geometry = await page.locator('.account-details-body').evaluate(el => ({
        width: el.clientWidth, scrollWidth: el.scrollWidth,
        overflowing: [...el.querySelectorAll('*')].filter(n => n.scrollWidth > n.clientWidth + 1)
          .map(n => ({tag: n.tagName, account: n.dataset.accountInterval, width: n.clientWidth, scrollWidth: n.scrollWidth})),
      }));
      assert.equal(geometry.scrollWidth>geometry.width,false,JSON.stringify({width,geometry}));
      assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false);
    }
    await page.evaluate(()=>{
      Object.assign(data.accounts[3],{max_concurrency:1,close_threshold:{metric:'percent',unit:'%',value:2,supported:true}});
      accountDetails.accountId='kimi-code';renderAccountDetails();
      window.PortalUIPrimitives={randomUUID:()=> 'threshold-browser'};
      window.PortalInstructionClient={execute:async(name,args)=>{
        if(name==='ListProviderAccounts') return {accounts:[{...data.accounts[3],dispatch_interval_min_seconds:2,dispatch_interval_max_seconds:6}]};
        return {settings:{...args,close_threshold:{metric:'percent',unit:'%',value:args.close_threshold_percent,supported:true}}};
      }};
    });
    const kimi=page.locator('[data-account-threshold="kimi-code"]');
    assert.match(await kimi.innerText(),/剩余额度.*%/);
    await kimi.locator('input').fill('5');
    await kimi.locator('button').click();
    await page.waitForFunction(()=>document.querySelector('[data-account-threshold="kimi-code"]').textContent.includes('已保存'));
    assert.equal(await kimi.locator('input').inputValue(),'5');
    for(const width of [1440,390,320]) {
      await page.setViewportSize({width,height:900});
      assert.equal(await page.locator('.account-details-body').evaluate(el=>el.scrollWidth>el.clientWidth),false);
      assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false);
      if (process.env.PORTAL_LAYOUT_SCREENSHOT) await page.locator('.account-details').screenshot({path:process.env.PORTAL_LAYOUT_SCREENSHOT.replace('.png',`-${width}.png`)});
    }
    await page.evaluate(()=>{
      data.accounts.push({account_id:'codex-fixture',provider:'codex',kind:'subscription_login',credits_supported:true,allow_credits:false,
        max_concurrency:2,close_threshold:{supported:true,metric:'percent',unit:'%',value:0}});
      accountDetails.accountId='codex-fixture';accountDetails.thresholds=new Map();renderAccountDetails();
    });
    assert.equal(await page.locator('.account-details [data-account-relogin]').count(),1);
    for(const width of [1440,390,320]) {
      await page.setViewportSize({width,height:900});
      const before=await page.locator('.account-details').boundingBox();
      await page.evaluate(()=>{
        accountDetails.loading=true;
        const row=data.accounts.find(a=>a.account_id==='codex-fixture');
        accountDetails.thresholds.set(row.account_id,{loading:true,route:row});renderAccountDetails();
      });
      assert.equal((await page.locator('.account-details').boundingBox()).height,before.height,'refresh keeps panel geometry');
      assert.equal(await page.locator('[name=close_threshold]').inputValue(),'0');
      assert.equal(await page.locator('[name=allow_credits]').isChecked(),false);
      assert.doesNotMatch(await page.locator('.account-details').innerText(),/正在读取/);
      assert.equal(await page.locator('.account-details-body').evaluate(el=>el.scrollWidth>el.clientWidth),false);
      await page.evaluate(()=>{accountDetails.loading=false;accountDetails.thresholds.get('codex-fixture').loading=false;renderAccountDetails();});
      assert.equal((await page.locator('.account-details').boundingBox()).height,before.height);
    }
    console.log('Stable credits refresh and quota save contracts pass');
  } finally {await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});
