// Separate browser session endpoints keep bot secrets out of instruction history.
async function request(scope, action, fields = {}) {
  const response = await fetch('/api/telepus/' + scope, {
    method: 'POST', credentials: 'same-origin', cache: 'no-store',
    headers: {'Content-Type': 'application/json', 'X-Telepus': '1'},
    body: JSON.stringify({action, ...fields}),
  });
  if (response.status === 404) throw new Error('本发行包未安装 Telepus。');
  const result = await response.json();
  if (!response.ok) throw new Error(result.error || '请求失败，请刷新状态。');
  return result;
}

function panel(root, scope) {
  root.innerHTML = '<section class="settingsSection"><p role="status" aria-live="polite"></p><fieldset class="managementExecutionGroup"></fieldset></section>';
  const notice = root.querySelector('p');
  const form = root.querySelector('fieldset');
  let busy = false;
  async function run(fn) {
    if (busy) return;
    busy = form.disabled = true;
    notice.textContent = '正在处理…';
    try {
      notice.textContent = (await fn()) || '';
    } catch (e) {
      notice.textContent = e.message;
    } finally {
      busy = form.disabled = false;
    }
  }
  function add(tag, text, parent = form) {
    const node = document.createElement(tag);
    node.textContent = text;
    parent.append(node);
    return node;
  }
  function button(title, fn) {
    const b = add('button', title);
    b.className = 'portalButton is-compact';
    b.type = 'button';
    b.onclick = () => run(fn);
    return b;
  }
  function field(title, value = '', type = 'text') {
    const label = add('label', title);
    label.className = 'portalField';
    const node = add(type === 'textarea' ? 'textarea' : 'input', '', label);
    if (type !== 'textarea') node.type = type;
    node.autocomplete = type === 'password' ? 'new-password' : 'off';
    node.value = value;
    return node;
  }
  function select(title, items, current) {
    const label = add('label', title);
    label.className = 'portalField';
    const node = add('select', '', label);
    for (const [key, name] of items) node.add(new Option(name, key));
    if (current != null) node.value = current;
    return node;
  }
  return {form, add, field, select, button, run, call: (action, data) => request(scope, action, data)};
}

export async function personal(root) {
  const {form, add, button, field, select, run, call} = panel(root, 'personal');
  const live = () => form.isConnected && root.closest('details')?.open;
  function show(data) {
    if (!live()) return;
    form.replaceChildren();
    if (data.binding) {
      const b = data.binding;
      if (b.status === 'expired') {
        add('p', '二维码已过期。');
        button('重新扫码', async () => show(await call('weixin-start')));
        return;
      }
      if (b.qr_image) {
        const img = add('img', '');
        img.src = b.qr_image;
        img.width = 220;
        img.alt = '微信扫码绑定';
      }
      add('p', b.status === 'scaned' ? '请在微信确认。' : '请用本人的微信扫码。');
      const next = async pin => show(await call('weixin-get', {session_id: b.session_id, pin}));
      if (b.status.includes('need_verifycode')) {
        const pin = field('手机显示的数字');
        button('提交', () => next(pin.value));
      } else {
        const marker = add('small', '');
        setTimeout(() => { if (live() && marker.isConnected) run(() => next('')); }, 1800);
      }
      button('返回', async () => show(await call('status')));
      return;
    }
    add('h3', 'Telegram' + (data.username ? ' · @' + data.username : ''));
    add('p', '先私聊本站 Bot 获取自己的数字 ID。绑定后发送 /help 或直接向手机助手提问。请勿填写 Bot Token。');
    const id = field('我的 Telegram 用户 ID', data.telegram);
    id.inputMode = 'numeric';
    button('保存绑定', async () => show(await call('save', {id_token: id.value, previous_id_token: data.telegram})));
    if (data.telegram) button('解除绑定', async () => show(await call('delete', {id_token: data.telegram})));
    add('h3', '微信');
    const w = data.weixin;
    if (data.weixin_disabled) add('p', '管理员已停用微信。');
    if (w.status === 'active') {
      add('p', w.service_error || '已绑定，可发送 /help。');
      const n = w.notifications;
      const mention = field('聊天室提及我', '', 'checkbox');
      mention.checked = n.mention;
      const failure = field('Lineage 自动执行失败', '', 'checkbox');
      failure.checked = n.lineage_failure;
      const q = select('待我回答', [['each', '逐条'], ['digest', '30 分钟摘要'], ['off', '关闭']], n.question);
      button('保存提醒', async () => show(await call('weixin-notifications',
        {mention: mention.checked, question: q.value, lineage_failure: failure.checked})));
      button('解除微信', async () => show(await call('weixin-unbind')));
    } else if (!data.weixin_disabled) button('微信扫码绑定', async () => show(await call('weixin-start')));
    button('刷新', async () => show(await call('status')));
  }
  await run(async () => show(await call('status')));
}

