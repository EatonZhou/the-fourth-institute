const assert = require('node:assert/strict');
const {chromium} = require('../../../../management_portal/features/test_framework/tau_runtime/node_modules/playwright');
(async () => {
  const [origin, cookieName, alice, bob] = process.argv.slice(2);
  const browser = await chromium.launch({headless:true});
  try {
    const context = await browser.newContext({viewport:{width:1000,height:800}});
    await context.addCookies([{name:cookieName,value:alice,url:origin}]);
    const page = await context.newPage(), errors=[];
    page.on('pageerror', error=>errors.push(error.message)); page.setDefaultTimeout(7000);
    await page.goto(origin+'/personal-fixture');
    await page.waitForFunction(()=>state.paperPersonalLists?.recent?.length===3);
    const p1='paper_000000000001', p2='paper_000000000002';
    await page.locator('[data-view=favorites]').click();
    await page.waitForFunction(()=>state.paperPersonalLists?.favorites?.length===1);
    assert.equal(await page.locator('[data-layout]').count(),0);
    assert.equal(await page.locator('[data-archive-field] span').textContent(),'文献仓库');
    assert.equal(await page.locator('[data-directory-tools]').isVisible(),false);
    await page.waitForFunction(()=>document.querySelector('[data-paper-tree-toggle] strong') || document.querySelector('[data-status]').textContent);
    assert.equal(await page.locator('[data-status]').textContent(),'');
    assert.equal(await page.locator('[data-paper-tree-toggle] strong').first().textContent(),'General');
    await page.locator('[data-archive]').selectOption('Legacy');
    await page.locator('[data-directory-open=""]').waitFor();
    assert.equal(await page.locator('[data-rows] [data-row]').count(),1,'legacy pointers remain at root');
    page.once('dialog',d=>d.accept('Research'));
    await page.locator('[data-new-archive]').click();
    await page.waitForFunction(()=>document.querySelector('[data-archive]').value==='Research');
    async function folder(name) {
      await page.locator('[data-new-folder]').click();
      await page.locator('[data-portal-prompt-input]').fill(name);
      await page.locator('[data-portal-prompt-accept]').click();
      await page.locator('[data-directory-open]').filter({hasText:name}).waitFor();
    }
    await folder('Robotics');
    await page.locator('[data-directory-open]').filter({hasText:'Robotics'}).click();
    await folder('Planning');
    await page.locator('[data-directory-open]').filter({hasText:'Planning'}).click();
    await folder('Experiments');
    const target=await page.locator('[data-directory-open]').filter({hasText:'Experiments'}).getAttribute('data-directory-open');
    assert((await page.locator('[data-directory] option').allTextContents()).includes('Robotics / Planning / Experiments'));
    await page.locator('[data-view=recent]').click();
    await page.locator(`[data-row="${p2}"] [data-paper-favorite]`).click();
    const checks=page.locator('.paperArchiveMenu input');
    await page.waitForFunction(()=>document.querySelectorAll('.paperArchiveMenu input').length===3);
    assert.equal(await checks.count(),3);
    const research=page.locator('.paperArchiveMenu label').filter({hasText:'Research'});
    await research.locator('input').check();
    await page.keyboard.press('Escape');
    await page.locator('[data-view=favorites]').click();
    await page.locator(`[data-rows] [data-row="${p2}"]`).waitFor();
    await page.locator(`[data-rows] [data-row="${p2}"] [data-paper-favorite]`).click();
    await page.locator('.paperArchiveMenu label').filter({hasText:'Research'}).locator('xpath=following-sibling::button[1]').click();
    await page.locator('.paperArchiveMenu select').selectOption(target);
    await page.getByRole('button',{name:'移入此目录',exact:true}).click();
    await page.waitForFunction(([id,target])=>document.querySelector(`[data-directory-open="${target}"]`) && state.paperPersonalLists?.favorites?.some(p=>p.id===id),[p2,target]);
    await page.keyboard.press('Escape');
    await page.locator('[data-directory]').selectOption(target);
    await page.waitForFunction(()=>document.querySelector('#workspaceMain').textContent.includes('Paper 2'));
    await page.locator('[data-personal-query]').fill('unmatched');
    assert.equal(await page.locator('#workspaceMain .paperRow').count(),0,'middle column follows personal filters');
    await page.locator('[data-personal-clear]').click();
    await page.waitForFunction(()=>document.querySelector('#workspaceMain').textContent.includes('Paper 2'));
    if(process.env.PAPER_REPO_SCREENSHOT) await page.screenshot({path:process.env.PAPER_REPO_SCREENSHOT,fullPage:true});
    // A failed mutation preserves the pointer and remains retryable.
    const endpoint='**/api/tools/execute';
    const failedKeys = [];
    await page.route(endpoint, route => {
      const call = route.request().postDataJSON();
      if (call.tool !== 'builtin:paper' || call.operation !== 'SetPaperFavorite') return route.continue();
      failedKeys.push(call.idempotency_key);
      return route.fulfill({status:503,json:{status:'failed',error:{code:'instruction.owner_unavailable',message:'synthetic write failure'}}});
    });
    await page.locator(`[data-rows] [data-row="${p2}"] [data-paper-favorite]`).click();
    const saved=page.locator('.paperArchiveMenu label').filter({hasText:'Research'}).locator('input');
    // Drive the client's backoff timers while the intercepted HTTP attempts still run in the browser.
    await page.clock.install();
    await saved.uncheck();
    const deadline = Date.now() + 10_000;
    while (await saved.isDisabled()) {
      assert.ok(Date.now() < deadline, 'the retry sequence must return control to the user');
      await page.clock.fastForward(10_000);
      await page.evaluate(() => new Promise(requestAnimationFrame));
    }
    assert.ok(failedKeys.length > 1 && failedKeys[0]);
    assert.equal(new Set(failedKeys).size, 1);
    assert.match(await page.locator('.paperArchiveMenu').innerText(), /synthetic write failure/);
    assert(await saved.isChecked());
    await page.unroute(endpoint);
    await saved.uncheck();
    await page.waitForFunction(()=>state.paperPersonalLists?.favorites?.length===0);
    await page.keyboard.press('Escape');
    assert.equal(await page.locator('[data-rows] [data-row]').count(),0);
    await page.locator('[data-archive]').selectOption('');
    await page.locator(`[data-row="${p1}"]`).waitFor();
    assert.equal(await page.locator('[data-directory-tools]').isVisible(),false);
    await page.evaluate(dict=>{PortalI18n.t=key=>dict[key]?.en||key;dispatchEvent(new CustomEvent('portal:language-changed'));},{...require('../../../../management_portal/static/portal_translations.json'),...require('../../../../management_portal/features/paper/translations.json')});
    assert.equal(await page.locator('[data-archive] option[value=""]').textContent(),'Favorites');
    await page.locator('[data-archive]').selectOption('Legacy');
    await page.locator('[data-directory-open=""]').waitFor();
    assert.equal(await page.locator('[data-directory-open=""]').textContent(),'Repository root directory');
    await page.locator('[data-archive]').selectOption('');
    await page.locator(`[data-row="${p1}"]`).waitFor();
    // Delayed old-account archive responses must not repopulate B's controls or list.
    const archiveList = request => request.url().endsWith('/api/tools/execute')
      && request.postDataJSON()?.operation === 'ListPaperArchives';
    let release;
    const held = new Promise(resolve => { release = resolve; });
    await page.route(endpoint, async route => {
      if (!archiveList(route.request())) return route.continue();
      await held;
      await route.fulfill({json:{status:'committed',result:{archives:[{name:'SECRET_ALICE'}]}}});
    });
    try {
      await page.locator('[data-view=recent]').click();
      await Promise.all([
        page.waitForRequest(archiveList),
        page.locator('[data-view=favorites]').click(),
      ]);
      await page.waitForFunction(()=>state.paperPersonalLists?.favorites?.length===1);
      await context.addCookies([{name:cookieName,value:bob,url:origin}]);
      await page.evaluate(()=>{state.principalId='bob';window.dispatchEvent(new CustomEvent('portal:paper-principal-changed'));});
      const staleResponse = page.waitForResponse(response => archiveList(response.request()));
      release();
      await (await staleResponse).finished();
    } finally {
      release();
      await page.unroute(endpoint);
    }
    await page.waitForFunction(()=>state.paperPersonalLists?.recent?.length===0);
    assert.equal(await page.locator('[data-archive]').textContent(),'');
    assert.equal(await page.locator('[data-rows] [data-row]').count(),0);
    assert.equal(await page.locator('#workspaceMain .paperRow').count(),0);
    assert.equal(await page.evaluate(()=>state.favoriteIds.size),0);
    assert.deepEqual(errors,[]);
    console.log('PASS real cookie HTTP/PG repositories, nested directories, pointer move/remove, legacy/default/recent, filtered center, failed mutation retry, account race');
  } finally {await browser.close();}
})().catch(error=>{console.error(error);process.exitCode=1;});
