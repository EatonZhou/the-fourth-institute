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
  root.innerHTML = '<link rel="stylesheet" href="/static/portal_telepus.css"><section class="tpPanel"><p role="status" aria-live="polite"></p><fieldset class="tpForm"></fieldset></section>';
  const notice = root.querySelector('p');
  const form = root.querySelector('fieldset');
  let busy = false;
  async function run(fn) {
    if (busy) return;
    busy = form.disabled = true;
    notice.textContent = '';
    form.setAttribute('aria-busy', 'true');
    try {
      notice.textContent = (await fn()) || '';
    } catch (e) {
      notice.textContent = e.message;
    } finally {
      form.removeAttribute('aria-busy');
      busy = form.disabled = false;
    }
  }
  function add(tag, text, parent = form) {
    const node = document.createElement(tag);
    node.textContent = text;
    parent.append(node);
    return node;
  }
  function button(title, fn, parent = form, style = '') {
    const b = add('button', title, parent);
    b.className = 'tpBtn ' + style;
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
  function box(style, parent = form, text = '') {
    const el = add('div', text, parent);
    el.className = style;
    return el;
  }
  function heading(title, sub = '') {
    const head = box('tpHead');
    const copy = box('tpGrow', head);
    add('h2', title, copy);
    if (sub) add('small', sub, copy);
    return head;
  }
  function channel(key, subtitle, status, ok) {
    const row = box('tpRow');
    const logo = box('tpLogo', row);
    logo.innerHTML = key === 'telegram'
      ? '<svg viewBox="0 0 32 32" aria-hidden="true"><circle cx="16" cy="16" r="16" fill="#249eda"/><path fill="white" d="M6 15.7 24.4 8.5 21 24l-7-5.3 6.1-6.3-8.2 5.3z"/></svg>'
      : '<svg viewBox="0 0 36 32" aria-hidden="true"><g fill="#34b84c"><path d="M5 20C-5 12 3 2 13 2s16 9 10 16Q19 24 10 22l-6 3z"/><path stroke="white" d="M29 28C40 21 34 11 24 11S10 21 15 26q4 5 11 3l5 2z"/></g><path stroke="white" stroke-linecap="round" stroke-width="2.3" d="M9 10h.1M17 10h.1M21 19h.1M28 19h.1"/></svg>';
    const copy = box('tpGrow', row);
    add('strong', key === 'telegram' ? 'Telegram' : '微信', copy);
    add('small', subtitle, copy);
    box('tpState' + (ok ? ' ok' : ''), row, status);
    return box('tpActions', row);
  }
  function toggle(parent, title, checked, change) {
    const input = add('input', '', parent);
    input.type = 'checkbox';
    input.className = 'tpSwitch';
    input.setAttribute('role', 'switch');
    input.setAttribute('aria-label', title);
    input.checked = checked;
    input.onchange = () => run(async () => {
      try { return await change(input.checked); }
      catch (e) { input.checked = !input.checked; throw e; }
    });
    return input;
  }
  return {form, add, box, heading, channel, toggle, field, select, button, run, call: (action, data) => request(scope, action, data)};
}

