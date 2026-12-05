const assert = require('node:assert/strict');
const fs = require('node:fs'), vm = require('node:vm');
const {JSDOM} = require('jsdom');
const dom = new JSDOM('<main></main>', {url: 'http://portal.invalid/'});
const {window} = dom, calls = [];
let apis = [];
let failRoutes = true;
const offered = (protocols, kind = 'openai_compatible_chat') => [...new Set([kind === 'openai_compatible_chat' ? 'openai_chat' : kind, ...Object.keys(protocols || {})])];
const nativeProtocols = ['openai_chat', 'openai_responses', 'anthropic_messages'];
const routes = api => [
  {account_id: api.api_id, provider: 'provider_api'},
  ...[['codex', 'openai_responses'], ['claude', 'anthropic_messages'], ['kimi', 'openai_chat'],
    ['opencode', 'openai_chat'], ['dsh', 'anthropic_messages']].filter(([provider, protocol]) => ['codex', 'claude'].includes(provider) || offered(api.protocols, api.kind).includes(protocol))
    .map(([provider]) => ({account_id: `${api.api_id}-${provider}`, provider})),
];
window.PortalI18n = {t: (text, values = {}) => text.replace(/\{(p\d+)\}/g, (_, key) => values[key])};
window.PortalUI = {createDialogController: ({modal, onClose}) => ({
  open: () => modal.setAttribute('open', ''), close: onClose, destroy() {},
})};
window.PortalInstructionClient = {execute: async (name, args) => {
  calls.push({name, args: JSON.parse(JSON.stringify(args))});
  switch (name) {
    case 'ListProviders': return {providers: [
      {provider: 'codex', title: 'Codex', kinds: ['subscription_login', 'api_profile'], api_protocol: 'openai_responses', api_upstream_protocols: nativeProtocols},
      {provider: 'claude', title: 'Claude Code', kinds: ['subscription_login', 'api_profile'], api_protocol: 'anthropic_messages', api_upstream_protocols: nativeProtocols},
      {provider: 'opencode', title: 'OpenCode', kinds: ['service', 'api_profile'], api_protocol: 'openai_chat'},
      {provider: 'kimi', title: 'Kimi Code', kinds: ['service', 'api_profile'], api_protocol: 'openai_chat'},
      {provider: 'dsh', title: 'DeepSeek Harness', kinds: ['api_profile'], api_protocol: 'anthropic_messages'},
      {provider: 'provider_api', title: 'Model API', kinds: ['api_profile'], api_protocol: ''}]};
    case 'ListProviderAccounts': return {accounts: []};
    case 'ListModelApis': return {apis: apis.map(api => ({...api, aibackend: {manage: true}}))};
    case 'CreateModelApi': {
      apis = [{...args, harness_protocols: offered(args.protocols, args.kind), version: 1}];
      if (failRoutes) throw Object.assign(new Error('routes unavailable'), {details: {reason: 'model_api.routes_incomplete', api_id: args.api_id}});
      return {api: apis[0], accounts: routes(apis[0])};
    }
    case 'UpdateModelApi': {
      const index = apis.findIndex(api => api.api_id === args.api_id);
      apis[index] = {...apis[index], ...args.changes, version: apis[index].version + 1};
      apis[index].harness_protocols = offered(apis[index].protocols, apis[index].kind);
      return {api: apis[index], version: apis[index].version, accounts: routes(apis[index])};
    }
    case 'RegisterProviderAccount':
      return {registration: {...args}};
    case 'GetProviderAccountSetup': return {setup: {provider: args.account_id, enabled: true, runtime_ready: true,
      login_state: 'not_applicable', default_model: 'gpt-test', models: ['gpt-test']}};
    default: throw Error(name);
  }
}};
const context = vm.createContext({window, document: window.document, Node: window.Node, AbortController, setTimeout, clearTimeout, setInterval, clearInterval, URL});
vm.runInContext(fs.readFileSync('management_portal/static/portal_management_backend.js', 'utf8').replaceAll('export ', ''), context);
const flush = async () => {for (let n = 0; n < 6; n++) await new Promise(resolve => setImmediate(resolve));};
const click = text => {const b = [...window.document.querySelectorAll('button')].find(el => el.textContent === text); assert(b && !b.disabled, text); b.click();};
const submit = form => form.dispatchEvent(new window.Event('submit', {bubbles: true, cancelable: true}));
const toggle = input => { input.checked = !input.checked; input.dispatchEvent(new window.Event('change')); };
const choices = select => [...select.options].map(option => option.value);
const enabledChoices = select => [...select.options].filter(option => !option.disabled).map(option => option.value);
const last = name => calls.filter(c => c.name === name).at(-1).args;
(async () => {
  const panel = await context.mount(window.document.querySelector('main'), {me: {access: {user_category: 'portal_admin', allows: {RegisterProviderAccount: true, CreateModelApi: true, CheckModelApi: true, BrowseProviderAccountDirectories: true}}}});
  click('新增模型 API');
  let form = window.document.querySelector('dialog form');
  form.elements.api_id.value = 'gateway'; form.elements.base_url.value = 'https://gateway.invalid/v1';
  form.querySelector('[data-backend-model-id]').value = 'gpt-test';
  // Unsupported runners stay visible with the missing protocol explained.
  assert.deepEqual(enabledChoices(form.elements.harness), ['provider_api', 'codex', 'claude', 'opencode', 'kimi']);
  assert.match([...form.elements.harness.options].find(x => x.value === 'dsh').textContent, /Anthropic Messages/);
  assert.equal(form.elements.harness.value, 'provider_api', 'direct calls stay the default');
  assert(form.elements.anthropic_base_url.parentElement.hidden);
  toggle(form.elements.protocol_openai_responses);
  assert.deepEqual(enabledChoices(form.elements.harness), ['provider_api', 'codex', 'claude', 'opencode', 'kimi']);
  toggle(form.elements.protocol_anthropic_messages);
  assert.deepEqual(enabledChoices(form.elements.harness), ['provider_api', 'codex', 'claude', 'opencode', 'kimi', 'dsh']);
  form.elements.harness.value = 'dsh';
  toggle(form.elements.protocol_anthropic_messages);
  assert.equal(form.elements.harness.value, 'provider_api', 'removing a protocol clears the incompatible selection');
  form.elements.harness.value = 'codex';
  submit(form); await flush();
  assert.deepEqual(last('CreateModelApi').protocols, {openai_chat: {supports_prompt_cache_key: true}, openai_responses: {}});
  assert.match(form.querySelector('[role=alert]').textContent, /接口已保存.*重试保存/);
  assert(!form.elements.account_id, 'the server owns the API account identities');
  assert(form.elements.api_id.disabled, 'a route retry keeps the saved connection identity');
  assert(!form.elements.protocol_openai_responses.disabled, 'route errors do not freeze editable connection settings');
  failRoutes = false;
  submit(form); await flush();
  assert.equal(calls.filter(call => call.name === 'CreateModelApi').length, 1, 'retry reuses the saved API');
  assert.equal(last('UpdateModelApi').api_id, 'gateway', 'retry provisions routes through the API owner');
  assert.equal(last('GetProviderAccountSetup').account_id, 'gateway-codex');
  assert(!calls.some(call => call.name === 'RegisterProviderAccount'), 'saving a Model API never registers a second account');
  click('关闭');

  click('编辑'); form = window.document.querySelector('dialog form');
  assert.equal(form.elements.protocol_openai_responses.checked, true);
  assert.equal(form.elements.protocol_anthropic_messages.checked, false);
  assert(!form.elements.harness, 'editing an API registers no account');
  submit(form); await flush();
  assert(!('protocols' in last('UpdateModelApi').changes), 'unchanged protocols are not resent');
  // The page lists APIs again after the next save.
  apis.push({api_id: 'chat_only', base_url: 'https://chat.invalid/v1', default_model: 'm', harness_protocols: ['openai_chat'], version: 1});
  click('编辑'); form = window.document.querySelector('dialog form');
  toggle(form.elements.protocol_anthropic_messages);
  assert(!form.elements.anthropic_base_url.parentElement.hidden);
  form.elements.anthropic_auth.value = 'x-api-key';
  submit(form); await flush();
  assert.deepEqual(last('UpdateModelApi').changes.protocols,
    {openai_chat: {supports_prompt_cache_key: true}, openai_responses: {}, anthropic_messages: {auth: 'x-api-key'}});

  // A harness account lists only the APIs that speak its protocol.
  click('新增执行账号'); form = window.document.querySelector('dialog form');
  form.elements.provider.value = 'codex'; form.elements.provider.dispatchEvent(new window.Event('change'));
  form.elements.kind.value = 'api_profile'; form.elements.kind.dispatchEvent(new window.Event('change'));
  const listed = choices(form.elements.api_id).filter(Boolean);
  assert(listed.includes('gateway') && listed.includes('chat_only'), listed.join());
  assert.match(form.textContent, /转换/);
  form.elements.account_id.value = 'second-codex'; form.elements.api_id.value = 'gateway';
  // The default route is set from the account list, not while registering.
  assert(!form.elements.is_default, 'registration offers no default-route switch');
  submit(form); await flush();
  assert.deepEqual(last('RegisterProviderAccount').config, {api_id: 'gateway'});

  click('新增模型 API'); form = window.document.querySelector('dialog form');
  form.elements.api_kind.value = 'openai_responses';
  form.elements.api_kind.dispatchEvent(new window.Event('change'));
  assert.deepEqual(enabledChoices(form.elements.harness), ['provider_api', 'codex', 'claude']);
  assert.equal(form.elements.protocol_openai_chat.checked, false, 'switching primary protocol does not claim native Chat support');
  form.elements.api_kind.value = 'openai_compatible_chat';
  form.elements.api_kind.dispatchEvent(new window.Event('change'));
  form.elements.api_id.value = 'automatic'; form.elements.base_url.value = 'https://example.invalid';
  form.querySelector('[data-backend-model-id]').value = 'chat'; form.elements.harness.value = 'kimi';
  const registeredBefore = calls.filter(call => call.name === 'RegisterProviderAccount').length;
  submit(form); await flush();
  assert.equal(calls.filter(call => call.name === 'RegisterProviderAccount').length, registeredBefore);
  assert.equal(last('GetProviderAccountSetup').account_id,'automatic-kimi');
  panel.destroy(); dom.window.close(); console.log('API key harness choices passed');
})().catch(error => {console.error(error); dom.window.close(); process.exitCode = 1;});
