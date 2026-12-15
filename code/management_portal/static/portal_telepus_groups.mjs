export async function groups(ui, update, existing = {}) {
  const {form, add, field, button, select, call} = ui;
  const options = await call('options');
  form.replaceChildren();
  add('h2', '群聊同步与值守');
  button('返回', () => update('status'));
  const id = field('Telegram 群 ID（负数）', existing.chat || '');
  id.readOnly = Boolean(existing.chat);
  let verified;
  const check = add('p', '');
  button('核实群和发言权限', async () => {
    verified = await call('check_group', {chat: id.value});
    check.textContent = verified.title + (verified.reads_all ? ' · 可接收普通消息' : ' · 隐私模式可能限制普通消息，同步前请调整 BotFather 设置或群权限');
  });
  const room = select('专用聊天室', [['', '新建专用聊天室'], ...options.rooms], existing.room);
  room.disabled = Boolean(existing.room);
  const lineage = select('新成员所在 Lineage', [['', '新建独立 Lineage'], ...options.lineages]);
  const project = select('新 Lineage 所属项目', options.projects || []);
  lineage.onchange = () => { project.parentElement.hidden = Boolean(lineage.value); };
  const bridge = select('专用桥接身份', [['', '新建桥接成员'], ...options.residents], existing.bridge);
  const duty = select('值守', [['', '仅同步，不调用模型'], ['new', '新建值守成员'], ...options.residents], existing.resident);
  const account = select('新建值守使用的直连模型', []);
  const name = field('值守公开名称（默认使用成员名称）', existing.name);
  const guide = field('本群公开答疑资料，最多 2000 字', existing.guide, 'textarea');
  guide.maxLength = 2000;
  const refresh = async () => {
    account.parentElement.hidden = duty.value !== 'new';
    name.parentElement.hidden = guide.parentElement.hidden = !duty.value;
    if (duty.value === 'new' && !account.options.length) {
      const data = await call('accounts');
      for (const [key, title] of data.accounts) account.add(new Option(title, key));
      if (!data.accounts.length) throw new Error('请先在 AI Backend 登记直连模型。');
    }
  };
  duty.onchange = () => ui.run(refresh);
  await refresh();
  add('p', '复用值守需选直连模型、pure 预设，关闭历史、子代理与权限申请。修改成员设置后需重新保存。');
  const consent = field('我授权桥接成员读写此房间，并确认新发文字会对外公开和长期留存。', '', 'checkbox');
  const request = globalThis.PortalUIPrimitives.randomUUID();
  button('保存群配置', async () => {
    if (!consent.checked || !verified || String(verified.chat) !== id.value.trim()) throw new Error('请核实群并确认公开范围。');
    if (duty.value === 'new' && !account.value) throw new Error('请选择直连模型。');
    await update('bind', {chat: id.value, title: verified.title, public: true, request, room: room.value,
      project: project.value, lineage: lineage.value, bridge: bridge.value, resident: duty.value, account: account.value,
      name: name.value, guide: guide.value});
  });
}
