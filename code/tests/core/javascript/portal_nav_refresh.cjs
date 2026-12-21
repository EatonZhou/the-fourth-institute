'use strict';
const { staticPath: fixtureStaticPath } = require("../../support/frontend_fixture_paths.cjs");

const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {chromium} = require("../../../management_portal/features/test_framework/tau_runtime/node_modules/playwright");
const {PORTAL_COMPONENTS_STYLES} = require('./portal_components_styles.cjs');
const root = path.resolve(__dirname, '../../../management_portal/static');

async function checkWelcome(browser) {
  const context = await browser.newContext();
  const errors = [];
  context.on('weberror', error => errors.push(error.error().stack || error.error().message));
  await context.addInitScript({content: fs.readFileSync(fixtureStaticPath('portal_site.js'), 'utf8') +
    '({site_name: "Fixture", storage_namespace: "welcome-test"});'});
  context.setDefaultTimeout(5000);
  let username = 'alice', fail = false;
  const dismissed = new Set();
  const writes = [];
  let resume;
  const pending = new Promise(resolve => { resume = resolve; });
  let created_at = new Date().toISOString();
  const preferences = () => ({onboarding: {welcome_dismissed: dismissed.has(username)}});
  const scripts = ['portal_state', 'portal_text', 'portal_translations', 'portal_i18n', 'portal_theme',
    'portal_api', 'portal_instruction_client', 'portal_ui_primitives', 'portal_overlay', 'portal_identity', 'portal_nav'];
  await context.route('**/*', async route => {
    const request = route.request();
    const name = new URL(request.url()).pathname;
    if (request.resourceType() === 'eventsource') return route.fulfill({status: 204});
    if (name === '/api/me') return route.fulfill({json: {username, access: {created_at}, preferences: preferences()}});
    if (name === '/resource/skill') return route.fulfill({path: path.join(root, '../web/templates/resource_catalog.html')});
    if (name === '/static/portal_resource_routes.js') return route.fulfill({
      path: process.env.PORTAL_TEST_RESOURCE_ROUTES, contentType: 'text/javascript'});
    if (name === '/guide') return route.fulfill({contentType: 'text/html', body: 'Guide'});
    if (name === '/__portal_router/preference') return route.fulfill({json: {}});
    if (name === '/api/instructions/execute') {
      const call = request.postDataJSON();
      if (call.instruction === 'UpdatePortalPreferences') {
        writes.push(call.arguments.preferences);
        await pending;
        if (fail) return route.fulfill({status: 503, json: {error: 'unavailable'}});
        if (call.arguments.preferences.onboarding?.welcome_dismissed) dismissed.add(username);
      }
      return route.fulfill({json: {status: 'committed', result: {preferences: preferences()}}});
    }
    if (name.startsWith('/static/')) {
      const file = fixtureStaticPath(name.slice(8));
      return fs.existsSync(file) ? route.fulfill({path: file}) : route.fulfill({status: 404});
    }
    if (name.startsWith('/api/')) return route.fulfill({json: {}});
    return route.fulfill({contentType: 'text/html', body: `<!doctype html><body><div class="portalUser"></div>
      <script>
        window.requestIdleCallback = () => {};
        const send = window.fetch;
        window.fetch = (url, options) => {
          if (options?.body && JSON.parse(options.body).instruction === 'UpdatePortalPreferences')
            window.keptAlive = options.keepalive;
          return send(url, options);
        };
      </script>
      ${scripts.map(name => `<script src="/static/${name}.js"></script>`).join('')}`});
  });
  const page = await context.newPage();
  const other = await context.newPage();
  const card = '[data-portal-welcome]';
  const close = '[data-portal-welcome-dismiss]';
  const ready = tab => tab.waitForFunction(user => document.querySelector('[data-portal-user-name]')?.textContent === user, username)
    .catch(error => { assert.deepEqual(errors, []); throw error; });
  const restore = () => page.evaluate(() => new Promise(resolve => {
    window.addEventListener('portal:history-restored', () => resolve(), {once: true});
    window.dispatchEvent(new PageTransitionEvent('pageshow', {persisted: true}));
  }));
  await page.goto('http://navigation.fixture.invalid/');
  await other.goto('http://navigation.fixture.invalid/lineage');
  await other.waitForSelector(card);
  await page.click(close);
  assert.equal(await page.locator(card).count(), 0, 'dismiss before the server responds');
  await other.waitForSelector(card, {state: 'detached', timeout: 2000});
  resume();
  await page.waitForFunction(() => PortalIdentity.preferences().onboarding.welcome_dismissed);
  assert.equal(await page.evaluate(() => window.keptAlive), true);
  assert.deepEqual(writes, [{onboarding: {welcome_dismissed: true}}]);
  await page.reload();
  await ready(page);
  assert.equal(await page.locator(card).count(), 0);
  assert.equal(await page.locator('[data-portal-guide-link]').count(), 1);
  username = 'bob';
  await restore();
  assert.equal(await page.locator(card).isVisible(), true);
  username = 'alice';
  await restore();
  assert.equal(await page.locator(card).count(), 0);
  username = 'bob';
  await page.goto('http://navigation.fixture.invalid/resource/skill');
  await ready(page);
  fail = true;
  await page.locator('.resourceSectionPageHeader').evaluate(header => header.style.minHeight = '175px');
  for (const width of [1240, 375]) {
    await page.setViewportSize({width, height: 760});
    for (const target of ['#portalWelcomeTitle', close]) {
      assert.ok(await page.locator(target).evaluate(element => {
        const rect = element.getBoundingClientRect();
        return rect.left >= 0 && rect.right <= innerWidth &&
          element.contains(document.elementFromPoint(rect.left + rect.width / 2, rect.top + rect.height / 2));
      }), `${target} must be above the expanded resource header at ${width}px`);
    }
  }
  const rejected = page.waitForResponse(response => response.status() === 503);
  await page.click(close);
  await rejected;
  assert.equal(await page.locator(card).count(), 0);
  assert.equal(await page.getByText('关闭失败，请重试').count(), 0);
  await page.reload();
  await ready(page);
  assert.equal(await page.locator(card).count(), 0, 'offline dismissal survives reload');
  assert.equal(writes.length, 2, 'no immediate retry loop');
  fail = false;
  await page.clock.setFixedTime(new Date(Date.now() + 65000));
  await restore();
  await page.waitForFunction(() => PortalIdentity.preferences().onboarding.welcome_dismissed);
  assert.ok(dismissed.has('bob'));
  dismissed.delete('bob');
  created_at = new Date(Date.now() - 3600000).toISOString();
  await page.goto('http://navigation.fixture.invalid/');
  await ready(page);
  assert.equal(await page.locator(card).count(), 1, 'a recreated account has its own welcome');
  const [guide] = await Promise.all([page.waitForEvent('popup'), page.click('[data-portal-welcome-open]')]);
  assert.equal(new URL(guide.url()).pathname, '/guide');
  await page.waitForSelector(card, {state: 'detached'});
  await page.waitForFunction(() => PortalIdentity.preferences().onboarding.welcome_dismissed);
  assert.ok(dismissed.has('bob'));
  username = 'carol';
  await page.goto('http://navigation.fixture.invalid/');
  await ready(page);
  await page.evaluate(() => {
    window.PortalConversationStore = {subscribe: () => () => {}};
    window.PortalNav = {...PortalNav, personalAssistantTarget: async () => window.target || null,
      loadChatWorkspace: async () => {}};
    window.PortalChatWorkspace = {panelPackage: {create({root}) {
      root.textContent = 'Chat ready';
      return {destroy() {}, setPresented() {}};
    }}};
  });
  const open = page.locator('[data-portal-welcome-assistant]');
  await open.click();
  await page.waitForFunction(() => !document.querySelector('[data-portal-welcome-assistant]')?.disabled);
  assert.ok(await page.locator('[data-portal-welcome-status]').isVisible());
  assert.equal(dismissed.has('carol'), false);
  await page.evaluate(() => { window.target = {resident_id:'resident_0123456789ab',lineage_id:'lineage_0123456789ab',title:'Assistant'}; });
  await open.click();
  await page.waitForSelector(card, {state:'detached'});
  await page.waitForFunction(() => PortalIdentity.preferences().onboarding.welcome_dismissed);
  assert.ok(dismissed.has('carol'));
  assert.equal(await page.locator('[data-personal-assistant-chat]').innerText(), 'Chat ready');
  assert.deepEqual(errors, []);
  await context.close();
}

