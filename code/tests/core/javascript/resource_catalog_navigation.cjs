const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {JSDOM} = require('jsdom');

const root = path.resolve(__dirname, '../../..');
const tick = async () => { for (let i = 0; i < 4; i++) await new Promise(setImmediate); };
const deferred = () => {
  let resolve, reject;
  const promise = new Promise((yes, no) => { resolve = yes; reject = no; });
  return {promise, resolve, reject};
};
const A = 'skill_111111111111', B = 'skill_222222222222';
const record = id => ({resource_id: id, resource_type: 'skill', title: id});

async function check(name) {
  const withList = name.startsWith('list-');
  const queryActions = name.startsWith('query-actions-');
  const tool = name === 'tool-link' ? 'tool_333333333333' : '';
  const grid = name.startsWith('card-grid-');
  const category = grid ? name.slice('card-grid-'.length) : tool ? 'tool' : name === "device-permissions" ? "device" : queryActions ? name.slice('query-actions-'.length) : 'skill';
  const target = tool || (withList ? A : '');
  const dom = new JSDOM(fs.readFileSync(path.join(root, 'management_portal/web/templates/resource_catalog.html'), 'utf8'),
    {url: 'http://fixture/resource/' + category + (target ? '?item=' + target : ''), runScripts: 'outside-only'});
  const w = dom.window, pending = new Map(), opened = [], toasts = [];
  const queries = [];
  let initialLoad, clearFilter;
  pending.set(A, deferred());
  if (withList) pending.set('list', deferred());
  const text = (parts, ...values) => parts.reduce((out, part, i) => out + part + (values[i] ?? ''), '');
  w.PortalI18n = {t: String, text, html: text};
  w.PortalUIPrimitives = {iconHtml: String, escapeHtml: String, objectOf: v => v || {}, asyncStateHtml: v => v.message};
  w.PortalUI = {formatDateTime: String, createDialogController: () => ({open() {}, close() {}}),
    toast: (message, kind) => toasts.push({message, kind})};
  w.PortalSite = {setTitle() {}};
  w.PortalFormControls = {bindFilterDropdown: () => ({open() {}, close() {}}),
    bindFilterSummary: ({onClear}) => { clearFilter = onClear; }};
  const toolReads = [];
  w.PortalCatalogTools = {mount: () => ({loadType: async () => {}, loading() {}})};
  w.PortalInstructionClient = {execute: (name, args) => {
    if (grid && name === 'QueryResourceCatalog') {
      queries.push([args.resource_types[0], args.cursor]);
      const card = id => ({resource_id: category + '_' + id, resource_type: category,
        title: category, source: {modified_at: '2026-12-20'}, attributes: {mount_type: 'mcp', revision: 2, file_count: 2, node_count: 2, importance: 8,
          project_ids: id.startsWith('2') ? ['A', 'B', 'B'] : ['A']}});
      const first = card('111111111111');
      return Promise.resolve({resources: args.cursor ? [first, card('222222222222')] : [first],
        next_cursor: args.cursor ? '' : 'next', total: 2});
    }
    if (tool && name === 'QueryResourceCatalog') return Promise.resolve({resources: [], total: 0});
    if (tool && name === 'ReadResource') {
      toolReads.push(args.address);
      return Promise.resolve({text: JSON.stringify({resource_id: tool, resource_type: 'tool'})});
    }
    assert.ok(['QueryResourceCatalog', 'GetCatalogRecord'].includes(name), name);
    if (queryActions && name === 'QueryResourceCatalog') {
      queries.push([args.resource_types[0], args.q, args.projects?.[0] || '']);
      return Promise.resolve({resources: [], total: 0});
    }
    const id = name === 'QueryResourceCatalog' ? 'list' : args.resource_id;
    assert.ok(pending.has(id), 'unexpected request: ' + id);
    return pending.get(id).promise;
  }};
  w.PortalComponentRecovery = {create: options => ({
    guard: fn => fn(),
    run() {
      if (withList || tool || grid) {
        initialLoad = options.onReady();
        initialLoad.catch(() => {});
      }
    },
    isUnavailable: error => error.code === 'resource_service_unavailable',
  })};
  function host(options) {
    let current = {status: 'empty', resourceId: ''};
    return {
      snapshot: () => current,
      open(resource) {
        current = {status: 'loading', resourceId: resource.resourceId};
        opened.push(resource.resourceId);
        options.onStateChange?.(current, 'loading');
        if (tool) return options.load(resource);
      },
      close() {
        if (current.status !== 'empty') {
          current = {status: 'empty', resourceId: ''};
          options.onClose?.();
        }
      },
    };
  }
  w.eval(fs.readFileSync(0, 'utf8'));
  if (queryActions) {
    w.eval(fs.readFileSync(path.join(root, 'management_portal/static/portal_resource_detail.js'), 'utf8'));
  }
  w.PortalResourceDetail = {
    createDetailHistory: queryActions ? w.PortalResourceDetail.createDetailHistory
      : () => ({acceptCurrent() {}, replace() {}, open() {}, close() {}}),
    createFrameHost: host, createLocalHost: host,
  };
  let localHost;
  const writes = [];
  if (category === 'device') {
    w.PortalResourceDetail.createLocalHost = options => {
      localHost = options;
      return {markChanged() {}, snapshot: () => ({status: 'empty'})};
    };
    w.PortalUIPrimitives.randomUUID = () => "test";
    w.PortalUI.runMutation = async options => { const result = await options.run(); await options.onSuccess?.(result); };
    w.PortalInstructionClient.execute = async (action, args) => { writes.push([action, args]); return {}; };
    w.PortalResourceRegistrationService = {register: async fields => {
      writes.push(['register', fields]); return {resource_id: 'device_111111111111'};
    }};
  }
  const navigate = id => {
    w.history.replaceState({}, '', '/resource/skill' + (id ? '?item=' + id : ''));
    w.dispatchEvent(new w.PopStateEvent('popstate'));
  };
  try {
    w.eval(fs.readFileSync(path.join(root, 'management_portal/static/portal_collection_board.js'), 'utf8'));
    w.eval(fs.readFileSync(path.join(root, 'management_portal/static/resource_catalog.js'), 'utf8'));
    if (grid) {
      await initialLoad;
      const doc = w.document;
      const cards = () => doc.querySelectorAll('.portalProjectGroup .portalProjectItems .portalCollectionCard');
      assert.equal(cards().length, 1);
      const first = cards()[0];
      const id = category + '_111111111111';
      assert.equal(first.querySelector('[data-resource-favorite]').dataset.resourceFavorite, id);
      assert.equal(first.querySelector('.cardResourceId').textContent, '111111111111');
      assert.equal(first.querySelector('.cardType').textContent, category);
      assert.equal(first.querySelectorAll('.cardImportance .is-filled').length, 4);
      assert.equal(first.querySelector('button[data-resource-open]').dataset.resourceOpen, id);
      assert.ok(cards()[0].querySelector('.portalCollectionBadge').textContent.includes(category === 'tool' ? 'MCP' : '2'));
      doc.querySelector('[data-resource-project-toggle]').click();
      assert.ok(doc.querySelector('.portalProjectGroup.collapsed'));
      const more = doc.getElementById('resourceLoadMore');
      assert.equal(more.hidden, false);
      more.click();
      await tick();
      assert.deepEqual(queries, [[category, undefined], [category, 'next']]);
      const group = name => doc.querySelector(`[data-resource-project="${name}"]`);
      assert.equal(group('A').querySelectorAll('.card').length, 2, 'overlapping pages must not duplicate cards');
      assert.equal(group('B').querySelectorAll('.card').length, 1, 'each project gets a single copy of a shared item');
      assert.equal(group('B').querySelector('button[data-resource-open]').dataset.resourceOpen, category + '_222222222222');
      assert.equal(more.hidden, true);
      return;
    }
    if (tool) {
      await initialLoad;
      await tick();
      assert.deepEqual(opened, [tool]);
      assert.deepEqual(toolReads, [tool]);
      return;
    }
    if (category === 'device') {
      const id = "device_111111111111";
      const doc = w.document;
      const register = doc.getElementById("deviceRegisterForm");
      assert.equal(register.elements.scope_mode, undefined);
      register.elements.namedItem("name").value = "lab";
      register.dispatchEvent(new w.Event("submit", {cancelable: true, bubbles: true}));
      await tick();
      assert.ok(!("use_scope" in writes[0][1]));
      const resource = {resource_id: id, name: "lab", device_kind: "device"};
      localHost.onLoading({resourceId: id, payload: resource});
      const present = allowed => localHost.present({record: resource, resolution: {record: resource,
        access_methods: {ssh: {host: "lab", can_open_terminal: allowed, can_test: true,
          can_manage_credential: false}}}});
      present(true);
      assert.equal(doc.querySelector("[data-device-scope], [data-device-ssh-password-form]"), null);
      assert.ok(doc.querySelector("[data-device-terminal-open]"));
      present(false);
      assert.equal(doc.querySelector("[data-device-terminal-open]"), null);
      assert.ok(doc.querySelector("[data-device-ssh-test]"));
      return;
    }
    if (queryActions) {
      const doc = w.document, field = doc.getElementById('resourceQuery');
      const select = () => {
        const radio = doc.createElement('input');
        radio.name = 'resourceProject'; radio.value = 'fixture-project';
        doc.getElementById('resourceProjectOptions').appendChild(radio);
        radio.dispatchEvent(new w.Event('change', {bubbles: true}));
      };
      for (const [term, project, action] of [
        ['select', 'fixture-project', select],
        ['clear', '', clearFilter],
        ['reload', '', () => doc.getElementById('resourceReload').click()],
      ]) {
        queries.length = 0;
        field.value = term;
        field.dispatchEvent(new w.Event('input', {bubbles: true}));
        action();
        await new Promise(resolve => w.setTimeout(resolve, 350));
        assert.deepEqual(queries, [[category, term, project]]);
        const url = new URL(w.location.href);
        assert.equal(url.searchParams.get('q'), term);
        assert.equal(url.searchParams.get('project') || '', project);
      }
      return;
    }
    if (!withList) navigate(A);
    if (withList) {
      if (name === 'list-close') navigate('');
      pending.get('list').resolve({resources: [], total: 0});
      await tick();
      if (name === 'list-close') pending.get(A).resolve(record(A));
      else if (name === 'list-service-unavailable') {
        const error = Object.assign(new Error('ResourceService unavailable'), {code: 'resource_service_unavailable'});
        pending.get(A).reject(error);
        await assert.rejects(initialLoad, error);
        assert.deepEqual(toasts, [], 'service recovery owns service outages');
        assert.deepEqual(opened, []);
        return;
      }
      else pending.get(A).reject(Object.assign(new Error('Resource not found'), {status: 404}));
      await initialLoad;
      await tick();
      assert.deepEqual(opened, [], 'the collection response must not reopen a dismissed detail');
      assert.equal(w.document.getElementById('resourceCount').textContent, '0 项', 'detail failure must preserve the loaded collection');
      assert.equal(toasts.length, name === 'list-close' ? 0 : 1);
      if (name === 'list-detail-failure') assert.equal(toasts[0].message, 'Resource not found');
    } else if (name === 'close') {
      navigate('');
      pending.get(A).resolve(record(A));
      await tick();
      assert.deepEqual(opened, [], 'closing a pending detail must not reopen it');
    } else if (name === 'filter') {
      const query = w.document.getElementById('resourceQuery');
      query.value = 'new search';
      query.dispatchEvent(new w.Event('input'));
      pending.get(A).resolve(record(A));
      await tick();
      assert.deepEqual(opened, [], 'a new filter invalidates the pending detail before debounce');
    } else if (name === 'latest' || name === 'stale-error') {
      pending.set(B, deferred());
      navigate(B);
      pending.get(B).resolve(record(B));
      await tick();
      if (name === 'latest') pending.get(A).resolve(record(A));
      else pending.get(A).reject(new Error('old lookup denied'));
      await tick();
      assert.deepEqual(opened, [B], 'the latest detail alone owns the surface');
      assert.deepEqual(toasts, [], 'stale errors must not replace current navigation');
    } else if (name === 'failure-retry') {
      pending.get(A).reject(Object.assign(new Error('Resource not found'), {status: 404}));
      await tick();
      assert.equal(toasts.length, 1, 'current inaccessible detail must report its failure');
      assert.equal(toasts[0].message, 'Resource not found');
      assert.equal(toasts[0].kind, 'error');
      assert.deepEqual(opened, []);
      pending.set(A, deferred());
      navigate(A);
      pending.get(A).resolve(record(A));
      await tick();
      assert.deepEqual(opened, [A], 'an explicit retry reads the resource again');
    } else assert.fail('unknown case: ' + name);
  } finally { w.close(); }
}
check(process.argv[2]).then(() => console.log(process.argv[2] + ': passed')).catch(error => {
  console.error(error); process.exitCode = 1;
});
