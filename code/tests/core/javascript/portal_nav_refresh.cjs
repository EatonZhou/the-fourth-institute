'use strict';
const { staticPath: fixtureStaticPath } = require("../../support/frontend_fixture_paths.cjs");

const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {chromium} = require("../../../management_portal/features/test_framework/tau_runtime/node_modules/playwright");
const {PORTAL_COMPONENTS_STYLES} = require('./portal_components_styles.cjs');
const root = path.resolve(__dirname, '../../../management_portal/static');

(async () => {
  const browser = await chromium.launch({headless: true});
  try {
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
      return route.fulfill({contentType: 'text/html', body: '<!doctype html><html><body><nav data-portal-nav></nav><main>Destination</main></body></html>'});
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
    await page.locator('[data-module-link="workbenches"]').focus();
    await page.evaluate(() => {
      window.retainedLink = document.activeElement;
      typeReplies.shift()({types: [{state: 'enabled', catalog_section: 'article', catalog_order: 1}]});
    });
    await page.waitForFunction(() => PortalNav.secondaryItems('resource').some(item => item.id === 'article'));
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