(async () => {
  const browser = await chromium.launch({headless: true});
  try {
    if (process.argv[2] === 'welcome') return await checkWelcome(browser);
    const page = await browser.newPage({viewport: {width: 1440, height: 900}});
    const errors = [], clicks = [];
    let pageCatalogRequests = 0;
    page.on('pageerror', error => errors.push(error.message));
    await page.exposeFunction('recordClick', hit => clicks.push(hit));
    await page.route('**/*', route => {
      const name = new URL(route.request().url()).pathname;
      if (name === '/api/instructions/execute' && route.request().postDataJSON().instruction === 'ListNavigationPages') {
        assert.match(route.request().headers()['x-portal-request-id'], /^[a-z0-9-]+$/);
        pageCatalogRequests++;
        return pageCatalogRequests === 1
          ? route.fulfill({status: 401, json: {error: 'Authentication required'}})
          : route.fulfill({json: {status: 'committed', result: {paths: ['/development']}}});
      }
      if (name === '/static/portal_resource_routes.js') return route.fulfill({
        body: fs.readFileSync(process.env.PORTAL_TEST_RESOURCE_ROUTES), contentType: 'text/javascript'});
      if (name.startsWith('/static/')) return route.fulfill({body: fs.readFileSync(name === '/static/wall.css' ? path.join(root, '../features/wall/static/wall.css') : fixtureStaticPath(name.slice(8))),
        contentType: name.endsWith('.css') ? 'text/css' : 'text/javascript'});
      return route.fulfill({contentType: 'text/html', path: process.env.PORTAL_TEST_SHELL});
    });
    const setup = async (username = "", directory = false) => {
      await page.goto('http://navigation.fixture.invalid/development');
      if (directory) await page.evaluate(() => history.replaceState(null, "", "/workbenches"));
      for (const name of ['portal_design_system', 'portal_themes', ...PORTAL_COMPONENTS_STYLES]) await page.addStyleTag({url: `/static/${name}.css`});
      for (const name of ['portal_text', 'portal_state', 'portal_translations', 'portal_i18n', 'portal_api', 'portal_instruction_client', 'portal_ui_primitives', 'portal_overlay', 'portal_theme']) await page.addScriptTag({url: `/static/${name}.js`});
      await page.evaluate(username => {
        window.catalogReplies = [];
        window.typeReplies = [];
        const {execute} = window.PortalInstructionClient;
        window.PortalInstructionClient = {execute: (name, ...args) => {
          if (name === 'ListNavigationPages') return execute(name, ...args);
          if (name === 'ListWorkbenchEntries') return new Promise(resolve => catalogReplies.push(resolve));
          return new Promise(resolve => typeReplies.push(resolve));
        }};
        window.PortalIdentity = {peek: () => ({username}), load: async () => ({username})};
        window.PortalCompatibility = {...window.PortalCompatibility,
          identifier: () => 'application/x-portal-nav-fixture'};
        window.PortalConversationStore = {};
        window.PortalAgentInbox = {mount() {}};
        window.PortalUIPrimitives.loadAsset = async () => {};
        document.addEventListener('click', event => recordClick({tag: event.target.tagName,
          module: event.target.closest('[data-module-link]')?.dataset.moduleLink || null}), true);
      }, username);
      await page.addScriptTag({url: '/static/portal_nav.js'});
      await page.locator('[data-module-link="workbenches"]').waitFor();
    };
    const completeCatalog = async items => page.evaluate(items => {
      catalogReplies.shift()({builtins: {}, workbenches: items});
    }, items);
    const app = {workbench_id: 'workbench_fixture', title: 'Published app', url: '/workbenches/view?id=workbench_fixture',
      published_revision: 1, navigation: 'top'};

    if (process.argv[2] === 'secondary-pointer') {
      await setup();
      await completeCatalog([app, {...app, workbench_id: 'workbench_second', title: 'Second published workbench'},
        {...app, workbench_id: 'workbench_third', title: 'Third published workbench'}]);
      await page.waitForFunction(() => PortalNav.secondaryItems('workbenches').length === 4);
      await page.addStyleTag({url: '/static/wall.css'});
      await page.evaluate(() => {
        // WALL's flex host gives an unpositioned fixed popover a static
        // position at the top of the page, even when appended last.
        document.body.classList.add('wallPage');
        window.pointerTargets = [];
        for (const type of ['pointerdown', 'pointerup', 'click']) {
          document.addEventListener(type, event => pointerTargets.push({type,
            module: event.target.closest('[data-module-link]')?.dataset.moduleLink || null,
            secondary: event.target.closest('[data-portal-secondary-item]')?.dataset.portalSecondaryItem || null}), true);
        }
        // Keep the first animation frame pending while a real pointer click
        // focuses its link. No popup may intercept the release in this interval.
        window.pendingFrames = [];
        window.requestAnimationFrame = callback => pendingFrames.push(callback);
      });
      const target = page.locator('[data-module-link="workbenches"]');
      const rect = await target.boundingBox();
      const x = rect.x + rect.width / 2, y = rect.y + rect.height / 2;
      await page.mouse.move(x, y);
      await page.mouse.down();
      const duringPress = await page.evaluate(({x, y}) => ({
        hit: document.elementFromPoint(x, y)?.closest('[data-module-link]')?.dataset.moduleLink || null,
        popover: document.querySelector('#portalSecondaryNavPopover')?.getBoundingClientRect().toJSON(),
        events: pointerTargets,
      }), {x, y});
      await page.mouse.up();
      assert.ok(duringPress.popover?.width > 0, 'focus opens the hydrated secondary menu');
      assert.equal(duringPress.hit, 'workbenches', JSON.stringify(duringPress));
      await page.waitForURL('**/workbenches', {timeout: 2000});
      assert.equal(clicks.at(-1).module, 'workbenches');
      assert.deepEqual(errors, []);
      console.log('secondary navigation stays clear of the native pointer release before the next frame');
      return;
    }

    if (process.argv[2] === 'ordering') {
      await setup('fixture');
      await completeCatalog([app]);
      await page.locator('[data-module-link="workbench_fixture"]').waitFor();
      await page.evaluate(() => {
        const second = document.createElement('nav');
        second.dataset.portalNav = '';
        document.body.appendChild(second);
        PortalNav.render(second);
        document.querySelectorAll('[data-portal-nav]').forEach(root => {
          PortalNav.render(root); PortalNav.render(root);
        });
        window.savedOrders = [];
        PortalState.write = (_page, _user, value) => savedOrders.push(value.itemOrder);
      });
      const first = page.locator('[data-portal-nav]').first();
      await first.locator('[data-module-link="workbench_fixture"]').dragTo(first.locator('[data-module-link="resource"]'),
        {targetPosition: {x: 2, y: 5}});
      await page.waitForFunction(() => savedOrders.length > 0);
      const state = await page.evaluate(() => ({savedOrders, orders: [...document.querySelectorAll('[data-portal-nav]')]
        .map(root => [...root.querySelectorAll('[data-module-link]')].map(link => link.dataset.moduleLink))}));
      assert.equal(state.savedOrders.length, 1, 'refresh does not duplicate drag handlers or persistence');
      assert.equal(state.orders[0][0], app.workbench_id, 'newly hydrated links participate in drag ordering');
      assert.deepEqual(state.orders[0], state.orders[1], 'other mounted navigations follow the same order');
      assert.deepEqual(errors, []);
      console.log('navigation refresh preserves drag ordering without duplicate handlers');
      return;
    }

    await setup();
    const pageTarget = await page.evaluate(async () => {
      const handleCurrent = async target => target.pathname === '/development';
      const failure = await PortalNav.openPage('/development', {handleCurrent}).catch(error => error.code);
      const success = await PortalNav.openPage('/development?view=wall#graph', {handleCurrent});
      const unknown = await PortalNav.openPage('/unregistered', {handleCurrent}).catch(error => error.code);
      return {failure, success, unknown};
    });
    assert.deepEqual(pageTarget, {
      failure: 'portal.page_unavailable',
      success: {opened: true, mode: 'local', url: '/development?view=wall#graph'},
      unknown: 'portal.page_url',
    });
    assert.equal(pageCatalogRequests, 2, 'the catalog retries after 401 and reuses the successful result');
    assert.ok(page.url().endsWith('/development'), 'a rejected page lookup keeps the mounted page');
    const link = page.locator('[data-module-link="workbenches"]');
    const rect = await link.boundingBox();
    await page.mouse.move(rect.x + rect.width / 2, rect.y + rect.height / 2);
    await page.mouse.down();
    // Real asynchronous catalog hydration completes while a native click is in flight.
    await completeCatalog([app]);
    await page.locator('[data-module-link="workbench_fixture"]').waitFor();
    await page.mouse.up();
    try { await page.waitForURL('**/workbenches', {timeout: 2000}); }
    catch { assert.fail(`catalog hydration discarded the pressed navigation link: ${JSON.stringify(clicks)}`); }
    assert.equal(clicks.at(-1).module, 'workbenches');

    await setup('reader', true);
    await page.evaluate(() => { window.directoryResult = PortalNav.workbenchEntries(); });
    assert.equal(await page.evaluate(() => catalogReplies.length), 1, 'directory and header share startup');
    await completeCatalog([app]);
    assert.equal(await page.evaluate(async () => (await directoryResult).workbenches[0].title), app.title);
    await page.evaluate(() => {
      window.dispatchEvent(new Event("portal:workbenches-changed"));
      window.addEventListener("portal:permissions-changed", event => {
        window.directoryResult = PortalNav.workbenchEntries(event);
      }, {once:true});
      window.dispatchEvent(new Event("portal:permissions-changed"));
    });
    assert.equal(await page.evaluate(() => catalogReplies.length), 2);
    await page.evaluate(() => catalogReplies.pop()({workbenches: []}));
    await completeCatalog([app]);
    assert.equal(await page.locator('[data-module-link="workbench_fixture"]').count(), 0,
      'a late publication read must not restore a revoked workbench');

    await setup();
    await completeCatalog([app]);
    await page.locator('[data-module-link="workbench_fixture"]').waitFor();
    assert.equal(await page.evaluate(() => typeReplies.length), 0, 'unopened resource menu needs no type catalog');
    await page.locator('[data-module-link="resource"]').focus();
    await page.keyboard.press('ArrowDown');
    assert.equal(await page.evaluate(() => typeReplies.length), 1, 'first resource interactions share one read');
    const sections = ['knowledge','skill','repo','article','experiment','device','tool','report','backup'];
    const links = page.locator('[data-portal-secondary-nav="resource"] .portalSecondaryNavItem');
    assert.deepEqual(await links.evaluateAll(all => all.map(a => a.dataset.portalSecondaryItem)), sections,
      'the first frame includes all installed resources before ListResourceTypes resolves');
    const retained = await page.evaluate(async () => {
      const trigger = document.activeElement;
      const links = [...document.querySelectorAll('[data-portal-secondary-nav="resource"] a')];
      const types = window.__PORTAL_FRONTEND__.resource_sections.map(row => ({...row, state: 'enabled'}));
      typeReplies.shift()({types: [...types.reverse(), types[0]]});
      await new Promise(requestAnimationFrame);
      return trigger === document.activeElement && links.every(a => a.isConnected);
    });
    assert.equal(retained, true, 'unchanged type data does not replace the open menu');
    await page.evaluate(() => dispatchEvent(new Event('portal:resource-types-changed')));
    await page.locator('[data-module-link="workbenches"]').focus();
    await page.evaluate(() => {
      window.retainedLink = document.activeElement;
      typeReplies.shift()({types: [{state: 'enabled', catalog_section: 'article', catalog_order: 1}]});
    });
    await page.waitForFunction(() => PortalNav.secondaryItems('resource').length === 2);
    assert.deepEqual(await page.evaluate(() => PortalNav.secondaryItems('resource').map(row => row.id)), ['article','backup']);
    assert.equal(await page.evaluate(() => retainedLink === document.activeElement), true, 'resource hydration preserves focus');
    await page.evaluate(() => dispatchEvent(new Event('portal:workbenches-changed')));
    await completeCatalog([{...app, title: 'Renamed app'}]);
    await page.getByText('Renamed app', {exact: true}).first().waitFor();
    assert.equal(await page.evaluate(() => retainedLink === document.activeElement), true, 'catalog refresh preserves focus');
    await page.evaluate(() => dispatchEvent(new Event('portal:workbenches-changed')));
    await completeCatalog([]);
    await page.locator('[data-module-link="workbench_fixture"]').waitFor({state: 'detached'});
    assert.equal(await page.evaluate(() => retainedLink === document.activeElement), true, 'removing a different entry preserves focus');
    await page.keyboard.press('ArrowDown');
    await page.locator('#portalSecondaryNavPopover:not([hidden])').waitFor();
    await page.keyboard.press('Escape');
    assert.equal(await page.evaluate(() => retainedLink === document.activeElement), true, 'Escape still restores the mounted trigger');
    assert.deepEqual(errors, []);
    console.log('navigation refresh preserves native clicks and keyboard focus');
  } finally { await browser.close(); }
})().catch(error => { console.error(error); process.exitCode = 1; });