export async function personal(root) {
  const {form, add, button, field, box, heading, channel, toggle, run, call} = panel(root, 'personal');
  const live = () => form.isConnected && !root.closest('[hidden]');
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
    const back = () => show(data);
    const manage = title => {
      form.replaceChildren();
      button('← 返回', back, form, 'link');
      heading(title);
    };
    heading('手机助手', '绑定后，在手机上发消息就能与个人助手对话。');
    const linkBot = parent => {
      if (!data.username) return;
      const a = add('a', '打开对话 ↗', parent);
      a.href = 'https://t.me/' + encodeURIComponent(data.username);
      a.target = '_blank';
      a.rel = 'noopener noreferrer';
    };
    const id = data.telegram || '';
    const tg = channel('telegram', id ? '用户 ID  ' + id.slice(0,2) + '••••' + id.slice(-2) : '绑定个人账号',
      id ? '已绑定' : '未绑定', !!id);
    linkBot(tg);
    button(id ? '管理' : '绑定', () => {
      manage('绑定 Telegram');
      add('p', '私聊本站机器人，发送 /start 获取数字 ID。请勿填写 Bot Token。');
      linkBot(form);
      const input = field('我的 Telegram 用户 ID', id);
      input.inputMode = 'numeric';
      button('保存绑定', async () => show(await call('save', {id_token: input.value.trim(), previous_id_token: id})), form, 'primary');
      if (id) button('解除绑定', async () => {
        if (window.confirm('解除本人的 Telegram 绑定？')) show(await call('delete', {id_token: id}));
      });
    }, tg);
    const w = data.weixin || {};
    const bound = w.status === 'active';
    const wx = channel('weixin', data.weixin_disabled ? '管理员已停用微信' : w.service_error || '个人微信',
      bound ? '已绑定' : '未绑定', bound && !data.weixin_disabled && !w.service_error);
    if (bound) button('管理', () => {
      manage('微信绑定');
      add('p', w.service_error || '已绑定。可在微信中发送 /help 验证收发。');
      button('解除微信绑定', async () => {
        if (window.confirm('解除本人的微信绑定？')) show(await call('weixin-unbind'));
      });
    }, wx);
    else if (!data.weixin_disabled) button('扫码绑定', async () => show(await call('weixin-start')), wx);
    if (!bound || data.weixin_disabled) return;
    const note = add('small', '自动保存', heading('微信提醒'));
    const {mention, question, lineage_failure} = w.notifications;
    const n = {mention, question, lineage_failure};
    const save = async (key, value) => {
      const result = await call('weixin-notifications', {...n, [key]: value});
      n[key] = value;
      w.notifications = result.weixin?.notifications || n;
      note.textContent = '已保存';
    };
    function preference(text) {
      const row = box('tpPref');
      box('tpGrow', row, text);
      return row;
    }
    toggle(preference('聊天室有人 @我'), '聊天室有人 @我', n.mention, value => save('mention', value));
    const q = add('select', '', preference('有问题待我回答'));
    q.setAttribute('aria-label', '有问题待我回答');
    for (const [key, name] of [['each','逐条'], ['digest','每 30 分钟汇总'], ['off','关闭']]) q.add(new Option(name, key));
    q.value = n.question;
    q.onchange = () => run(async () => {
      try { await save('question', q.value); }
      catch (e) { q.value = n.question; throw e; }
    });
    toggle(preference('Lineage 自动执行失败'), 'Lineage 自动执行失败', n.lineage_failure, value => save('lineage_failure', value));
  }
  await run(async () => show(await call('status')));
}

