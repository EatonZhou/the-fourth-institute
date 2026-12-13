"""Weixin Markdown filtering and channel presentation."""
from __future__ import annotations

from .channel import ChannelCapabilities, split_markdown_text
from .telegram_presentation import TelegramPresentation
from .weixin_text import (
    filter_markdown as filter_markdown, format_text, notification_text as notification_text,
    without_links as without_links,
)


def split_text(text):
    return split_markdown_text(format_text(text), limit=WeixinPresentation.capabilities.text_limit - 100)


def segment_text(segments, total):
    """One segment to send; a reply sent in several parts says which part this is."""
    if total <= 1:
        return segments[0]
    number = total - len(segments) + 1
    hint = f'（第 {number}/{total} 段，回复 /more 继续）' if len(segments) > 1 else f'（第 {number}/{total} 段，完）'
    return segments[0].rstrip() + '\n\n' + hint


class WeixinPresentation(TelegramPresentation):
    capabilities = ChannelCapabilities(buttons=False, edit_messages=False, unlimited_sends=False, command_menu=False, text_limit=3800)
    title = '微信'
    receipts = False
    help_text = '\n'.join([
        '**Telepus 微信使用说明**',
        '',
        '**发消息**',
        '- 扫码绑定后，文字、图片和文件由个人助手里的手机助手直接处理；显示“正在输入”表示消息已进入 Portal。',
        '- 等待超过 5 分钟会收到一次“仍在处理”。',
        '- 引用一条回复继续讨论，助手会联系写那条回复的成员。',
        '- 引用单条 @ 提醒回复，会以你的名义发到对应聊天室；汇总提醒请回 Portal 回复。',
        '- 引用问题提醒可直接回答：单题回复选项序号或文字，多题每行“题号 答案”，批准请求回复“同意”或“拒绝”。问题未列全或需要授权时请回 Portal 回答。',
        '',
        '**问答**',
        '- 问题逐题出现：回复编号选择，或直接写答案。',
        '- 门面上的成员权限请求只能选“不交出”；要授权请 /route 直接联系成员，或在网页作答。',
        '',
        '**发送额度**',
        '- 微信限制机器人连续发送的条数；看到暂停提示时，发任意消息继续接收。',
        '',
        '**命令**',
        '- /help 本说明',
        '- /notify 查看提醒；/notify mention on|off 开关聊天室 @ 我；/notify question each|digest|off 待我回答逐条、每 30 分钟摘要或关闭；/notify lineage_failure on|off 开关 Lineage 自动执行失败通知',
        '- /home 回到个人助手',
        '- /route <resident_id> 直接联系一个 Resident',
        '- /where 当前目标',
        '- /history [n] 最近 1–10 轮；/full <编号> 看全文；/earlier 更早',
        '- /more 长回复的下一段',
        '- 回复中的附件自动发送；/file <编号> 可重新发送',
        '- /back 上一题；/skip 不再回答',
        '- /queue 未完成的消息；/action <编号> 对它操作',
        '- /stop 停止；/stop current 精准路由时只停当前',
        '- /now <内容> 插入当前工作；/refresh 立即拉取回复',
    ])

    def help_messages(self, where):
        return [self.help_text + '\n\n' + where]

    def _question_prompt(self, core, session):
        question = session['questions'][session['step']]
        options = self.options(session)
        lines = [f"❓ **问题 {session['step'] + 1}/{len(session['questions'])}**：{question['title']}"]
        if question.get('credentials'):
            lines.append('请求交出的权限：' + '、'.join(f"{c.get('a')} · {c.get('resource_id')}" for c in question['credentials']))
            if not session['lendable']:
                lines.append('授权请 /route 直接联系成员，或在网页作答。')
        lines.extend(f'{i}. {option}' for i, option in enumerate(options, 1))
        lines.append('回复编号选择，或直接写你的答案；/back 上一题，/skip 不再回答')
        return {'text': '\n'.join(lines), 'question_session': session['session_id']}

    @staticmethod
    def options(session):
        question = session['questions'][session['step']]
        if question.get('credentials'):
            return ['同意交出这些权限', '不交出'] if session['lendable'] else ['不交出']
        return [str(v) for v in question.get('options') or []]

    def incoming(self, core, state, message):
        chat = state['chat_id']
        session = core.store.active_question(chat)
        command, _, argument = message.partition(' ')
        if command == '/notify':
            from .notifications import Notifications
            notifications = Notifications(core.store)
            args = argument.split()
            values = {'mention': ('on', 'off'), 'lineage_failure': ('on', 'off'), 'question': ('each', 'digest', 'off', 'on')}
            if args and (len(args) != 2 or args[1] not in values.get(args[0], ())):
                return core._reply(['用法：/notify；/notify mention on|off；/notify question each|digest|off；'
                                    '/notify lineage_failure on|off'])
            # Inbound identity and per-user lock are already established by the adapter.
            actor = state['portal_actor']
            if args:
                value = args[1] if args[0] == 'question' and args[1] != 'on' else args[1] == 'on'
                prefs = notifications.update(actor, **{args[0]: 'each' if value is True and args[0] == 'question' else value})
            else:
                prefs = notifications.settings_view(actor)
            question = {'each': '逐条提醒', 'digest': '每 30 分钟摘要', 'off': '关闭'}[prefs['question']]
            return core._reply([f"微信提醒：\n聊天室 @ 我：{'开启' if prefs['mention'] else '关闭'}\n"
                                f"待我回答：{question}\n"
                                f"Lineage 自动执行失败：{'推送' if prefs['lineage_failure'] else '不推送'}\n开启后只提醒新出现的事项。"])
        if session and command in {'/back', '/skip'}:
            if command == '/back':
                session['step'] = max(0, session['step'] - 1)
                core.store.update_question_session(session['session_id'], step=session['step'])
                return {'messages': [core._question_prompt(session)]}
            core.portal.close_questions(state['portal_actor'], session['resident_id'], session['source_message_id'])
            core.store.update_question_session(session['session_id'], status='closed')
            return core._reply(['这组问题已关闭，不再回答。'])
        if command in {'/file', '/full', '/earlier', '/action'}:
            key = 'weixin-control:' + chat + ':' + command + ':' + (argument.strip() if command != '/earlier' else '')
            callback = core.store.get_meta(key, '')
            if not callback:
                return core._reply(['这个编号已失效，请重新读取回复。'])
            if command == '/file' and callback.startswith('att:'):
                delivery = core.store.get_attachment_delivery(
                    chat_id=chat, telegram_user_id=state['telegram_user_id'],
                    portal_actor=state['portal_actor'], token=callback[4:])
                if delivery and delivery['status'] in {'sent', 'pending', 'failed'}:
                    token = callback[4:]
                    if delivery['status'] == 'sent':
                        token = core.store.create_attachment_delivery(
                            chat_id=chat, telegram_user_id=state['telegram_user_id'],
                            portal_actor=state['portal_actor'], source_message_id=delivery['source_message_id'],
                            attachment=delivery['attachment'])
                        core.store.set_meta(key, 'att:' + token)
                    # Read the bytes with the current binding only when the task runs.
                    return {'attachment_delivery': {'token': token, 'retry_command': '/file ' + argument.strip(),
                                                    'retry_failed_file': delivery['status'] == 'failed'}}
            return core.dispatch_callback(chat_id=chat, telegram_user_id=state['telegram_user_id'],
                                         portal_actor=state['portal_actor'], data=callback)
        if session and not message.startswith('/'):
            options = self.options(session)
            choice = int(message) if message.isascii() and message.isdigit() else 0
            selected = 1 <= choice <= len(options)
            return core._answer_question(state, session, session['step'], options[choice - 1] if selected else message, custom=not selected)
        return None
