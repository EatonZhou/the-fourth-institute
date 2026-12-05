// Native first-login views. Business operations retain the release API's actor,
// session and CSRF checks; there is no Workbench identity or fabricated team.
export async function mount(root, {view, signal} = {}) {
  const lifetime = new AbortController();
  const destroy = () => lifetime.abort();
  signal?.addEventListener('abort', destroy, {once: true});
  if (signal?.aborted) destroy();
  const node = (tag, text) => {const n = document.createElement(tag); n.textContent = text || ''; return n;};
  const section = node('section'); section.className = 'portalPanel';
  section.dataset.installationView = view;
  const links = node('p');
  for (const [href, title] of [['/projects','项目'],['/resource/knowledge','知识'],['/lineage','团队'],['/workbenches','工作台']]) {
    const a = node('a', title); a.href = href; links.append(a, ' · ');
  }
  section.append(node('h1', view === 'packaging' ? '发行配置' : '开始使用 Portal'), links);
  root.replaceChildren(section);
  const controls = {destroy, setVisible() {}, focusChat() {}};
  if (view !== 'packaging') {
    section.append(node('p','项目与正式知识已经准备好。你可以开始阅读和创建内容，并在团队页面配置本实例的业务团队。'),
      node('p','启用开发工作台后，这里会自动显示该工作台。'));
    return controls;
  }
  section.append(node('p','在这里保存本实例的发行配置。发行任务由启用后的业务工作台提交；首次安装不会启动任务。'));
  const status = node('p'); status.setAttribute('role','status');
  const list = node('ul'); const form = node('form'); const fields = {};
  for (const [name, title, value] of [['name','配置名称',''],['version','版本名称',''],['source','源码目录',''],['destination','输出目录','']]) {
    const label = node('label', title + ' '), input = node('input');
    input.name = name; input.required = true; input.value = value; input.maxLength = name === 'name' ? 120 : 2000;
    fields[name] = input; label.append(input); form.append(label, node('br'));
  }
  const platformLabel = node('label','目标平台 '), platform = node('select'); platform.name = 'platform';
  for (const value of ['linux','windows','macos']) {const option = node('option',value); option.value=value; platform.append(option);}
  platformLabel.append(platform); form.append(platformLabel);
  const submit = node('button','保存配置'); submit.type='submit'; form.append(submit);
  section.append(form, status, node('h2','已保存配置'), list);
  const refresh = async () => {
    const result = await window.PortalInstructionClient.execute('ListReleaseConfigurations', {}, {signal: lifetime.signal});
    if(lifetime.signal.aborted) return;
    list.replaceChildren(...result.configs.map(config => node('li',config.name)));
    if(!result.configs.length) list.append(node('li','尚无发行配置'));
  };
  const username = window.PortalIdentity?.username?.();
  const pendingKey = username && 'tfi.release.pending:' + username;
  let pendingSave;
  if (pendingKey) {
    try {
      pendingSave = JSON.parse(sessionStorage.getItem(pendingKey));
      if (pendingSave?.id && pendingSave.input) {
        for (const [name, input] of Object.entries(fields)) input.value = pendingSave.input[name];
        platform.value = pendingSave.input.platform;
      }
    } catch { pendingSave = undefined; }
  }
  form.addEventListener('submit', async event => {
    event.preventDefault(); submit.disabled=true;
    try {
      const fieldsToSave = {name:fields.name.value.trim(), snapshot:{
        version:fields.version.value.trim(), source:fields.source.value.trim(), destination:fields.destination.value.trim(),
        target_platforms:[platform.value], projects:[], lineages:[], projections:[], resource_types:[],
        feature_states:{}, permission_selection:{enabled:true}}};
      const input = {name:fieldsToSave.name, version:fields.version.value.trim(), source:fields.source.value.trim(),
        destination:fields.destination.value.trim(), platform:platform.value};
      if (JSON.stringify(pendingSave?.input) !== JSON.stringify(input)) {
        pendingSave = {input, id:globalThis.PortalUIPrimitives.randomUUID()};
        if (pendingKey) {
          try { sessionStorage.setItem(pendingKey, JSON.stringify(pendingSave)); } catch { /* Keep retry available in memory. */ }
        }
      }
      await window.PortalInstructionClient.execute('SaveReleaseConfiguration',
        {config_id:pendingSave.id, ...fieldsToSave}, {signal:lifetime.signal, idempotencyKey:pendingSave.id});
      pendingSave = undefined;
      if (pendingKey) {
        try { sessionStorage.removeItem(pendingKey); } catch { /* The committed receipt remains authoritative. */ }
      }
      await refresh(); status.textContent='配置已保存。';
    } catch(error) {if(!lifetime.signal.aborted) status.textContent=error.message;}
    finally {submit.disabled=false;}
  }, {signal:lifetime.signal});
  try {await refresh();} catch(error) {if(!lifetime.signal.aborted) status.textContent=error.message;}
  return controls;
}