export async function mount(root) {
  const ui = panel(root, 'site');
  const {form, add, field, button, run, call, heading, channel, toggle, box} = ui;
  async function update(action, fields) {
    let data = await call(action, fields);
    if (data.confirm) {
      if (!window.confirm('更换为 @' + data.confirm.username + '？原群需重新核实，旧会话与待发任务将隔离。')) return '已取消。';
      data = await call(action, {...fields, replace: data.confirm.bot_id});
    }
    form.replaceChildren();
    const svc = data.services;
    const bot = data.identity || {};
    const back = () => update('status');
    function page(title) {
      form.replaceChildren();
      button('← 返回', back, form, 'link');
      heading(title);
    }
    const head = heading('消息渠道', '管理本站的消息收发服务。');
    const refresh = button('↻', back, head, 'link refresh');
    refresh.title = '刷新状态';
    refresh.setAttribute('aria-label', refresh.title);
    button('运行详情', () => {
      page('运行详情');
      add('p', '平台 · ' + data.platform);
      for (const u of svc.units) {
        const row = box('tpPref');
        box('tpGrow', row, u.name);
        add('span', (u.active ? '运行中' : u.loaded ? '已停止' : '未登记') + (u.enabled ? ' · 已启用' : ''), row);
      }
      add('p', '在手机上私聊机器人，发送 /help 验证收发。');
    }, head, 'link');
    if (data.platform === 'windows') add('p', 'Windows 当前用户服务为实验支持，尚未完成真机验收。不支持 SCM 或开机自动运行。');
    if (!svc.available) { add('p', svc.error || '此平台尚不支持服务控制。'); return; }
    const poll = {conflict:'轮询冲突，请停止其他接收器后恢复。', credentials:'凭据失效，请停用后更换。',
      network:'轮询异常，请检查网络。', ok:'最近一次轮询成功。'}[data.poll];
    function configure() {
      page('Telegram 机器人');
      add('p', bot.username ? '@' + bot.username + ' · ' + bot.bot_id + ' · ' + bot.checked +
        (bot.reads_all ? ' · 可接收普通群消息' : ' · 群隐私已开启，请检查 BotFather 设置或群权限。') :
        data.credential ? '已有凭据，留空即可验证现有 Bot。' : '请先在 BotFather 创建 Bot。');
      if (data.credential) add('p', poll || '尚无成功轮询记录。');
      const token = field('Bot Token · 仅保存到本实例', '', 'password');
      token.placeholder = data.credential ? '仅更换机器人时填写' : '填写 BotFather 提供的 Token';
      const source = field('公开站点署名', data.source_label);
      button('验证并保存', () => {
        const value = token.value.trim();
        token.value = '';
        if (!value && !data.credential) throw new Error('请填写 Bot Token。');
        return update(value ? 'save' : 'verify', {token: value, source_label: source.value});
      }, form, 'primary');
    }
    const unit = key => svc.units.find(u => u.name.includes(key));
    for (const key of ['telegram', 'weixin']) {
      const tg = key === 'telegram';
      const name = tg ? 'Telegram' : '微信';
      const receiver = unit(key);
      const enabled = data.channels?.[key] ?? !!(receiver?.enabled || receiver?.active);
      const ready = enabled && receiver?.active && unit('portal-refresh')?.active;
      const missing = tg && !data.credential;
      const error = tg && enabled && poll && data.poll !== 'ok';
      const state = missing ? '未配置' : error ? '需处理' : !enabled ? '未启用' : ready ? '运行中' : '未就绪';
      const actions = channel(key, tg ? bot.username ? '@' + bot.username : missing ? '连接本站机器人' : '已有凭据，待验证'
        : '用户扫码绑定', state, state === '运行中');
      button(missing ? '配置' : '管理', () => {
        if (tg) configure();
        else {
          page('微信');
          add('p', '用户可在个人菜单 → Telepus 扫码绑定微信并设置提醒。');
        }
        if (!missing) button(enabled ? '恢复服务' : '启用服务', () => update('enable', {channel:key}));
      }, actions);
      toggle(actions, '启用' + name, enabled, async on => {
        if (!on && !window.confirm('停用全站 ' + name + ' 消息服务？现有绑定将保留。')) {
          actions.querySelector('input').checked = true;
          return;
        }
        return update(on ? 'enable' : 'disable', {channel:key});
      }).disabled = missing;
    }
    const sourceRow = box('tpPref');
    add('strong', '站点署名', sourceRow);
    box('tpGrow', sourceRow, data.source_label || 'Portal');
    button('修改', configure, sourceRow, 'link');
    const groupHead = heading('Telegram 群聊');
    const edit = async group => (await import('./portal_telepus_groups.mjs')).groups(ui, update, group);
    button('＋ 绑定群聊', () => bot.username ? edit() : configure(), groupHead, 'primary');
    if (!data.groups.length) {
      add('p', bot.username ? '绑定一个群聊，即可与 Portal 聊天室同步消息。' : '请先配置并验证 Telegram 机器人。');
      return;
    }
    const columns = ['Telegram 群', 'Portal 聊天室', '值守成员', '操作'];
    const labels = box('tpGrid tpLabels');
    columns.forEach(c => add('span', c, labels));
    const rooms = new Map();
    for (const group of data.groups) {
      const row = box('tpGrid');
      const cell = (i, text) => {
        const el = box('tpCell', row, text);
        el.dataset.label = columns[i];
        return el;
      };
      const title = cell(0, group.title || String(group.chat));
      title.title = String(group.chat);
      if (group.issue) add('small', group.issue, title).className = 'tpIssue';
      const room = cell(1, group.room || '未绑定');
      if (group.room) rooms.set(group.room, room);
      cell(2, group.resident ? group.name || '群聊值守' : '仅同步');
      const actions = box('tpActions', row);
      button('编辑', () => edit(group), actions, 'link');
      const more = button('•••', () => {
        page(group.title || String(group.chat));
        add('p', '聊天室 · ' + room.textContent);
        button('诊断', async () => {
          await call('diagnose', {chat: group.chat});
          return '群身份、发言权限和本地配置校验通过。未发送测试消息。';
        });
        button('解除绑定', () => window.confirm('停止双向转发并保留历史？') ? update('unbind', {chat: group.chat}) : undefined);
      }, actions, 'link');
      more.setAttribute('aria-label', '更多操作 · ' + title.textContent);
    }
    add('small', 'ⓘ  聊天室和群聊会双向同步新消息。');
    if (rooms.size && window.PortalInstructionClient) {
      window.PortalInstructionClient.execute('ListChatrooms', {user_id: window.PortalIdentity?.username?.() || ''}).then(result => {
        for (const r of result.chatrooms) {
          const node = rooms.get(r.chatroom_id);
          if (node && r.title) node.textContent = r.title;
        }
      }).catch(() => {}); // Keep stable IDs when names are unavailable.
    }
  }
  await run(backToList);
  function backToList() { return update('status'); }
  return {refresh: () => run(backToList)};
}