export async function mount(root) {
  const ui = panel(root, 'site');
  const {form, add, field, button, run, call} = ui;
  async function update(action, fields) {
    let data = await call(action, fields);
    if (data.confirm) {
      if (!window.confirm('更换为 @' + data.confirm.username + '？原群需重新核实，旧会话与待发任务将隔离。')) return '已取消。';
      data = await call(action, {...fields, replace: data.confirm.bot_id});
    }
    form.replaceChildren();
    add('h2', 'Telepus · 已安装 · ' + data.platform);
    button('刷新状态', () => update('status'));
    const svc = data.services;
    if (data.platform === 'windows') add('p', 'Windows 当前用户服务为实验支持，尚未完成 Windows 真机验收。不支持 SCM，也不保证系统启动时自动运行。');
    if (!svc.available) { add('p', svc.error || '此平台尚不支持服务控制。'); return; }
    for (const u of svc.units) add('p', u.name + ' · ' + (u.active ? '运行中' : u.loaded ? '已停止' : '未登记') + (u.enabled ? ' · 已启用' : ''));
    add('p', '启用时自动登记服务。组件运行与身份校验均不能证明收发成功，请绑定后私聊 /help 验证。');
    const bot = data.identity;
    add('h3', 'Telegram');
    add('p', bot.username ? '@' + bot.username + ' · ' + bot.bot_id + ' · ' + bot.checked +
      (bot.reads_all ? ' · 可接收普通群消息' : ' · 群隐私开启，普通消息可能不可见，请检查 BotFather 或群管理员权限') :
      data.credential ? '已有凭据，请校验。' : '请在 BotFather 创建自己的 Bot，保存后再启用。');
    add('p', ({conflict:'轮询冲突，请停止其他接收器后恢复。', credentials:'凭据失效，请停用后更换。',
      network:'轮询异常，请检查网络。', ok:'最近一次轮询成功。'})[data.poll] || '尚无成功轮询记录。');
    const token = field('Bot Token · 仅保存到本实例', '', 'password');
    const source = field('公开站点署名', data.source_label);
    button('验证并保存', () => {
      const value = token.value;
      token.value = '';
      return update(value ? 'save' : 'verify', {token: value, source_label: source.value});
    });
    for (const channel of ['telegram','weixin']) {
      if (channel === 'weixin') add('h3', '微信 · 独立扫码');
      button('启用或恢复', () => update('enable', {channel})).disabled = channel === 'telegram' && !data.credential;
      button('停用', () => update('disable', {channel}));
    }
    add('p', '每位用户可在个人设置 → Telepus 绑定本人和设置提醒。');
    add('h3', 'Telegram 群');
    for (const group of data.groups) {
      add('p', (group.title || '') + ' ' + group.chat + ' · ' + (group.room || '未绑定房间') + ' · ' +
        (group.resident ? group.name || '值守' : '仅同步'));
      if (group.issue) add('p', group.issue);
      button('诊断', async () => {
        await call('diagnose', {chat: group.chat});
        return '群身份、发言权限和本地配置校验通过。未发送测试消息。';
      });
      button('编辑与校验', async () => (await import('./portal_telepus_groups.mjs')).groups(ui, update, group));
      button('解除绑定', () => window.confirm('停止双向转发并保留历史？') ? update('unbind', {chat: group.chat}) : undefined);
    }
    if (bot.username) button('配置群聊', async () => {
      const module = await import('./portal_telepus_groups.mjs');
      await module.groups(ui, update);
    });
  }
  await run(() => update('status'));
  return {refresh: () => run(() => update('status'))};
}
